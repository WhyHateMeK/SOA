# scheduler (worker без HTTP: лише публікує події за розкладом)
FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY common/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY common /app/common
COPY services/scheduler/ /app/

ENV SERVICE_NAME=scheduler
CMD ["python", "main.py"]
