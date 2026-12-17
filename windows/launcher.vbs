' Starts the MailStream helper for a mailstream: link, with no console window.
' Anything but a well-formed link is refused before PowerShell is started.
Option Explicit
Dim shell, link, script, re
If WScript.Arguments.Count < 1 Then WScript.Quit 1
link = WScript.Arguments(0)
Set re = New RegExp
re.Pattern = "^mailstream:(//)?open/?\?[A-Za-z0-9%._~+=&:/-]+$"
If Not re.Test(link) Then WScript.Quit 1
Set shell = CreateObject("WScript.Shell")
script = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\MailStream\open-in-outlook.ps1"
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & script & """ """ & link & """", 0, False
