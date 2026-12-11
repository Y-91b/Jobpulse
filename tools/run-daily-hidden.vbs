' Launch run-daily.bat fully hidden (no console window popping up at 8am).
' Used as the action of the Windows Task Scheduler task.
Dim fso, shell, scriptDir, batPath
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
scriptDir = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
batPath = scriptDir & "\run-daily.bat"
shell.Run """" & batPath & """", 0, False
