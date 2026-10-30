@echo off
setlocal
rem Execution policy override applies only to this installer process.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar-brasa.ps1"
set "brasa_exit=%errorlevel%"
if not "%brasa_exit%"=="0" echo Confira a orientacao acima. A instalacao pode ser retomada executando este arquivo novamente.
pause
exit /b %brasa_exit%
