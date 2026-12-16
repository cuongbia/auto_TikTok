@echo off
cd /d "%~dp0"
python -m PyInstaller --noconfirm --windowed --onedir --distpath build/release-stage --name auto_TikTok --collect-all playwright main.py
if errorlevel 1 exit /b 1
python -m PyInstaller --noconfirm --windowed --onefile --name auto_TikTok_updater update_helper.py
if errorlevel 1 exit /b 1
python tools/install_local_build.py
if errorlevel 1 exit /b 1
copy /Y README.md dist\auto_TikTok\README.md >nul
if errorlevel 1 pause
