' Detached dashboard launcher for `pmq dashboard`.
' Path-independent: derives project root from this script's location.

Set objFSO = CreateObject("Scripting.FileSystemObject")
Set objShell = CreateObject("WScript.Shell")

scriptDir  = objFSO.GetParentFolderName(WScript.ScriptFullName)
projectRoot = objFSO.GetParentFolderName(scriptDir)
pythonExe  = objFSO.BuildPath(projectRoot, "venv\Scripts\python.exe")

objShell.CurrentDirectory = projectRoot
objShell.Run """" & pythonExe & """ -m src.live.project_dashboard", 0, False
