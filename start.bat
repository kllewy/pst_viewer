@echo off
setlocal
title Przegladarka archiwow PST
cd /d "%~dp0"
call "%~dp0_srodowisko.bat"
if errorlevel 1 goto :koniec
"%~dp0.venv\Scripts\python.exe" "%~dp0uruchom.py" %*
:koniec
echo.
pause
