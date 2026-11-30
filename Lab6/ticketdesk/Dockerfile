FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.165.0 "uvicorn[standard]==0.54.0"
COPY main.py /app/
EXPOSE 8090
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8090"]
