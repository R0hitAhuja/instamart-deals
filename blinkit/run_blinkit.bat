@echo off
cd /d "%~dp0\.."
python -u blinkit/blinkit_scan.py %*
pause
