' Detached supervisor launcher for `pmq start`.
' Matches the kalshi-flb VBS pattern so the python process survives
' the parent PowerShell window being closed.
'
' Path discovery: derives the project root from this script's location
' (scripts/start_supervisor.vbs -> ../) so the file works after the
' project is moved. Previously the path was hardcoded to
' C:\dev\projects\kalshi-quant which broke silently on relocation.

Set objFSO = CreateObject("Scripting.FileSystemObject")
Set objShell = CreateObject("WScript.Shell")

scriptDir  = objFSO.GetParentFolderName(WScript.ScriptFullName)
projectRoot = objFSO.GetParentFolderName(scriptDir)
pythonExe  = objFSO.BuildPath(projectRoot, "venv\Scripts\python.exe")

objShell.CurrentDirectory = projectRoot
objShell.Run """" & pythonExe & """ -m src.live.supervisor", 0, False
