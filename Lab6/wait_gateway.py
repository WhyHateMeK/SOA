import time
import urllib.request

URLS = ["http://127.0.0.1:8000/api/catalog/categories",
        "http://127.0.0.1:8081/realms/fittime/.well-known/openid-configuration",
        "http://127.0.0.1:3000/api/health",
        "http://127.0.0.1:9090/-/ready"]

for url in URLS:
    for _ in range(150):
        try:
            urllib.request.urlopen(url, timeout=3)
            print("відповідає:", url)
            break
        except Exception:
            time.sleep(2)
