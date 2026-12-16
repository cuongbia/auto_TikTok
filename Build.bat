@echo off
cd /d "%~dp0"
python -m PyInstaller --noconfirm --windowed --onedir --name auto_TikTok --collect-all playwright main.py
if errorlevel 1 exit /b 1
python -m PyInstaller --noconfirm --windowed --onefile --name auto_TikTok_updater update_helper.py
if errorlevel 1 exit /b 1
copy /Y dist\auto_TikTok_updater.exe dist\auto_TikTok\auto_TikTok_updater.exe >nul
copy /Y README.md dist\auto_TikTok\README.md >nul
if errorlevel 1 pause
