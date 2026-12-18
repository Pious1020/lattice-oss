@echo off
setlocal
cd /d "%~dp0"
"%~dp0lattice-windows.exe" %*
exit /b %ERRORLEVEL%
