@echo off
chcp 65001 >nul
cd /d "%~dp0"
REM XuanFrame 打包工具：產生 dist\XuanFrame（免安裝版）和 output\XuanFrame-Setup-版本.exe（安裝檔）
echo ==========================================
echo   XuanFrame 打包工具
echo ==========================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [錯誤] 找不到 Python，請先安裝 Python 並勾選 Add python.exe to PATH
  pause & exit /b 1
)
if not exist "libmpv-2.dll" (
  echo [錯誤] 這個資料夾裡沒有 libmpv-2.dll（播放核心），請看 README 下載後放進來
  pause & exit /b 1
)
if not exist "ffmpeg.exe" (
  echo [錯誤] 這個資料夾裡沒有 ffmpeg.exe，請看 README 下載後放進來
  pause & exit /b 1
)

echo [1/3] 確認打包需要的套件（已經裝過就會跳過）...
python -m pip install pyinstaller python-mpv customtkinter tkinterdnd2
if errorlevel 1 ( echo [錯誤] 套件安裝失敗 & pause & exit /b 1 )

echo.
echo [2/3] 打包成 XuanFrame.exe（不會出現黑色視窗）...
set ICON=
if exist "icon.ico" set ICON=--icon icon.ico
REM customtkinter 有主題檔、tkinterdnd2 有拖曳用的 DLL，都要一起帶進去；numpy 用不到，不要包
python -m PyInstaller --noconfirm --clean --windowed --onedir --name XuanFrame %ICON% ^
  --collect-data customtkinter --collect-all tkinterdnd2 --exclude-module numpy player.py
if errorlevel 1 ( echo [錯誤] 打包失敗 & pause & exit /b 1 )
copy /y "libmpv-2.dll" "dist\XuanFrame\" >nul
copy /y "ffmpeg.exe" "dist\XuanFrame\" >nul
echo    完成：dist\XuanFrame\XuanFrame.exe

echo.
echo [3/3] 製作安裝檔...
set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC="%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set ISCC="%ProgramFiles%\Inno Setup 7\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC (
  echo [略過] 沒有安裝 Inno Setup，所以只產生了免安裝版：dist\XuanFrame
  pause & exit /b 0
)
%ISCC% /Q installer.iss
if errorlevel 1 ( echo [錯誤] 安裝檔製作失敗 & pause & exit /b 1 )

echo.
echo ==========================================
echo   全部完成！安裝檔在 output 資料夾裡
echo ==========================================
explorer output
pause
