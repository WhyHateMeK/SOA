# ЛР3. FitTime: Transactional Outbox / Inbox та SAGA

## Що потрібно

* Docker Desktop (Compose v2)
* Python 3.10+ (бібліотек не треба)

Вільні порти: 8000, 8080, 15672. Якщо запущена ЛР2, спершу зупини її (`docker compose down -v` у папці ЛР2).

## Запуск

Двічі клікнути `run.bat`, або вручну:

```
docker compose up --build -d
python demo_lab3.py all
```

Окремі сценарії:

```
python demo_lab3.py success
python demo_lab3.py dlq
python demo_lab3.py timeout
python demo_lab3.py outbox
python demo_lab3.py duplicate
```

Сценарії `timeout` та `outbox` самі керують контейнерами через `docker compose`, тому запускай їх із цієї папки.

Регресійний сценарій ЛР2: `python demo_lab2_regression.py`.

Зупинити й прибрати все: `stop.bat` або `docker compose down -v`.

## Інтерфейси

* RabbitMQ: http://localhost:15672 (`fittime` / `fittime`)
* Traefik: http://localhost:8080/dashboard/

## Перегляд баз

```
docker compose exec postgres psql -U fittime -d workout_db -c "SELECT id, event_type, status, attempts FROM outbox ORDER BY id"
docker compose exec postgres psql -U fittime -d workout_db -c "SELECT saga_id, session_id, state, reason FROM sagas"
docker compose exec postgres psql -U fittime -d workout_db -c "SELECT saga_id, at, step FROM saga_steps ORDER BY id"
docker compose exec postgres psql -U fittime -d analytics_db -c "SELECT event_type, status, duplicates FROM inbox"
```
