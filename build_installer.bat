@echo off
setlocal
rem Genera el INSTALADOR de Windows:  installer\Output\PantallaPaciente-Setup-X.Y.Z.exe
rem Se ejecuta UNA vez, en una PC con Windows, por quien prepara el programa. Quien lo instala no necesita nada de esto.
rem Requisitos en esa PC: Python 3.11 o superior (python.org, marca Add to PATH) e Inno Setup 6 (jrsoftware.org, gratis).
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
echo == Empaquetando con PyInstaller ==
pyinstaller --noconfirm --clean --onedir --windowed --name PantallaPaciente --icon assets\icon.ico ^
  --add-data "server\static;server\static" ^
  --collect-submodules uvicorn --collect-submodules anyio --collect-submodules websockets ^
  desktop.py || goto :error

set "ISCC="
for %%P in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe") do if exist %%P set "ISCC=%%~P"
if not defined ISCC (
  echo Falta Inno Setup 6. Instalalo desde jrsoftware.org y vuelve a ejecutar.
  goto :error
)

echo.
echo == Creando el instalador ==
"%ISCC%" /DAppVersion=%VERSION% installer\UnityScreenShare.iss || goto :error

echo.
echo Listo: installer\Output\PantallaPaciente-Setup-%VERSION%.exe
if not defined CI pause
goto :eof

:error
echo.
echo Fallo la construccion. Revisa el mensaje de arriba.
if not defined CI pause
exit /b 1
