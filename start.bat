@echo off
cd /d "%~dp0"
echo Starting Lumina Photos on http://localhost:8000 ...
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
pause
