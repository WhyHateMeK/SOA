"""Штучна затримка / помилки в сервісі (для перевірки алертів).

python loadgen\\fault.py workout 1500 0     # +1500 мс до кожної відповіді
python loadgen\\fault.py workout 0 40       # 40 % запитів повертають 500
python loadgen\\fault.py workout 0 0        # вимкнути
"""
import sys

import httpx

from common import GATEWAY, PREFIX, token

service, delay, errors = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
r = httpx.put(f"{GATEWAY}{PREFIX[service]}/_fault", params={"delay_ms": delay, "error_pct": errors},
              headers={"Authorization": f"Bearer {token()}"}, timeout=10)
print(r.status_code, r.text)
