@echo off
setlocal
cd /d "%~dp0" || goto :project_error
if not exist "se_agent\workbench.py" goto :project_error

rem Prefer the project-local CodeBuddy installation. Keep the API launcher available.
if /i "%~1"=="--api" goto :api
if exist ".venv\codebuddy\node_modules\.bin\codebuddy.cmd" goto :codebuddy
if exist ".venv\codebuddy\package.json" goto :missing_cli
if /i "%~1"=="--codebuddy" goto :missing_cli

:api

if defined SE_AGENT_PYTHON (
    call :check_python "%SE_AGENT_PYTHON%"
    if not errorlevel 1 goto :run
    echo SE_AGENT_PYTHON must point to a working Python 3.10 or newer.
    pause
    exit /b 1
)

call :check_python "%~dp0.venv\Scripts\python.exe"
if not errorlevel 1 goto :run
if defined CONDA_PREFIX (
    call :check_python "%CONDA_PREFIX%\python.exe"
    if not errorlevel 1 goto :run
)
where.exe py >nul 2>nul
if not errorlevel 1 (
    call :check_python py -3
    if not errorlevel 1 goto :run
)
where.exe python >nul 2>nul
if not errorlevel 1 (
    call :check_python python
    if not errorlevel 1 goto :run
)
call :check_python "%SystemDrive%\Anaconda\python.exe"
if not errorlevel 1 goto :run
call :check_python "%~d0\Anaconda\python.exe"
if not errorlevel 1 goto :run
echo Python 3.10+ was not found. Install Python or set SE_AGENT_PYTHON to python.exe.
pause
exit /b 1

:run
%PY_EXE% %PY_ARG% -m se_agent.workbench --port 8008
:finished
set "WORKBENCH_EXIT=%ERRORLEVEL%"
if not "%WORKBENCH_EXIT%"=="0" pause
exit /b %WORKBENCH_EXIT%

:codebuddy
if not exist ".venv\Scripts\python.exe" goto :missing_cli
where.exe node.exe >nul 2>nul || goto :missing_cli
set "SE_AGENT_CODEBUDDY_EXECUTABLE=%~dp0.venv\codebuddy\node_modules\.bin\codebuddy.cmd"
set "SE_AGENT_API_KEY="
set "SE_AGENT_REPO="
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PATH=%~dp0.venv\Scripts;%~dp0.venv\codebuddy\node_modules\.bin;%PATH%"
echo Starting SE-Agent with CodeBuddy CLI. Keep this window open.
".venv\Scripts\python.exe" -B -m se_agent.workbench --codebuddy --db "data\workbench.sqlite3" --port 8008 --open-browser
goto :finished

:missing_cli
echo Check Node.js, .venv and .venv\codebuddy. Run start-local.cmd --api for API mode.
pause
exit /b 1

:check_python
%1 %2 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>nul
if errorlevel 1 exit /b 1
set "PY_EXE=%1"
set "PY_ARG=%2"
exit /b 0

:project_error
echo Project files not found. Run start-local.cmd from the extracted project folder.
pause
exit /b 1
