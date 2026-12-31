@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "STUDIO_ENV=.venv-studio"
if "%~1"=="3.13" set "STUDIO_ENV=.venv-studio-313"
if "%~1"=="" if exist ".venv-studio-313\requirements.ok" set "STUDIO_ENV=.venv-studio-313"
set "PY=%STUDIO_ENV%\Scripts\python.exe"
set "STAMP=%STUDIO_ENV%\requirements.ok"
where ffmpeg.exe >nul 2>nul || goto :media
where ffprobe.exe >nul 2>nul || goto :media
ffmpeg -hide_banner -filters 2>nul | findstr /C:" subtitles " >nul || goto :media
ffmpeg -hide_banner -encoders 2>nul | findstr /C:"libx264 " >nul || goto :media
if "%STUDIO_ENV%"==".venv-studio-313" goto :py313
if exist "%PY%" goto :env
py -3.12 -I -V >nul 2>&1 || goto :default
py -3.12 -I -m venv --without-pip .venv-studio || goto :fail
goto :env
:default
python -I -c "import sys; sys.exit(sys.version_info[:2] not in ((3,11),(3,12),(3,13)))" 2>nul || goto :python
python -I -m venv --without-pip .venv-studio || goto :fail
goto :env
:py313
echo Verwende separate Python 3.13-Umgebung in %STUDIO_ENV% ...
if exist "%PY%" goto :check313
py -3.13 -I -m venv --without-pip "%STUDIO_ENV%" || goto :fail
:check313
"%PY%" -I -c "import sys; sys.exit(sys.prefix == sys.base_prefix or sys.version_info[:2] != (3,13) or sys.maxsize <= 2**32)" || goto :invalid
goto :ready
:env
"%PY%" -I -c "import sys; sys.exit(sys.prefix == sys.base_prefix)" || goto :invalid
"%PY%" -I -m pip --version >nul 2>&1 && goto :ready
echo Richte pip in .venv-studio ein ...
"%PY%" -I -m ensurepip --upgrade --default-pip
"%PY%" -I -m pip --version >nul 2>&1 && goto :install
echo Zweiter Versuch mit dem pip von Python 3.12 ...
py -3.12 -I -m pip --python "%PY%" install --disable-pip-version-check pip || goto :piperror
"%PY%" -I -m pip --version || goto :piperror
goto :install
:ready
if not exist "%STAMP%" goto :install
fc /b studio\requirements.txt "%STAMP%" >nul 2>&1
if not errorlevel 1 goto :start
:install
echo Einmalige Einrichtung von ClipSmelt Studio ...
if not "%STUDIO_ENV%"==".venv-studio-313" goto :pipinstall
where uv.exe >nul 2>nul || goto :pip313
uv.exe pip install --python "%PY%" -r studio\requirements.txt || goto :fail
goto :verify
:pip313
py -3.13 -I -m pip --version >nul 2>&1 || goto :seed313
py -3.13 -I -m pip --python "%PY%" install --disable-pip-version-check -r studio\requirements.txt || goto :fail
goto :verify
:seed313
"%PY%" -I -m ensurepip --upgrade --default-pip || goto :fail
:pipinstall
"%PY%" -I -m pip install --disable-pip-version-check -r studio\requirements.txt || goto :fail
:verify
"%PY%" -c "import win32crypt, faster_whisper, studio.app; assert studio.app.VUE.is_file()" || goto :fail
copy /y studio\requirements.txt "%STAMP%" >nul || goto :fail
:start
"%PY%" -m studio
if errorlevel 1 goto :fail
exit /b 0
:invalid
echo %STUDIO_ENV% ist keine funktionsfaehige virtuelle Umgebung. Keine Pakete installiert.
goto :fail
:piperror
echo pip fehlt in .venv-studio. Mit Python 3.13 alternativ Start-Studio.cmd 3.13 ausfuehren.
goto :fail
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
