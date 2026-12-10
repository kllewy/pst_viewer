@echo off
rem Przygotowuje srodowisko Pythona (.venv) w folderze programu - tylko przy pierwszym uruchomieniu.
set "APP=%~dp0"
if exist "%APP%.venv\Scripts\python.exe" (
  "%APP%.venv\Scripts\python.exe" -c "import pypff, flask, waitress" 2>nul && exit /b 0
)
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>nul && set "PY=python"
if not defined PY goto :brak_pythona
echo Pierwsze uruchomienie: przygotowuje srodowisko programu - jednorazowo, ok. 1 minuty...
if exist "%APP%.venv" rmdir /s /q "%APP%.venv"
%PY% -m venv "%APP%.venv"
if errorlevel 1 goto :blad_venv
"%APP%.venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r "%APP%requirements.txt"
if errorlevel 1 goto :blad_pip
exit /b 0

:brak_pythona
echo.
echo Nie znaleziono Pythona 3.9 lub nowszego.
echo Zainstaluj go poleceniem:   winget install Python.Python.3.13
echo albo ze strony python.org/downloads - przy instalacji zaznacz "Add python.exe to PATH".
echo Potem uruchom ten plik ponownie.
exit /b 1

:blad_venv
echo Nie udalo sie utworzyc srodowiska .venv.
exit /b 1

:blad_pip
echo Nie udalo sie zainstalowac bibliotek - sprawdz polaczenie z internetem.
exit /b 1
