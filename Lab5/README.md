# FitTime — ЛР5

Мікросервісна система FitTime з CORS на gateway, входом через Keycloak (OAuth2 Authorization Code) і JWT-скоупами.

## Вимоги

- Docker Desktop
- Python 3.10+ і `pip install httpx` (для демо-скрипта)

## Запуск

```
run.bat
```

Перший запуск довгий: збираються образи, Keycloak імпортує realm `fittime`.

## Перевірка

```
python demo\demo_lab5.py
```

Скрипт перевіряє CORS preflight, проходить Authorization Code Flow для користувачів `athlete` і `viewer` та викликає API з різними скоупами.

Вхід вручну: відкрити http://localhost:8000/api/auth/login — форма Keycloak (`athlete` / `athlete123`, `viewer` / `viewer123`), після входу сторінка поверне access token.

Адмін-консоль Keycloak: http://localhost:8081 (`admin` / `admin`).

## Зупинка

```
stop.bat
```
