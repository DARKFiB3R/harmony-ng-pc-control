@echo off
rem Opens 950 PC Control. Add --sim to try it without the remote.
cd /d "%~dp0"
py -3.13 pc_control.py %*
if errorlevel 1 pause
