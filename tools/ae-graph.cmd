@echo off
setlocal
set "DIR=%~dp0"
set "PY="
for /d %%D in ("%DIR%..\..\.agent-cache\toolchain\*") do if exist "%%D\ready.json" if exist "%%D\venv\Scripts\python.exe" set "PY=%%D\venv\Scripts\python.exe"
for /d %%D in ("%DIR%..\.agent-cache\toolchain\*") do if exist "%%D\ready.json" if exist "%%D\venv\Scripts\python.exe" set "PY=%%D\venv\Scripts\python.exe"
if defined PY (
  "%PY%" "%DIR%ae_graph.py" %*
  exit /b %errorlevel%
)
where python >nul 2>nul
if not errorlevel 1 (
  python "%DIR%ae_graph.py" %*
  exit /b %errorlevel%
)
py -3 "%DIR%ae_graph.py" %*
exit /b %errorlevel%
