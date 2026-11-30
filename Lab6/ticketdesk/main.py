"""Умовний трекер інцидентів: сюди n8n створює тікети (заміна Jira/Slack для навчального стенду)."""
import time
from itertools import count

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="ticket-desk")
tickets: list[dict] = []
ids = count(1)


class TicketIn(BaseModel):
    title: str
    severity: str = "warning"
    status: str = "firing"
    service: str = ""
    description: str = ""


@app.post("/tickets", status_code=201)
async def create(body: TicketIn):
    ticket = {"id": f"INC-{next(ids):03d}", "created": time.strftime("%H:%M:%S"), **body.model_dump()}
    tickets.append(ticket)
    return ticket


@app.get("/tickets")
async def list_tickets():
    return tickets


@app.get("/", response_class=HTMLResponse)
async def page():
    rows = "".join(
        f"<tr><td>{t['id']}</td><td>{t['created']}</td><td>{t['severity']}</td><td>{t['status']}</td>"
        f"<td>{t['service']}</td><td>{t['title']}</td></tr>" for t in reversed(tickets))
    return ("<html><head><meta charset='utf-8'><title>Incidents</title><meta http-equiv='refresh' content='5'>"
            "<style>body{font:16px sans-serif;margin:24px}table{border-collapse:collapse}td,th{border:1px solid #999;padding:6px 10px}"
            "th{background:#eee}</style></head><body><h2>Incident desk</h2><table><tr><th>ID</th><th>Час</th><th>Severity</th>"
            f"<th>Статус</th><th>Сервіс</th><th>Тікет</th></tr>{rows}</table></body></html>")
