@echo off
setlocal
title DSH Search - Search test
where.exe node.exe >nul 2>nul
if errorlevel 1 (
  echo Install Node.js 22.19 or newer from https://nodejs.org/ and reopen this file.
  pause
  exit /b 1
)
node.exe "%~dp0check.mjs"
set result=%errorlevel%
pause
exit /b %result%
