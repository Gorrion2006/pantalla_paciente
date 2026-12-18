@echo off
rem Abre Pantalla del paciente (doble clic). Necesita Python instalado.
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 launcher.pyw & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw launcher.pyw & exit /b 0)
echo No se encontro Python. Instalalo desde python.org (marca "Add python.exe to PATH")
echo y vuelve a abrir este archivo. Despues ejecuta una vez:  pip install -r requirements.txt
pause
