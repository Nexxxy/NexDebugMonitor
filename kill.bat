@echo off
rem kill.bat - debugMonitor-Daemon auf dem HTTP-Port beenden (ohne Git Bash).
rem Aufruf: kill.bat   - Logik und Details: kill.ps1
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0kill.ps1" %*
exit /b %ERRORLEVEL%
