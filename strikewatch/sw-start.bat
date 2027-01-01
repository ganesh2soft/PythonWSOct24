@echo off
rem strikewatch: sw-start.bat [live | check | test]
title strikewatch
chcp 65001 >nul
cd /d "%~dp0"
if exist "venv\sw-ready" goto run
echo First run: installing Python packages into strikewatch\venv ...
set "PY=py -3"
where py >nul 2>nul || set "PY=python"
%PY% -m venv venv || goto failed
venv\Scripts\python -m pip install --disable-pip-version-check -r sw-requirements.txt || goto failed
echo ok> "venv\sw-ready"
:run
if /i "%~1"=="test" (
  venv\Scripts\python sw_tests.py || goto failed
  echo Offline tests passed. Starting the simulated screen, Ctrl+C stops it.
  timeout /t 4 >nul
)
venv\Scripts\python sw-main.py %*
echo.
pause
exit /b
:failed
echo.
echo FAILED: see the message above.
pause
exit /b 1
