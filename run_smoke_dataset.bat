@echo off
setlocal

cd /D "%~dp0"
C:\isaacsim\python.bat scripts\build_dataset_usd.py --config configs\dataset_smoke.yaml
if ERRORLEVEL 1 exit /B %ERRORLEVEL%
C:\isaacsim\python.bat scripts\capture_dataset.py --config configs\dataset_smoke.yaml --max-frames 20 %*
exit /B %ERRORLEVEL%
