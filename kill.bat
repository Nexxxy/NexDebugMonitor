@echo off
rem kill.bat - stop the debugMonitor daemon on the HTTP port (without Git Bash).
rem Usage: kill.bat   - logic and details: kill.ps1
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0kill.ps1" %*
exit /b %ERRORLEVEL%
