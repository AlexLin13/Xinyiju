@echo off
setlocal DisableDelayedExpansion
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0inner\run.ps1" quit %*
set CODE=%errorlevel%
if not defined BONFIRE_NOPAUSE pause
exit /b %CODE%
