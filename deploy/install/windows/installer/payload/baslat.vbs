' Kelepir Radar: starts the local app without a console window (Setup.exe install).
' Shortcuts and the "Windows acilinca baslat" entry run:  wscript.exe baslat.vbs [--no-browser]
' All logic lives in baslat.ps1 next to this file; arguments are passed on.
Option Explicit
Dim shell, fso, dir, args, i
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
args = ""
For i = 0 To WScript.Arguments.Count - 1
  args = args & " " & WScript.Arguments(i)
Next
shell.CurrentDirectory = dir
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\baslat.ps1""" & args, 0, False
