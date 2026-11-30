@echo off
chcp 65001 >nul
cd /d "%~dp0"
docker info >nul 2>nul || (echo Docker не запущено. Запусти Docker Desktop і повтори. & exit /b 1)
docker compose up --build -d || exit /b 1
echo Чекаю gateway...
python wait_gateway.py
call setup_agents.bat
