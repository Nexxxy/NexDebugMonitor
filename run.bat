@echo off
rem run.bat - debugMonitor-Daemon starten und die Web-UI oeffnen (ohne Git Bash).
rem Aufruf: run.bat [COMx oder loop://] [baud]   - Logik und Details: run.ps1
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
exit /b %ERRORLEVEL%
