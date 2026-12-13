@echo off
setlocal
set "APP=%~dp0desktop\node_modules\electron\dist\electron.exe"
if not exist "%APP%" (
  echo Desktop runtime is missing. Run: cd desktop ^&^& npm install ^&^& node node_modules\electron\install.js
  pause
  exit /b 1
)
start "" "%APP%" "%~dp0desktop"
