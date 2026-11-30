# FitTime — ЛР6

Мікросервісна система FitTime зі спостережуваністю: метрики Prometheus, трасування Jaeger (OpenTelemetry), JSON-логи з trace id, дашборд Grafana, алерти Alertmanager і автоматичне створення тікетів через n8n.

## Вимоги

- Docker Desktop
- Python 3.10+ і `pip install httpx` (для генератора навантаження)

## Запуск

```
run.bat
```

Перший запуск довгий: збираються образи й завантажуються Prometheus, Grafana, Jaeger, Alertmanager, n8n, Keycloak.

## Адреси

| Що | Адреса |
|---|---|
| Gateway (Traefik) | http://localhost:8000 |
| Grafana (дашборд «FitTime – Observability») | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| Alertmanager | http://localhost:9093 |
| Jaeger | http://localhost:16686 |
| Тікети, які створює n8n | http://localhost:8090 |
| Keycloak | http://localhost:8081 (`admin` / `admin`) |

## Навантаження і перевірка

```
python loadgen\loadgen.py 120 4      # 120 с, 4 паралельні клієнти
python loadgen\demo_trace.py         # один запит: X-Trace-Id і логи за цим id
```

Перевірка алертів (поки працює навантаження):

```
docker compose stop workout-service            # ServiceDown
docker compose start workout-service

python loadgen\fault.py workout 1500 0         # HighLatencyP99
python loadgen\fault.py workout 0 0            # вимкнути

docker compose stop rabbitmq                   # OutboxLagHigh
docker compose start rabbitmq
```

Масштабування для розподілу запитів по інстансах: `docker compose up -d --scale workout-service=2`.

## Зупинка

```
stop.bat
```
