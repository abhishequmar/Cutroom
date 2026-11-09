@echo off
rem Cutroom launcher: builds the dashboard if needed, starts the server and opens the browser.
rem Usage:  start.bat           normal start
rem         start.bat rebuild   rebuild the dashboard first (after changing web\ code)
setlocal
cd /d "%~dp0"
title Cutroom

where uv >nul 2>nul
if errorlevel 1 (
  echo uv is not installed. Install it with:  winget install astral-sh.uv
  echo Then open a new terminal and run start.bat again.
  pause
  exit /b 1
)

where npm >nul 2>nul
if errorlevel 1 (
  echo Node.js is not installed. Install it from https://nodejs.org ^(version 20 or newer^).
  pause
  exit /b 1
)

if /i "%~1"=="rebuild" if exist "web\dist" rmdir /s /q "web\dist"

if not exist "web\dist\index.html" (
  echo Building the dashboard. This only happens the first time...
  pushd web
  if not exist "node_modules" (
    call npm install --no-fund --no-audit
    if errorlevel 1 goto :build_failed
  )
  call npm run build
  if errorlevel 1 goto :build_failed
  popd
)

uv run --project server cutroom --open
exit /b %errorlevel%

:build_failed
popd
echo.
echo The dashboard build failed. Scroll up to see the error.
pause
exit /b 1
