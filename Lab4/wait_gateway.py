import time
import urllib.request

for _ in range(120):
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/catalog/categories", timeout=3)
        print("gateway відповідає")
        break
    except Exception:
        time.sleep(2)
