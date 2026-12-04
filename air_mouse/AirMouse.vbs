' AirMouse No-Console Background Launcher
Option Explicit

Dim fso, shell, baseDir, serverPath, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
serverPath = fso.BuildPath(baseDir, "server\air_mouse_server.py")

If Not fso.FileExists(serverPath) Then
    MsgBox "Cannot find AirMouse server script:" & vbCrLf & serverPath, vbCritical, "AirMouse"
    WScript.Quit 1
End If

On Error Resume Next
shell.CurrentDirectory = baseDir
cmd = "pythonw.exe """ & serverPath & """ --watch"
shell.Run cmd, 0, False
If Err.Number <> 0 Then
    Err.Clear
    cmd = "python.exe """ & serverPath & """ --watch"
    shell.Run cmd, 0, False
    If Err.Number <> 0 Then
        MsgBox "Failed to launch AirMouse. Please verify Python 3 is installed." & vbCrLf & Err.Description, vbCritical, "AirMouse"
    End If
End If
On Error GoTo 0
