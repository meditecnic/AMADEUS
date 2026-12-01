; Removes program files an earlier Amadeus left in $INSTDIR\backend and $INSTDIR\licenses.
; Tauri's Section Install only copies the new resource list and its uninstaller only deletes
; that list, so files dropped between versions (old Python DLLs, extensions, licences) would
; otherwise stay through every upgrade and uninstall. Only these two directories (and the
; backend.old / licenses.old this file creates) are touched; the data directory never lies
; inside $INSTDIR (data-location.nsh rejects any overlap).
;
; Upgrade: before Tauri copies anything, the old backend and licenses are moved aside to
; backend.old and licenses.old. Windows refuses the move while a file inside is open, so it
; either takes a whole directory or changes nothing. Tauri then copies the new files, and only
; after all of them are in place are the .old directories deleted. If the install fails or is
; cancelled before that, .onInstFailed moves the old directories back. A .old directory that
; cannot be deleted stays where the app never reads it; the next install removes it before
; changing anything else (or stops), and the uninstaller removes it (or stops).
;
; Deletion never enters a junction or symbolic link at any depth; it removes the link itself.
; NSIS 3.13's RMDir /r would follow it and delete the target's files.

!ifndef AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
!define AMADEUS_NSIS_STALE_CLEANUP_INCLUDED

Var AmadeusMovedAside ; "1" from the move aside until the new files are all in place

; $0 = "1" when $INSTDIR is a real "X:\..." directory below the drive root that is not a
; link and not a well-known shell folder, else "0". Clobbers $1-$3.
!macro AMADEUS_INSTDIR_IS_PLAIN
  StrCpy $0 "0"
  StrLen $1 "$INSTDIR"
  StrCpy $2 "$INSTDIR" 2 1
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR") i .r3'
  IntOp $3 $3 & 0x0410 ; FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY; -1 keeps both
  ${If} $1 > 3
  ${AndIf} $2 == ":\"
  ${AndIf} $3 = 16
  ${AndIf} "$INSTDIR" != "$WINDIR"
  ${AndIf} "$INSTDIR" != "$PROGRAMFILES"
  ${AndIf} "$INSTDIR" != "$PROGRAMFILES64"
  ${AndIf} "$INSTDIR" != "$PROFILE"
  ${AndIf} "$INSTDIR" != "$DESKTOP"
  ${AndIf} "$INSTDIR" != "$DOCUMENTS"
  ${AndIf} "$INSTDIR" != "$APPDATA"
  ${AndIf} "$INSTDIR" != "$LOCALAPPDATA"
    StrCpy $0 "1"
  ${EndIf}
!macroend

; Deletes the file, link or directory tree at the path on the stack. A junction or symbolic
; link is removed as a link and its target is never entered. Callers detect failure by
; checking whether the path still exists.
!macro AMADEUS_DELETE_TREE_FUNCTION prefix
  Function ${prefix}AmadeusDeleteTree
    Exch $R0
    Push $R1
    Push $R2
    System::Call 'kernel32::GetFileAttributesW(w R0) i .R1'
    ${If} $R1 <> -1
      IntOp $R2 $R1 & 0x400 ; FILE_ATTRIBUTE_REPARSE_POINT
      IntOp $R1 $R1 & 0x10  ; FILE_ATTRIBUTE_DIRECTORY
      ${If} $R2 <> 0
      ${AndIf} $R1 <> 0
        System::Call 'kernel32::RemoveDirectoryW(w R0)'
      ${ElseIf} $R2 <> 0
        System::Call 'kernel32::DeleteFileW(w R0)'
      ${ElseIf} $R1 <> 0
        FindFirst $R1 $R2 "$R0\*.*"
        ${DoWhile} $R2 != ""
          ${If} $R2 != "."
          ${AndIf} $R2 != ".."
            Push "$R0\$R2"
            Call ${prefix}AmadeusDeleteTree
          ${EndIf}
          FindNext $R1 $R2
        ${Loop}
        FindClose $R1
        RMDir "$R0"
      ${Else}
        Delete "$R0"
      ${EndIf}
    ${EndIf}
    Pop $R2
    Pop $R1
    Pop $R0
  FunctionEnd
!macroend
!insertmacro AMADEUS_DELETE_TREE_FUNCTION ""
!insertmacro AMADEUS_DELETE_TREE_FUNCTION "un."

; $0 = "1" when backend.old and licenses.old are gone after a delete attempt.
!macro AMADEUS_DELETE_OLD prefix
  Push "$INSTDIR\backend.old"
  Call ${prefix}AmadeusDeleteTree
  Push "$INSTDIR\licenses.old"
  Call ${prefix}AmadeusDeleteTree
  StrCpy $0 "1"
  ${If} ${FileExists} "$INSTDIR\backend.old"
  ${OrIf} ${FileExists} "$INSTDIR\licenses.old"
    StrCpy $0 "0"
  ${EndIf}
!macroend

; Install: NSIS_HOOK_PREINSTALL, after the data-location checks and before Tauri copies the
; new files. Only for the directory Amadeus recorded as its install location, and only while
; it still holds Amadeus's own program files.
!macro AMADEUS_MOVE_OLD_RESOURCES_ASIDE
  StrCpy $AmadeusMovedAside "0"
  !insertmacro AMADEUS_INSTDIR_IS_PLAIN
  ReadRegStr $1 SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $0 == "1"
  ${AndIf} $1 == "$INSTDIR"
  ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
  ${AndIf} ${FileExists} "$INSTDIR\uninstall.exe"
  ${AndIf} ${FileExists} "$INSTDIR\backend\amadeus-backend.exe"
    ; Tauri only runs this check after the hook. Run the same close-or-cancel step first so
    ; nothing is moved while the app or its backend runs; cancelling aborts with both intact.
    !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
    !insertmacro CheckIfAppIsRunning "$INSTDIR\backend\amadeus-backend.exe" "${PRODUCTNAME}"
    !insertmacro AMADEUS_DELETE_OLD ""
    ${If} $0 != "1"
      Abort "上次升级留下的 backend.old 或 licenses.old 无法删除，未作任何更改。请关闭占用这些文件的程序后重新运行安装程序。"
    ${EndIf}
    ClearErrors
    Rename "$INSTDIR\backend" "$INSTDIR\backend.old"
    ${If} ${Errors}
      Abort "旧版 ${PRODUCTNAME} 的后端文件仍被占用，未作任何更改。请关闭 ${PRODUCTNAME} 后重新运行安装程序。"
    ${EndIf}
    StrCpy $AmadeusMovedAside "1"
    ${If} ${FileExists} "$INSTDIR\licenses"
      ClearErrors
      Rename "$INSTDIR\licenses" "$INSTDIR\licenses.old"
      ${If} ${Errors}
        Abort "旧版 ${PRODUCTNAME} 的许可文件仍被占用，已恢复原状。请关闭占用这些文件的程序后重新运行安装程序。"
      ${EndIf}
    ${EndIf}
  ${EndIf}
!macroend

; Install: NSIS_HOOK_POSTINSTALL, after Tauri has copied every new file.
!macro AMADEUS_REMOVE_OLD_RESOURCES
  ${If} $AmadeusMovedAside == "1"
    StrCpy $AmadeusMovedAside "0"
    !insertmacro AMADEUS_DELETE_OLD ""
    ${If} $0 != "1"
      DetailPrint "部分旧版文件暂时无法删除，留在 backend.old 或 licenses.old 中；下次安装或卸载时会再删除。"
    ${EndIf}
  ${EndIf}
!macroend

; Tauri's template defines no .onInstFailed. NSIS calls it whenever the install aborts: an
; Abort in a section (silent too), or Abort on a file that cannot be written (GUI and the
; updater's passive mode; silent mode skips such a file and carries on, as without this hook).
!macro AMADEUS_MOVE_BACK name
  ${If} ${FileExists} "$INSTDIR\${name}.old"
    Push "$INSTDIR\${name}" ; New files copied so far.
    Call AmadeusDeleteTree
    Rename "$INSTDIR\${name}.old" "$INSTDIR\${name}"
  ${EndIf}
!macroend

Function .onInstFailed
  ${If} $AmadeusMovedAside == "1"
    !insertmacro AMADEUS_MOVE_BACK "backend"
    !insertmacro AMADEUS_MOVE_BACK "licenses"
  ${EndIf}
FunctionEnd

; Uninstall: NSIS_HOOK_PREUNINSTALL, before Tauri deletes anything or unregisters the app, so
; a failure leaves the uninstaller and registration in place for another attempt.
!macro AMADEUS_REMOVE_INSTALLED_RESOURCES
  !insertmacro AMADEUS_INSTDIR_IS_PLAIN
  ${If} $0 == "1"
  ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
  ${AndIf} ${FileExists} "$INSTDIR\uninstall.exe"
    !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
    !insertmacro CheckIfAppIsRunning "$INSTDIR\backend\amadeus-backend.exe" "${PRODUCTNAME}"
    Push "$INSTDIR\backend"
    Call un.AmadeusDeleteTree
    Push "$INSTDIR\licenses"
    Call un.AmadeusDeleteTree
    !insertmacro AMADEUS_DELETE_OLD "un."
    ${If} $0 != "1"
    ${OrIf} ${FileExists} "$INSTDIR\backend"
    ${OrIf} ${FileExists} "$INSTDIR\licenses"
      Abort "部分 ${PRODUCTNAME} 程序文件无法删除，卸载未完成。请关闭占用这些文件的程序后重新运行卸载程序。"
    ${EndIf}
  ${EndIf}
!macroend

!endif ; AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
