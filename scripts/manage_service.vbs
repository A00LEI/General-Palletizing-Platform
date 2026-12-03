Option Explicit
Dim fso, shell, root, python, command
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
python = fso.BuildPath(root, ".venv\Scripts\pythonw.exe")
If Not fso.FileExists(python) Then
  MsgBox "Python environment missing. See README.md.", 16, "Palletizing Platform"
  WScript.Quit 1
End If
shell.CurrentDirectory = root
shell.Environment("PROCESS")("PYTHONDONTWRITEBYTECODE") = "1"
command = Chr(34) & python & Chr(34) & " -B -m palletizing_viewer.service_manager --data-dir " & Chr(34) & root & Chr(34)
shell.Run command, 0, False
