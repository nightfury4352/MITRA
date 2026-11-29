@echo off
title MITRA - Cloudflare tunnel
rem Opens a Cloudflare quick tunnel to MITRA (http://localhost:8001) so other people can sign in from their own computer.
rem 1. Start MITRA first (Start MITRA.bat).  2. Settings > Users ^& roles > Remote access = ON.
rem 3. Give each person a real password (not their user name) - demo passwords are refused from outside.
rem The address (https://....trycloudflare.com) is printed below and CHANGES every time this window is restarted.
rem Keep this window open; closing it closes the tunnel.
set CF=%LOCALAPPDATA%\MITRA\cloudflared\cloudflared.exe
if not exist "%CF%" (
  echo cloudflared is missing. Download it from https://github.com/cloudflare/cloudflared/releases to "%CF%"
  pause
  exit /b 1
)
echo.
echo  Starting the tunnel to http://localhost:8001 ...
echo  Look for the line with  https://....trycloudflare.com  - that is the address to share.
echo.
"%CF%" tunnel --no-autoupdate --url http://localhost:8001
pause
