Option Explicit
Dim shell, fso, folder, launcher, result, quote
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
launcher = fso.BuildPath(folder, "Start-WeChatStudyManager-GUI.cmd")
quote = Chr(34)
shell.Environment("Process")("WSM_SILENT_LAUNCH") = "1"
result = shell.Run(quote & shell.ExpandEnvironmentStrings("%ComSpec%") & quote & _
    " /d /c " & quote & quote & launcher & quote & quote, 0, True)
If result <> 0 Then
    MsgBox "The application could not start. Open Start-WeChatStudyManager-GUI.cmd to view details.", _
        vbExclamation, "WeChat Study Manager"
End If
WScript.Quit result
