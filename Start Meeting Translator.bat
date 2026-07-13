@echo off
REM ===========================================================
REM  Meeting Translator - double-click this to run a meeting.
REM  Starts the app, then opens the live captions in the browser.
REM  Closing this black window stops the app.
REM ===========================================================
cd /d "%~dp0"

if not exist venv\Scripts\python.exe (
  echo Not set up on this PC yet.
  echo Please double-click "install_windows.bat" first.
  echo.
  pause
  exit /b 1
)

echo ===========================================================
echo   Meeting Translator - starting...
echo.
echo   The browser will open by itself in a few seconds.
echo   KEEP THIS WINDOW OPEN during the meeting.
echo   Close it when you are done to stop the app.
echo ===========================================================
echo.

REM Wait in the background until the server answers, then open the browser.
start "" /b powershell -WindowStyle Hidden -Command ^
  "for($i=0;$i -lt 120;$i++){try{Invoke-WebRequest 'http://localhost:8000' -TimeoutSec 1 -UseBasicParsing ^| Out-Null; Start-Process 'http://localhost:8000'; break}catch{Start-Sleep -Seconds 1}}"

REM Run the app in this window so closing the window stops it.
venv\Scripts\python.exe app.py

echo.
echo App stopped.
pause
