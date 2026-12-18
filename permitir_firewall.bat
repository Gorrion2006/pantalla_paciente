@echo off
setlocal
rem Ejecutar una vez en el PC del laboratorio. Solicita elevacion si hace falta.
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Se necesitan permisos de administrador para crear la regla del Firewall.
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
set "APP=%~dp0PantallaPaciente\PantallaPaciente.exe"
if not exist "%APP%" (
  echo No se encontro: "%APP%"
  echo Ejecuta este archivo desde la carpeta que contiene PantallaPaciente.
  pause
  exit /b 1
)
netsh advfirewall firewall delete rule name="Pantalla del paciente" >nul 2>&1
netsh advfirewall firewall add rule name="Pantalla del paciente" dir=in action=allow program="%APP%" enable=yes profile=private protocol=TCP
if %errorlevel% neq 0 (
  echo No se pudo crear la regla. Comprueba los permisos de administrador.
  pause
  exit /b 1
)
echo Regla TCP creada para redes privadas.
rem WebRTC recibe video en Edge o Chrome mediante UDP. Se agrega la regla si se encuentra el navegador.
set "BROWSER="
for %%E in ("%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" "%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe") do if not defined BROWSER if exist "%%~E" set "BROWSER=%%~E"
if defined BROWSER (
  netsh advfirewall firewall delete rule name="Pantalla del paciente video" >nul 2>&1
  netsh advfirewall firewall add rule name="Pantalla del paciente video" dir=in action=allow program="%BROWSER%" enable=yes profile=private protocol=UDP
  echo Regla UDP creada para el navegador encontrado.
) else (
  echo No se encontro Edge/Chrome para la regla UDP de WebRTC. El modo JPEG sigue usando la regla TCP.
)
pause
