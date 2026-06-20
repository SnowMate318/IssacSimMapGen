@echo off
setlocal

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\trigger_live_sdg.ps1" %*
exit /B %ERRORLEVEL%
