@echo off
setlocal

cd /D "%~dp0"
C:\isaacsim\python.bat scripts\build_dataset_usd.py --config configs\dataset_full.yaml %*
exit /B %ERRORLEVEL%
