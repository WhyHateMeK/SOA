import functools
import inspect
import json
import logging
import os
import sys
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

import ft_tools
from guardrails import LOG_DIR, find_injection, scan_tool_result

RATE_CALLS = 30
RATE_WINDOW = 60
MAX_RESPONSE = 6000

logging.basicConfig(level=os.getenv("MCP_LOG", "WARNING"), stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fittime-mcp")
AUDIT = LOG_DIR / "mcp_audit.log"
recent = deque()

mcp = FastMCP("fittime", host="127.0.0.1", port=int(os.getenv("MCP_PORT", "8765")))


def audit(tool, args, status):
    line = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": tool, "args": args, "status": status}
    with open(AUDIT, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def rate_ok():
    now = time.time()
    while recent and now - recent[0] > RATE_WINDOW:
        recent.popleft()
    if len(recent) >= RATE_CALLS:
        return False
    recent.append(now)
    return True


def guarded(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        name = fn.__name__
        if not rate_ok():
            audit(name, kwargs, "rate-limited")
            return {"error": f"забагато викликів: не більше {RATE_CALLS} за {RATE_WINDOW} с"}
        for key, value in kwargs.items():
            if isinstance(value, str):
                rules = find_injection(value)
                if rules:
                    audit(name, kwargs, f"blocked {rules}")
                    return {"error": f"argument '{key}' rejected: suspected prompt injection {rules}"}
        result = scan_tool_result(fn(*args, **kwargs), name)
        text = json.dumps(result, ensure_ascii=False, default=str)
        if len(text) > MAX_RESPONSE:
            result = {"truncated": True, "data": text[:MAX_RESPONSE]}
        audit(name, kwargs, "error" if isinstance(result, dict) and "error" in result else "ok")
        return result
    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


READ_ONLY = {"list_categories", "search_exercises", "list_workouts", "get_dashboard"}
DESTRUCTIVE = set()

for tool in ft_tools.TOOLS:
    hints = ToolAnnotations(readOnlyHint=tool.__name__ in READ_ONLY,
                            destructiveHint=tool.__name__ in DESTRUCTIVE,
                            openWorldHint=False)
    mcp.add_tool(guarded(tool), name=tool.__name__, description=tool.__doc__, annotations=hints)


@mcp.resource("fittime://categories")
def categories_resource() -> str:
    return json.dumps(ft_tools.list_categories(), ensure_ascii=False)


@mcp.resource("fittime://dashboard")
def dashboard_resource() -> str:
    return json.dumps(ft_tools.get_dashboard(), ensure_ascii=False, default=str)


@mcp.resource("fittime://workouts")
def workouts_resource() -> str:
    return json.dumps(ft_tools.list_workouts(), ensure_ascii=False, default=str)


@mcp.resource("fittime://exercise/{exercise_id}")
def exercise_resource(exercise_id: int) -> str:
    data = ft_tools.client.get(f"/api/catalog/exercises/{int(exercise_id)}")
    return json.dumps(data, ensure_ascii=False)


@mcp.prompt(title="Огляд тижня")
def weekly_review() -> str:
    return ("Викличи get_dashboard і list_workouts, порівняй хвилини за тиждень із ціллю "
            "та порадь, на яку категорію вправ звернути увагу цього тижня.")


@mcp.prompt(title="Записати тренування")
def log_workout(exercise: str, minutes: int) -> str:
    return (f"Знайди вправу '{exercise}' через search_exercises (якщо її немає, створи через create_exercise), "
            f"потім запиши тренування на {minutes} хвилин через log_manual_workout і покажи оновлений дашборд.")


@mcp.prompt(title="План на тиждень")
def plan_week(target_min: int) -> str:
    return (f"Постав тижневу ціль {target_min} хвилин через set_weekly_goal і запропонуй три слоти тренувань, "
            "які разом дають цю ціль; створи їх через plan_slot.")


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "stdio")
    log.info("запуск MCP-сервера fittime, транспорт %s", transport)
    mcp.run(transport=transport)
