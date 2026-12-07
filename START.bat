@echo off
setlocal
cd /d "%~dp0"
title Local AI Harness
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ was not found. Install from https://www.python.org/downloads/
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 goto failed
)
echo Installing / checking dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
REM Ollama is optional. Choose Groq BYOK in the Active Model selector if you do not
REM have Ollama installed or do not want local inference.
where ollama >nul 2>nul
if errorlevel 1 (
  echo Ollama not found. The app will still start; configure Groq BYOK in Settings.
) else (
  echo Ollama detected. Make sure your preferred model is pulled before selecting it.
)
echo Starting Nova...
".venv\Scripts\python.exe" app\webapp.py
if errorlevel 1 pause
exit /b 0
:failed
echo Setup failed. Check the error above.
pause
exit /b 1
