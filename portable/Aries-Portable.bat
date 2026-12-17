@echo off
rem Aries Portable launcher. Works from the Aries folder root OR its
rem portable\ subfolder. All data lives in AriesData beside the app,
rem so Aries travels PC to PC on the SSD. See PORTABLE.md.
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%aries" set "ROOT=%~dp0..\"
cd /d "%ROOT%"
set "ARIES_HOME=%ROOT%AriesData"
set "ARIES_PORTABLE=1"
if not exist "%ARIES_HOME%" mkdir "%ARIES_HOME%"
if exist "%ROOT%Aries.exe" (
  start "" "%ROOT%Aries.exe"
  exit /b 0
)
where py >nul 2>nul && (py -m aries.service & exit /b %errorlevel%)
python -m aries.service
endlocal
