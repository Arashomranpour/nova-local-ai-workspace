@echo off
REM Builds dist\Nova\Nova.exe and puts a "Nova" shortcut on your Desktop and Start menu.   (Windows, Python 3.10+)
setlocal
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.10+ was not found. Install it from https://www.python.org/downloads/ & pause & exit /b 1)
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller || goto failed
pyinstaller --noconfirm local_workspace.spec || goto failed
set EXE=%~dp0dist\Nova\Nova.exe
if not exist "%EXE%" goto failed
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=New-Object -ComObject WScript.Shell; foreach($d in @([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'))){ $l=$s.CreateShortcut((Join-Path $d 'Nova.lnk')); $l.TargetPath='%EXE%'; $l.WorkingDirectory='%~dp0dist\Nova'; $l.IconLocation='%EXE%,0'; $l.Description='Nova - Local AI Workspace'; $l.Save() }"
echo.
echo Done. Nova.exe is in dist\Nova and shortcuts were added to your Desktop and Start menu.
echo Copy credentials.json next to Nova.exe if you want Gmail. Keep the whole dist\Nova folder together.
pause
exit /b 0
:failed
echo Build failed. Check the error above.
pause
exit /b 1
