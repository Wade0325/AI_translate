@echo off
rem Keep this file ASCII-only: cmd misreads the line after one that has multi-byte characters (UTF-8 under chcp
rem 65001) and runs the rest as commands
if exist "%~dp0runtime\python.exe" goto :run
echo runtime\python.exe was not found. Please extract the whole zip again.
pause
exit /b 1

:run
"%~dp0runtime\python.exe" -I -X utf8 "%~dp0bin\start.py" %*
exit /b %ERRORLEVEL%
