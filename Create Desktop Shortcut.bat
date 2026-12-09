@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$desktop = [Environment]::GetFolderPath('Desktop');" ^
  "$wsh = New-Object -ComObject WScript.Shell;" ^
  "$sc = $wsh.CreateShortcut((Join-Path $desktop 'CourseVault.lnk'));" ^
  "$pyw = Join-Path '%APP_DIR%' 'runtime\pythonw.exe';" ^
  "if (-not (Test-Path $pyw)) { $pyw = 'pythonw.exe' };" ^
  "$sc.TargetPath = $pyw;" ^
  "$sc.Arguments = '\"%APP_DIR%\canvas_downloader.py\"';" ^
  "$sc.WorkingDirectory = '%APP_DIR%';" ^
  "$sc.Description = 'CourseVault - Multi-LMS Course Materials Manager';" ^
  "$sc.IconLocation = '%APP_DIR%\app_icon.ico,0';" ^
  "$sc.Save();"

echo.
echo Desktop shortcut "CourseVault" has been created!
echo You can now launch CourseVault directly from your Desktop.
echo.
pause
