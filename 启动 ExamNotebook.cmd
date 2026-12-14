@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto run
if exist ".venv\" goto incomplete

where uv.exe >nul 2>&1
if errorlevel 1 goto python_launcher
echo Preparing the Python 3.12 environment...
uv venv --python 3.12 .venv
if errorlevel 1 goto failed
goto run

:python_launcher
where py.exe >nul 2>&1
if errorlevel 1 goto python_path
py -3.12 -c "import sys" >nul 2>&1
if errorlevel 1 goto python_path
echo Preparing the Python 3.12 environment...
py -3.12 -m venv .venv
if errorlevel 1 goto failed
goto run

:python_path
python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
if errorlevel 1 (
    echo ExamNotebook needs uv or Python 3.12. Install one, then double-click again.
    goto failed
)
echo Preparing the Python 3.12 environment...
python -m venv .venv
if errorlevel 1 goto failed
goto run

:incomplete
echo The existing .venv is incomplete. Rename it, then double-click again.
goto failed

:run
".venv\Scripts\python.exe" -X utf8 scripts\start_workbench.py %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
popd
if /i not "%~1"=="--no-browser" pause
exit /b 1
