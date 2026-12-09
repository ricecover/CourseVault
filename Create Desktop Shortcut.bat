@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$desktop = [Environment]::GetFolderPath('Desktop');" ^
  "$wsh = New-Object -ComObject WScript.Shell;" ^
  "$sc = $wsh.CreateShortcut((Join-Path $desktop 'Canvas Course Downloader.lnk'));" ^
  "$sc.TargetPath = '%APP_DIR%\runtime\pythonw.exe';" ^
  "$sc.Arguments = '\"%APP_DIR%\canvas_downloader.py\"';" ^
  "$sc.WorkingDirectory = '%APP_DIR%';" ^
  "$sc.Description = 'PolyU Canvas Course Materials Downloader';" ^
  "$sc.IconLocation = '%APP_DIR%\app_icon.ico,0';" ^
  "$sc.Save();"

echo.
echo Desktop shortcut "Canvas Course Downloader" has been created!
echo You can now launch the app directly from your Desktop.
echo.
pause
