import asyncio
import os

from a2a.types import AgentCapabilities, AgentCard, AgentSkill

from a2a_common import SkillExecutor, call_agent, serve

import ft_tools

PORT = int(os.getenv("PRODUCER_PORT", "9001"))
CONSUMER_URL = os.getenv("CONSUMER_URL", "http://127.0.0.1:9002")


async def log_workout(args, text, progress):
    name = str(args.get("exercise", "")).strip()
    category = str(args.get("category", "other"))
    minutes = int(args.get("duration_min", 0))
    if not name:
        raise ValueError("потрібне поле exercise")

    await progress(f"Шукаю вправу «{name}» у каталозі")
    found = await asyncio.to_thread(ft_tools.search_exercises, name)
    if "error" in found:
        raise RuntimeError(found["error"])
    exact = [e for e in found["items"] if e["name"].lower() == name.lower()]
    if exact:
        exercise = exact[0]
    else:
        await progress("Такої вправи немає, створюю власну")
        exercise = await asyncio.to_thread(ft_tools.create_exercise, name, category)
        if "error" in exercise:
            raise RuntimeError(exercise["error"])

    before = await asyncio.to_thread(ft_tools.get_dashboard)
    baseline = before.get("total_min", 0) if "error" not in before else 0

    await progress(f"Записую тренування на {minutes} хв (подія піде через Outbox)")
    workout = await asyncio.to_thread(ft_tools.log_manual_workout, exercise["id"], minutes, max(minutes, 60))
    if "error" in workout:
        raise RuntimeError(workout["error"])

    await progress("Передаю результат Consumer-агенту по A2A")
    try:
        analysis = await call_agent(CONSUMER_URL, "analyze_progress", {"expected_min": baseline + minutes},
                                    on_state=lambda s, n: None)
        consumer = {"available": True, **analysis}
        tail = analysis["summary"]
    except Exception as e:
        consumer = {"available": False, "error": f"{type(e).__name__}"}
        tail = "Consumer недоступний, але подія вже в Outbox і буде доставлена пізніше."
    return {"summary": f"Записано «{exercise['name']}», {minutes} хв (сесія {workout['session_id']}). {tail}",
            "exercise": exercise, "workout": workout, "consumer": consumer}


async def list_workouts(args, text, progress):
    r = await asyncio.to_thread(ft_tools.list_workouts)
    return {"summary": f"Тренувань: {len(r.get('workouts', []))}", **r}


async def ask_assistant(args, text, progress):
    from task1_function_calling.agent import Agent
    question = text or str(args.get("question", ""))
    await progress("Передаю запит LLM-агенту")
    answer = await asyncio.to_thread(Agent(verbose=False).ask, question)
    return {"summary": answer}


class ProducerExecutor(SkillExecutor):
    skills = {"log_workout": log_workout, "list_workouts": list_workouts, "ask_assistant": ask_assistant}
    default_skill = "ask_assistant"


CARD = AgentCard(
    name="FitTime Producer",
    description="Агент тренувань FitTime: записує тренування у workout-service (події йдуть через Outbox) і просить Consumer проаналізувати прогрес.",
    url=f"http://127.0.0.1:{PORT}/",
    version="1.0.0",
    default_input_modes=["text/plain", "application/json"],
    default_output_modes=["text/plain", "application/json"],
    capabilities=AgentCapabilities(streaming=True),
    skills=[
        AgentSkill(id="log_workout", name="Записати тренування",
                   description="Знаходить або створює вправу, записує тренування вручну і викликає Consumer.",
                   tags=["workout", "saga"], examples=["log_workout exercise=Plank duration_min=15 category=strength"]),
        AgentSkill(id="list_workouts", name="Останні тренування", description="Список останніх тренувань зі статусами.",
                   tags=["workout"], examples=["list_workouts"]),
        AgentSkill(id="ask_assistant", name="Запит вільним текстом",
                   description="Передає питання LLM-агенту із завдання 1 (потрібен GEMINI_API_KEY).",
                   tags=["llm"], examples=["Запиши 20 хвилин кардіо"]),
    ],
)

if __name__ == "__main__":
    print(f"Producer-агент на http://127.0.0.1:{PORT}/  (картка: /.well-known/agent-card.json)", flush=True)
    serve(CARD, ProducerExecutor(), PORT)
