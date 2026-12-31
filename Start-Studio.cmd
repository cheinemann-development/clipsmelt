@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PY=.venv-studio\Scripts\python.exe"
where ffmpeg.exe >nul 2>nul || goto :media
where ffprobe.exe >nul 2>nul || goto :media
ffmpeg -hide_banner -filters 2>nul | findstr /C:" subtitles " >nul || goto :media
ffmpeg -hide_banner -encoders 2>nul | findstr /C:"libx264 " >nul || goto :media
if exist "%PY%" goto :env
py -3.12 -m venv .venv-studio 2>nul
if exist "%PY%" goto :env
python -c "import sys; assert sys.version_info[:2] in ((3,11),(3,12),(3,13))" 2>nul || goto :python
python -m venv .venv-studio || goto :fail
:env
if not exist ".venv-studio\requirements.ok" goto :install
fc /b studio\requirements.txt .venv-studio\requirements.ok >nul 2>&1
if not errorlevel 1 goto :start
:install
echo Einmalige Einrichtung von ClipSmelt Studio ...
"%PY%" -m pip install --disable-pip-version-check -r studio\requirements.txt || goto :fail
"%PY%" -c "import win32crypt, faster_whisper, studio.app; assert studio.app.VUE.is_file()" || goto :fail
copy /y studio\requirements.txt .venv-studio\requirements.ok >nul
:start
"%PY%" -m studio
if errorlevel 1 goto :fail
exit /b 0
:media
echo Bitte FFmpeg mit libass und x264 installieren und das Fenster danach neu oeffnen.
echo winget install --id Gyan.FFmpeg -e
goto :fail
:python
echo Bitte Python 3.12 x64 installieren und das Fenster danach neu oeffnen.
echo winget install --id Python.Python.3.12 -e
:fail
echo Studio konnte nicht gestartet werden. Siehe WINDOWS.md
pause
exit /b 1
