@echo off
setlocal
set "DIR=%~dp0"
where python >nul 2>nul
if not errorlevel 1 (
  python "%DIR%quiet_run.py" %*
  exit /b %errorlevel%
)
py -3 "%DIR%quiet_run.py" %*
exit /b %errorlevel%
