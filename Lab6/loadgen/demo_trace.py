"""Один запит через gateway: показує X-Trace-Id і всі рядки логів сервісів з цим ідентифікатором."""
import subprocess
import time

import httpx

from common import GATEWAY, token

r = httpx.get(f"{GATEWAY}/api/analytics/dashboard", headers={"Authorization": f"Bearer {token()}"}, timeout=10)
trace_id = r.headers.get("x-trace-id")
print("статус:", r.status_code)
print("X-Trace-Id:", trace_id)
print()
time.sleep(2)
logs = subprocess.run(["docker", "compose", "logs", "--no-log-prefix", "--since", "1m"],
                      capture_output=True, text=True, encoding="utf-8").stdout
for line in logs.splitlines():
    if trace_id and trace_id in line:
        print(line)
