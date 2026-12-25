@echo off
rem Opens ng-pc. Add --sim to try it without the remote.
cd /d "%~dp0"
py -3.13 pc_control.py %*
if errorlevel 1 pause
