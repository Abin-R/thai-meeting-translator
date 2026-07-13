@echo off
REM ===========================================================
REM  Meeting Translator - one-time setup for Windows
REM  Double-click this ONCE. After that, use:
REM      "Start Meeting Translator.bat"
REM ===========================================================
setlocal
cd /d "%~dp0"

echo ===========================================================
echo   Meeting Translator - Windows setup
echo ===========================================================
echo.

REM --- Check Python is installed -----------------------------
where python >nul 2>&1
if errorlevel 1 (
  echo ERROR: Python is not installed, or not on PATH.
  echo.
  echo   1. Download Python 3 from https://www.python.org/downloads/
  echo   2. During install, TICK the box "Add Python to PATH"
  echo   3. Then run this file again.
  echo.
  pause
  exit /b 1
)

REM --- Create the virtual environment ------------------------
echo [1/3] Creating the Python environment...
if not exist venv (
  python -m venv venv
  if errorlevel 1 goto fail
) else (
  echo       already exists - skipping.
)

REM --- Install the app's packages ----------------------------
echo [2/3] Installing app packages ^(this can take a few minutes^)...
venv\Scripts\python.exe -m pip install --upgrade pip --quiet
venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto fail

REM --- Install NVIDIA GPU support ----------------------------
REM  These give CTranslate2 the cuBLAS/cuDNN libraries it needs to use the
REM  GeForce GPU. Without them the app still runs, but only on the CPU.
echo [3/3] Installing NVIDIA GPU support ^(cuBLAS + cuDNN^)...
venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
if errorlevel 1 (
  echo.
  echo   WARNING: GPU libraries did not install.
  echo   The app will still work, but on the CPU ^(slower^).
  echo.
)

echo.
echo ===========================================================
echo   Setup complete.
echo.
echo   Now double-click:  "Start Meeting Translator.bat"
echo.
echo   NOTE: the very first start downloads the Whisper model
echo   ^(about 3 GB^). That happens once and needs internet.
echo   Every meeting after that works fully offline.
echo ===========================================================
pause
exit /b 0

:fail
echo.
echo ===========================================================
echo   SETUP FAILED. Screenshot this window and send it over.
echo ===========================================================
pause
exit /b 1
