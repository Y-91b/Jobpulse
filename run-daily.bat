@echo off
rem ===================================================================
rem  JobPulse daily run - scrape Boss Zhipin and push to Feishu group
rem  Triggered by Windows Task Scheduler every day.
rem  All output is appended to logs\daily.log
rem ===================================================================
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

set "LOGDIR=%~dp0logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
set "LOG=%LOGDIR%\daily.log"

echo. >> "%LOG%"
echo ================ START %date% %time% ================ >> "%LOG%"

rem ---------- 1. make sure the Docker engine is up ----------
docker info >nul 2>&1
if not errorlevel 1 goto engine_ready

echo [%time%] Docker engine not running, launching Docker Desktop... >> "%LOG%"
if exist "%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe" (
    start "" "%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe"
) else if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" (
    start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
) else (
    echo [%time%] ERROR: Docker Desktop.exe not found. >> "%LOG%"
    exit /b 2
)

set /a tries=0
:wait_engine
set /a tries+=1
timeout /t 5 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 goto engine_ready
if !tries! lss 60 goto wait_engine
echo [%time%] ERROR: Docker engine still not ready after 5 minutes, abort. >> "%LOG%"
exit /b 3

rem ---------- 2. run the one-shot pipeline ----------
:engine_ready
echo [%time%] Engine ready. Running pipeline... >> "%LOG%"
docker compose up >> "%LOG%" 2>&1
set "RC=%errorlevel%"
echo [%time%] Pipeline finished, exit code %RC% >> "%LOG%"
echo ================ END   %date% %time% ================ >> "%LOG%"
endlocal & exit /b %RC%
