# Puts a "Start MITRA tunnel" shortcut on the Desktop (owner, 29 Nov 2026).
$target = Join-Path (Split-Path $PSScriptRoot -Parent) "Start MITRA tunnel.bat"
$desktop = [Environment]::GetFolderPath("Desktop")
$link = Join-Path $desktop "Start MITRA tunnel.lnk"
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($link)
$s.TargetPath = $target
$s.WorkingDirectory = Split-Path $target -Parent
$s.Description = "Open the Cloudflare tunnel to MITRA (keep the window open)"
$s.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
$s.Save()
Write-Host "Shortcut created: $link"
