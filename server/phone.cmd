@echo off
rem Project RETR0 - run:  phone.cmd list | status | setup | undo | save-backup | save-import -From <path|emulator>  [-Serial <adb serial>]
rem Runs phone.ps1 for this one command only (does not change the PC's PowerShell policy).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0phone.ps1" %*
if "%~1"=="" pause
