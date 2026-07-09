@echo off
cd /d "%~dp0"

where docker >nul 2>nul
if errorlevel 1 (
  echo Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/
  pause & exit /b 1
)
docker info >nul 2>nul
if errorlevel 1 (
  echo Docker Desktop isn't running. Start it, then run this again.
  pause & exit /b 1
)

echo Building and starting Vapor Sim (first run downloads OpenFOAM - a few minutes)...
docker compose -f docker-compose.standalone.yml up --build -d

echo Waiting for the app to be ready...
for /l %%i in (1,1,150) do (
  curl -sf http://localhost:7888/health >nul 2>nul && goto :ready
  timeout /t 2 >nul
)
:ready
start "" http://localhost:7888
