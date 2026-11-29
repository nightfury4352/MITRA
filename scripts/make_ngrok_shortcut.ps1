# Puts a "Start MITRA ngrok" shortcut on the Desktop (owner, 29 Nov 2026).
$target = Join-Path (Split-Path $PSScriptRoot -Parent) "Start MITRA ngrok.bat"
$link = Join-Path ([Environment]::GetFolderPath("Desktop")) "Start MITRA ngrok.lnk"
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = $target
$s.WorkingDirectory = Split-Path $target -Parent
$s.Description = "MITRA's fixed public address (careers site, WhatsApp, Power Automate) - keep the window open"
$s.IconLocation = "$env:SystemRoot\System32\shell32.dll,14"
$s.Save()
Write-Host "Shortcut created: $link"
