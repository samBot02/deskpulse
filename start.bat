@echo off
rem Runs DeskPulse from this folder without installing (for development).
cd /d "%~dp0"
start "" pythonw "%~dp0server.py" --open-settings
