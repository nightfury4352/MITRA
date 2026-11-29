@echo off
title MITRA - ngrok (careers site, WhatsApp, Power Automate)
rem MITRA's fixed public address for the careers website, the vendor site, WhatsApp and every Power Automate flow.
rem Keep this window open while MITRA runs. Closing it stops emails, Teams invites, WhatsApp replies and the careers site.
rem The address is your ngrok static domain, kept in ngrok-url.local.txt next to this file (one line, e.g. https://name.ngrok-free.dev).
set NG=%LOCALAPPDATA%\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe
if not exist "%NG%" (echo ngrok not found at %NG% & pause & exit /b 1)
if not exist "%~dp0ngrok-url.local.txt" (echo Put your ngrok address in %~dp0ngrok-url.local.txt & pause & exit /b 1)
set /p NGURL=<"%~dp0ngrok-url.local.txt"
"%NG%" http --url=%NGURL% 8001
pause
