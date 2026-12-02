@echo off
cd /d "%~dp0"
python DFPlayerStudio.py %*
if errorlevel 1 pause
