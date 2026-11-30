import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "task3_a2a"))

import os
os.environ["FITTIME_GATEWAY"] = "http://127.0.0.1:18000"
os.environ.pop("GEMINI_API_KEY", None)


@pytest.fixture(scope="session", autouse=True)
def gateway():
    import fake_gateway
    server = uvicorn.Server(uvicorn.Config(fake_gateway.app, host="127.0.0.1", port=18000, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    time.sleep(1.0)
    yield
    server.should_exit = True
