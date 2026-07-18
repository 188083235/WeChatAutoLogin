@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python launcher not found. Install 64-bit Python 3.11 or 3.12 first.
  pause
  exit /b 1
)

py -m pip install --upgrade pip
if errorlevel 1 goto :failed
py -m pip install -r requirements.txt
if errorlevel 1 goto :failed

py -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name WeChatAutoLogin ^
  --collect-all pywinauto ^
  --hidden-import win32timezone ^
  wechat_auto_login.py
if errorlevel 1 goto :failed

copy /y config.json dist\config.json >nul
echo.
echo Build completed: %CD%\dist\WeChatAutoLogin.exe
echo Config copied to: %CD%\dist\config.json
pause
exit /b 0

:failed
echo.
echo [ERROR] Build failed. Review the messages above.
pause
exit /b 1
