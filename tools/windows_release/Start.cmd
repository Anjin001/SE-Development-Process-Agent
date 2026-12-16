@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if not exist "runtime\python.exe" goto :missing
if not exist "app\launch.py" goto :missing
"runtime\python.exe" -I -S -B -u -X utf8 "app\launch.py" %*
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" if /i not "%~1"=="--no-browser" pause
exit /b %RESULT%

:missing
echo Missing files. Extract the complete ZIP before running Start.cmd.
popd
if /i not "%~1"=="--no-browser" pause
exit /b 1
