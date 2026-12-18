@echo off
setlocal
rem Crea una carpeta portable y un ZIP que no requieren instalación.
rem Requisitos en la PC que construye: Python 3.11+ y PyInstaller (se instala aquí).
cd /d "%~dp0"
set /p VERSION=<VERSION
where py >nul 2>nul || (echo Falta Python 3.11 o superior. Instalalo desde python.org & goto :error)
if not exist .build-venv ( py -3 -m venv .build-venv || goto :error )
call .build-venv\Scripts\activate.bat || goto :error
python -m pip install --upgrade pip || goto :error
python -m pip install -r requirements.txt pyinstaller || goto :error

echo.
echo == Pruebas ==
python -m unittest discover -s tests || goto :error

echo.
echo == Empaquetando version portable ==
pyinstaller --noconfirm --clean --onedir --windowed --name PantallaPaciente --icon assets\icon.ico ^
  --add-data "server\static;server\static" ^
  --collect-submodules uvicorn --collect-submodules anyio --collect-submodules websockets ^
  --distpath portable_build --workpath build\portable desktop.py || goto :error

if exist portable rmdir /s /q portable
mkdir portable || goto :error
xcopy portable_build\PantallaPaciente portable\PantallaPaciente\ /e /i /q || goto :error
copy permitir_firewall.bat portable\permitir_firewall.bat >nul || goto :error
copy LEEME_PORTABLE.txt portable\LEEME.txt >nul || goto :error
if exist "portable\PantallaPaciente-%VERSION%.zip" del "portable\PantallaPaciente-%VERSION%.zip"
powershell -NoProfile -Command "Compress-Archive -Path 'portable\PantallaPaciente','portable\permitir_firewall.bat','portable\LEEME.txt' -DestinationPath 'portable\PantallaPaciente-%VERSION%.zip' -Force" || goto :error

echo.
echo Listo:
echo   portable\PantallaPaciente\PantallaPaciente.exe
echo   portable\PantallaPaciente-%VERSION%.zip
if not defined CI pause
goto :eof

:error
echo.
echo Fallo la construccion. Revisa el mensaje de arriba.
if not defined CI pause
exit /b 1
