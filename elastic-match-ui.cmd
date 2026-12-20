@echo off
cd /d "%~dp0"
python -m elastic_match.ui
if errorlevel 1 pause
