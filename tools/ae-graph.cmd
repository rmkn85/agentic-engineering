@echo off
setlocal
set "DIR=%~dp0"
set "PY=python"
for /d %%D in ("%DIR%..\..\.agent-cache\toolchain\*") do if exist "%%D\venv\Scripts\python.exe" set "PY=%%D\venv\Scripts\python.exe"
for /d %%D in ("%DIR%..\.agent-cache\toolchain\*") do if exist "%%D\venv\Scripts\python.exe" set "PY=%%D\venv\Scripts\python.exe"
"%PY%" "%DIR%ae_graph.py" %*
