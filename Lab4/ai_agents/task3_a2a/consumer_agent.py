import asyncio
import os
import sys
import time

from a2a.types import AgentCapabilities, AgentCard, AgentSkill

from a2a_common import SkillExecutor, serve

import ft_tools

PORT = int(os.getenv("CONSUMER_PORT", "9002"))
WAIT_SEC = 20


def make_insight(dash: dict, expected: int) -> tuple[str, str]:
    total = dash.get("total_min", 0)
    goal = dash.get("goal") or {}
    text = (f"За тиждень набрано {total} хв, ціль {goal.get('target_min', '-')} хв "
            f"({goal.get('progress_pct', 0)}%). Очікувалось не менше {expected} хв.")
    if os.getenv("GEMINI_API_KEY"):
        try:
            from google import genai
            client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
            r = client.models.generate_content(
                model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                contents="Зроби короткий (2 речення) висновок про прогрес тренувань українською за даними: " + str(dash))
            return (r.text or text).strip(), "gemini"
        except Exception:
            pass
    return text, "template"


async def analyze_progress(args, text, progress):
    expected = int(args.get("expected_min", 0))
    await progress(f"Чекаю, поки Analytics отримає події (очікую від {expected} хв)")
    dash, started = {}, time.time()
    while time.time() - started < WAIT_SEC:
        dash = await asyncio.to_thread(ft_tools.get_dashboard)
        if "error" not in dash and dash.get("total_min", 0) >= expected:
            break
        await asyncio.sleep(1)
    synced = "error" not in dash and dash.get("total_min", 0) >= expected
    await progress("Формую висновок")
    insight, by = make_insight(dash, expected) if "error" not in dash else (dash["error"], "none")
    return {"summary": insight, "synced": synced, "dashboard": dash, "insight_by": by,
            "waited_sec": round(time.time() - started, 1)}


async def get_dashboard(args, text, progress):
    dash = await asyncio.to_thread(ft_tools.get_dashboard)
    return {"summary": f"Усього {dash.get('total_min', 0)} хв за тиждень", "dashboard": dash}


async def set_goal(args, text, progress):
    r = await asyncio.to_thread(ft_tools.set_weekly_goal, args.get("target_min", 0))
    return {"summary": "Ціль оновлено" if "error" not in r else r["error"], "goal": r}


async def get_reports(args, text, progress):
    r = await asyncio.to_thread(ft_tools.get_reports)
    return {"summary": f"Тижневих звітів: {len(r.get('reports', []))}", **r}


class ConsumerExecutor(SkillExecutor):
    skills = {"analyze_progress": analyze_progress, "get_dashboard": get_dashboard,
              "set_goal": set_goal, "get_reports": get_reports}
    default_skill = "get_dashboard"


CARD = AgentCard(
    name="FitTime Consumer",
    description="Агент аналітики FitTime: читає дані analytics-service і робить висновки про прогрес тренувань.",
    url=f"http://127.0.0.1:{PORT}/",
    version="1.0.0",
    default_input_modes=["text/plain", "application/json"],
    default_output_modes=["text/plain", "application/json"],
    capabilities=AgentCapabilities(streaming=True),
    skills=[
        AgentSkill(id="analyze_progress", name="Аналіз прогресу",
                   description="Чекає, поки подія тренування дійде до Analytics, і повертає дашборд та висновок.",
                   tags=["analytics", "progress"], examples=["analyze_progress expected_min=40"]),
        AgentSkill(id="get_dashboard", name="Дашборд", description="Хвилини за тиждень, за категоріями, ціль.",
                   tags=["analytics"], examples=["get_dashboard"]),
        AgentSkill(id="set_goal", name="Тижнева ціль", description="Встановлює ціль у хвилинах (10-3000).",
                   tags=["analytics", "goal"], examples=["set_goal target_min=150"]),
        AgentSkill(id="get_reports", name="Тижневі звіти", description="Звіти за останні тижні.",
                   tags=["analytics"], examples=["get_reports"]),
    ],
)

if __name__ == "__main__":
    print(f"Consumer-агент на http://127.0.0.1:{PORT}/  (картка: /.well-known/agent-card.json)", flush=True)
    serve(CARD, ConsumerExecutor(), PORT)
