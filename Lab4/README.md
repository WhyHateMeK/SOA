# ЛР4. FitTime: AI-агенти (function calling, MCP, A2A)

## Що потрібно

* Docker Desktop (Compose v2)
* Python 3.10+
* Ключ Gemini у `ai_agents\.env` (рядок `GEMINI_API_KEY=...`, шаблон у `ai_agents\.env.example`)
* Node.js (лише для MCP Inspector)

Вільні порти: 8000, 8080, 15672 (система), 8765 (MCP), 9001 і 9002 (A2A-агенти). Якщо запущена інша лабораторна, спершу зупини її.

## Запуск

Двічі клікнути `run.bat`. Він піднімає систему, чекає gateway і створює віртуальне середовище `ai_agents\.venv` із залежностями. Те саме вручну:

```
docker compose up --build -d
cd ai_agents
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env
```

Далі всі команди виконуються в теці `ai_agents`.

## Завдання 1. Function calling

```
.venv\Scripts\python task1_function_calling\demos.py chain
.venv\Scripts\python task1_function_calling\demos.py budget
.venv\Scripts\python task1_function_calling\demos.py injection
.venv\Scripts\python task1_function_calling\demos.py indirect
```

Інтерактивний режим: `.venv\Scripts\python task1_function_calling\agent.py`

Журнали: `logs\token_usage.json`, `logs\injection_attempts.json`.

## Завдання 2. MCP-сервер

MCP Inspector (stdio):

```
.venv\Scripts\mcp dev task2_mcp_server\mcp_server.py
```

Streamable HTTP на `http://127.0.0.1:8765/mcp`:

```
set MCP_TRANSPORT=streamable-http
.venv\Scripts\python task2_mcp_server\mcp_server.py
```

Журнал викликів: `logs\mcp_audit.log`.

## Завдання 3. A2A

Два окремі вікна терміналу:

```
.venv\Scripts\python task3_a2a\consumer_agent.py
.venv\Scripts\python task3_a2a\producer_agent.py
```

Третє вікно, клієнт:

```
.venv\Scripts\python task3_a2a\a2a_client.py card
.venv\Scripts\python task3_a2a\a2a_client.py log "Dead Bug" strength 25
.venv\Scripts\python task3_a2a\a2a_client.py dashboard
.venv\Scripts\python task3_a2a\a2a_client.py ask "Запиши 20 хвилин кардіо"
.venv\Scripts\python task3_a2a\a2a_client.py inject
```

Agent Card: http://127.0.0.1:9001/.well-known/agent-card.json (Producer) і http://127.0.0.1:9002/.well-known/agent-card.json (Consumer).

## Тести

Працюють без Docker і без ключа Gemini:

```
.venv\Scripts\python -m pytest tests -q
```

## Зупинка

`stop.bat` або `docker compose down -v`.

Інтерфейси системи: Traefik http://localhost:8080/dashboard/, RabbitMQ http://localhost:15672 (`fittime` / `fittime`).
