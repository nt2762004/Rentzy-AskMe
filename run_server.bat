@echo off
chcp 65001 > nul
set PYTHONIOENCODING=utf-8

echo ============================================================
echo   RENTZY ASKME AI ENGINE (100%% Cloud Infrastructure)
echo   PostgreSQL: Neon Serverless Cloud
echo   Vector DB:  Qdrant Cloud
echo   Session:    Redis Cloud
echo   LLM:        Google Gemini
echo ============================================================
echo.
echo Starting FastAPI Server...
echo Swagger UI: http://localhost:8000/docs
echo Admin UI:   http://localhost:8000/admin
echo Shop Demo:  http://localhost:8000/
echo.

.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

pause
