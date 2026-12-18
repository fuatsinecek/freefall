@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\freefall.exe" (
  ".venv\Scripts\freefall.exe" gui --tray --compact %*
) else (
  python -m freefall gui --tray --compact %*
)
endlocal
