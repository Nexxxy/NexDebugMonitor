@echo off
rem run.bat - start the debugMonitor daemon and open the web UI (without Git Bash).
rem Usage: run.bat [COMx or loop://] [baud]   - logic and details: run.ps1
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
exit /b %ERRORLEVEL%
