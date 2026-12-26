@echo off
chcp 65001 > nul
set PYTHONIOENCODING=utf-8
set HF_HOME=D:\AI_translate\models\hf_cache

set "PYTHON=%~dp0..\backend\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [ERROR] backend\.venv not found. Create it first: python -m venv backend\.venv
    exit /b 1
)

"%PYTHON%" "%~dp0diarization_pipeline.py" %*
exit /b %ERRORLEVEL%
