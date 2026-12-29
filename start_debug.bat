@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [MaimaiCabDock] Starting with debug console...
python app.py %*
pause
