# Installs the MailStream helper for this Windows user - no administrator needed.
#   * %LOCALAPPDATA%\MailStream\open-in-outlook.ps1 and launcher.vbs
#   * the mailstream: link type, for this user only (HKCU\Software\Classes)
# Remove it again: delete that folder and HKCU\Software\Classes\mailstream.
$ErrorActionPreference = 'Stop'
$home_ = Join-Path $env:LOCALAPPDATA 'MailStream'
New-Item -ItemType Directory -Force -Path $home_ | Out-Null
Set-Content -LiteralPath (Join-Path $home_ 'open-in-outlook.ps1') -Encoding UTF8 -Value @'
__HELPER_PS1__
'@
Set-Content -LiteralPath (Join-Path $home_ 'launcher.vbs') -Encoding ASCII -Value @'
__LAUNCHER_VBS__
'@
$root = 'HKCU:\Software\Classes\mailstream'
New-Item -Path $root -Force | Out-Null
Set-ItemProperty -Path $root -Name '(default)' -Value 'URL:MailStream'
Set-ItemProperty -Path $root -Name 'URL Protocol' -Value ''
New-Item -Path "$root\shell\open\command" -Force | Out-Null
$vbs = Join-Path $home_ 'launcher.vbs'
Set-ItemProperty -Path "$root\shell\open\command" -Name '(default)' -Value ('wscript.exe "{0}" "%1"' -f $vbs)
Write-Host ''
Write-Host 'MailStream helper installed.' -ForegroundColor Green
Write-Host 'Back in MailStream, click Open in Outlook. The first time, the browser asks to'
Write-Host 'open MailStream: tick "Always allow" and click Open.'
