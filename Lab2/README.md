# ЛР2. FitTime: оркестрація та хореографія мікросервісів

## Що потрібно

* Docker Desktop (Compose v2)
* Python 3.10+ (лише для `demo_lab2.py`, зовнішніх бібліотек не треба)

Вільні порти: 8000 (gateway), 8080 (дашборд Traefik), 15672 (RabbitMQ).

## Запуск

Двічі клікнути `run.bat` (або запустити його з терміналу). Те саме вручну:

```
docker compose up --build -d
python demo_lab2.py
```

Перший збір образів займає кілька хвилин. `demo_lab2.py` сам чекає, поки gateway відповість, і проходить увесь сценарій.

Зупинити й прибрати все: `stop.bat` або `docker compose down -v`.

## Інтерфейси

* gateway: http://localhost:8000/api/catalog/categories
* Traefik: http://localhost:8080/dashboard/
* RabbitMQ: http://localhost:15672 (`fittime` / `fittime`)

## Масштабування

```
docker compose up -d --scale catalog-service=3 --scale workout-service=2 --scale analytics-service=2
python demo_lab2.py registry
python demo_lab2.py balance
```

## Circuit breaker

```
docker compose stop catalog-service
python demo_lab2.py breaker
docker compose start catalog-service
python demo_lab2.py breaker
```

Другий запуск `breaker` роби приблизно через 30 с після старту сервісу.

## Логи

```
docker compose logs -f workout-service analytics-service
```
