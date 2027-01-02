@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
where py >nul 2>nul
if errorlevel 1 (
  python -B "%~dp0prepare.py" %*
) else (
  py -3 -B "%~dp0prepare.py" %*
)
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
