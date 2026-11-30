@echo off
chcp 65001 >nul
cd /d "%~dp0ai_agents"
if not exist .venv python -m venv .venv
.venv\Scripts\python -m pip install -q -r requirements.txt -r requirements-dev.txt
if not exist .env copy .env.example .env >nul
echo Готово. Ключ Gemini записується у ai_agents\.env
