@echo off
setlocal
"%~dp0.venv\Scripts\python.exe" -B "%~dp0tools\starstudio.py" %*
exit /b %errorlevel%
