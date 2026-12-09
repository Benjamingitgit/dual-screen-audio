@echo off
rem Builds "Dual Screen Audio.exe" (standalone, with its own taskbar icon)
cd /d "%~dp0"
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed --name "Dual Screen Audio" --icon "%~dp0icon.ico" --add-data "%~dp0icon.ico;." --distpath "%~dp0." --workpath "%~dp0build" --specpath "%~dp0build" "%~dp0dual_audio.pyw"
