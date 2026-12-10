@echo off
setlocal
title Import PST
cd /d "%~dp0"
call "%~dp0_srodowisko.bat"
if errorlevel 1 goto :koniec
rem Przeciagnij na ten plik jeden lub kilka plikow .pst albo folder z eksportem Purview.
"%~dp0.venv\Scripts\python.exe" "%~dp0importuj.py" %*
:koniec
echo.
pause
