import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import uvicorn
from a2a.client import ClientFactory, ClientConfig
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import DataPart, Message, Part, Role, TextPart
from a2a.utils import new_agent_text_message
import uuid

from guardrails import check_input


def parse_request(context: RequestContext):
    skill, args, text = None, {}, ""
    for part in context.message.parts:
        p = part.root
        if isinstance(p, DataPart):
            skill = p.data.get("skill")
            args = p.data.get("args", {})
        elif isinstance(p, TextPart):
            text += p.text
    return skill, args, text.strip()


class SkillExecutor(AgentExecutor):
    skills: dict = {}
    default_skill = None

    async def execute(self, context: RequestContext, event_queue: EventQueue):
        up = TaskUpdater(event_queue, context.task_id, context.context_id)
        if not context.current_task:
            await up.submit()
        await up.start_work(new_agent_text_message("Приймаю запит", context.context_id, context.task_id))
        skill, args, text = parse_request(context)
        rules = check_input(text) or check_input(json.dumps(args, ensure_ascii=False))
        if rules:
            await up.failed(new_agent_text_message(
                f"Запит відхилено guardrails (prompt injection: {', '.join(rules)})", context.context_id, context.task_id))
            return
        skill = skill or self.default_skill
        handler = self.skills.get(skill)
        if handler is None:
            await up.failed(new_agent_text_message(
                f"Невідома навичка '{skill}'. Доступні: {', '.join(self.skills)}", context.context_id, context.task_id))
            return

        async def progress(msg: str):
            await up.update_status(up_state_working(), new_agent_text_message(msg, context.context_id, context.task_id))

        try:
            result = await handler(args, text, progress)
        except Exception as e:
            await up.failed(new_agent_text_message(f"{type(e).__name__}: {e}", context.context_id, context.task_id))
            return
        await up.add_artifact(
            [Part(root=TextPart(text=result.get("summary", ""))), Part(root=DataPart(data=result))],
            name=f"{skill}-result")
        await up.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue):
        raise NotImplementedError("cancel не підтримується")


def up_state_working():
    from a2a.types import TaskState
    return TaskState.working


def serve(card, executor, port):
    if sys.platform == "win32":
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore())
    app = A2AStarletteApplication(agent_card=card, http_handler=handler).build()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


async def call_agent(url: str, skill: str, args: dict | None = None, text: str = "", on_state=None, timeout=90):
    cfg = ClientConfig(httpx_client=httpx.AsyncClient(timeout=timeout), streaming=True)
    client = await ClientFactory.connect(url, client_config=cfg)
    parts = [Part(root=DataPart(data={"skill": skill, "args": args or {}}))]
    if text:
        parts.append(Part(root=TextPart(text=text)))
    msg = Message(role=Role.user, message_id=uuid.uuid4().hex, parts=parts)
    final = None
    async for event in client.send_message(msg):
        if isinstance(event, tuple):
            task, _ = event
            state = task.status.state.value
            note = ""
            if task.status.message and task.status.message.parts:
                note = "".join(p.root.text for p in task.status.message.parts if isinstance(p.root, TextPart))
            if on_state:
                on_state(state, note)
            final = task
    data, summary = {}, ""
    if final and final.artifacts:
        for part in final.artifacts[-1].parts:
            if isinstance(part.root, DataPart):
                data = part.root.data
            elif isinstance(part.root, TextPart):
                summary = part.root.text
    return {"state": final.status.state.value if final else "unknown", "summary": summary, "data": data,
            "error": note if final and final.status.state.value == "failed" else ""}
