import os

import httpx

GATEWAY = os.getenv("FITTIME_GATEWAY", "http://127.0.0.1:8000")
USERNAME = os.getenv("FITTIME_USER", "agent")
PASSWORD = os.getenv("FITTIME_PASSWORD", "agent-pass-1")


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


class FitTimeClient:
    def __init__(self, base=GATEWAY, username=USERNAME, password=PASSWORD):
        self.base = base.rstrip("/")
        self.username = username
        self.password = password
        self.token = None
        self.http = httpx.Client(timeout=15.0)

    def login(self):
        creds = {"username": self.username, "password": self.password}
        r = self.http.post(f"{self.base}/api/users/login", json=creds)
        if r.status_code == 401:
            self.http.post(f"{self.base}/api/users/register", json=creds)
            r = self.http.post(f"{self.base}/api/users/login", json=creds)
        if r.status_code != 200:
            raise ApiError(r.status_code, "не вдалося увійти")
        self.token = r.json()["access_token"]

    def request(self, method, path, json=None, params=None):
        if not self.token:
            self.login()
        for attempt in (1, 2):
            r = self.http.request(method, f"{self.base}{path}", json=json, params=params,
                                  headers={"Authorization": f"Bearer {self.token}"})
            if r.status_code == 401 and attempt == 1:
                self.login()
                continue
            break
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(r.status_code, detail)
        return r.json()

    def get(self, path, **params):
        return self.request("GET", path, params=params or None)

    def post(self, path, body=None):
        return self.request("POST", path, json=body)

    def put(self, path, body=None):
        return self.request("PUT", path, json=body)
