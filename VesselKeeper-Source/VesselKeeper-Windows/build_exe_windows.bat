@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%~dp0"
set "MSYS2_UCRT64=%SystemDrive%\msys64\ucrt64"
set "PY=%MSYS2_UCRT64%\python.exe"
set "VESSEL_KEEPER_BUILD=windows11-exe"
set "VK_DEBUG_CONSOLE=0"

if /I "%~1"=="DEBUG" set "VK_DEBUG_CONSOLE=1"

if not exist "%PY%" (
  echo MSYS2 UCRT64 Python not found at "%PY%".
  echo Run setup_windows.ps1 first.
  pause
  exit /b 1
)

set "PATH=%MSYS2_UCRT64%\bin;%PATH%"
set "GI_TYPELIB_PATH=%MSYS2_UCRT64%\lib\girepository-1.0"
set "PYTHONPATH=%ROOT%;%PYTHONPATH%"

echo Installing/updating PyInstaller...
"%PY%" -m pip install --upgrade pyinstaller
if errorlevel 1 goto :fail

if exist "%ROOT%build_exe_work" rmdir /S /Q "%ROOT%build_exe_work"
if exist "%ROOT%build_exe_dist" rmdir /S /Q "%ROOT%build_exe_dist"
if exist "%ROOT%release" rmdir /S /Q "%ROOT%release"
mkdir "%ROOT%release"

echo Building VesselKeeper.exe - GTK4/libadwaita...
"%PY%" -m PyInstaller --noconfirm --clean --distpath "%ROOT%build_exe_dist" --workpath "%ROOT%build_exe_work" "%ROOT%VesselKeeper_GTK4.spec"
if errorlevel 1 goto :fail

xcopy /E /I /Y "%ROOT%build_exe_dist\VesselKeeper\*" "%ROOT%release\VesselKeeper\" >nul
if errorlevel 1 goto :fail

copy /Y "%ROOT%README_WINDOWS.md" "%ROOT%release\VesselKeeper\" >nul

echo Creating release zip...
powershell -NoProfile -Command "Compress-Archive -Path '%ROOT%release\VesselKeeper\*' -DestinationPath '%ROOT%release\VesselKeeper-Windows-1.0.0.zip' -Force"
if errorlevel 1 goto :fail

echo.
echo BUILD_OK
echo Exe: %ROOT%release\VesselKeeper\VesselKeeper.exe
echo Zip: %ROOT%release\VesselKeeper-Windows-1.0.0.zip
echo.
pause
endlocal
exit /b 0

:fail
echo.
echo BUILD_FAILED
echo Check the PyInstaller output above. Run setup_windows.ps1 if GTK/PyGObject is missing.
pause
endlocal
exit /b 1
