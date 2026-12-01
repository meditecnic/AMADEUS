; Removes program files an earlier Amadeus left in $INSTDIR\backend and $INSTDIR\licenses.
; Tauri's Section Install only copies the new resource list and its uninstaller only deletes
; that list, so files dropped between versions (old Python DLLs, extensions, licences) would
; otherwise stay through every upgrade and uninstall. Only these two directories are touched;
; the data directory never lies inside $INSTDIR (data-location.nsh rejects any overlap).

!ifndef AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
!define AMADEUS_NSIS_STALE_CLEANUP_INCLUDED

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

; $3 = 16 when $INSTDIR\<name> is a real directory (not a link), else another value.
!macro AMADEUS_DIR_ATTRS name
  System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\${name}") i .r3'
  IntOp $3 $3 & 0x0410
!macroend

!macro AMADEUS_REMOVE_DIR name
  !insertmacro AMADEUS_DIR_ATTRS "${name}"
  ${If} $3 = 16
    RMDir /r "$INSTDIR\${name}"
  ${EndIf}
!macroend

; Install: runs inside NSIS_HOOK_PREINSTALL, after the data-location checks and before Tauri
; copies the new files. Only for the directory Amadeus itself recorded as its install location.
!macro AMADEUS_REMOVE_STALE_RESOURCES
  !insertmacro AMADEUS_INSTDIR_IS_PLAIN
  StrCpy $0 "0" ; [432] deliberate break: cleanup disabled, the install smoke probe must fail
  ReadRegStr $1 SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $0 == "1"
  ${AndIf} $1 == "$INSTDIR"
    ; Tauri only runs this check after the hook. Run the same close-or-cancel step first so
    ; nothing is removed while the app or its backend runs; cancelling aborts with both intact.
    !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
    !insertmacro CheckIfAppIsRunning "$INSTDIR\backend\amadeus-backend.exe" "${PRODUCTNAME}"
    !insertmacro AMADEUS_DIR_ATTRS "backend"
    ${If} $3 = 16
      ; Windows refuses to move a directory while any file inside it is open, so the move
      ; either takes the whole old backend aside or changes nothing.
      !insertmacro AMADEUS_REMOVE_DIR "backend.old"
      ClearErrors
      Rename "$INSTDIR\backend" "$INSTDIR\backend.old"
      ${If} ${Errors}
        Abort "旧版 ${PRODUCTNAME} 的后端文件仍被占用，未作任何更改。请关闭 ${PRODUCTNAME} 后重新运行安装程序。"
      ${EndIf}
      RMDir /r "$INSTDIR\backend.old"
    ${EndIf}
    !insertmacro AMADEUS_REMOVE_DIR "licenses"
  ${EndIf}
!macroend

; Uninstall: runs in NSIS_HOOK_POSTUNINSTALL, after Tauri's running-app check and file list.
!macro AMADEUS_REMOVE_INSTALLED_RESOURCES
  !insertmacro AMADEUS_INSTDIR_IS_PLAIN
  StrCpy $0 "0" ; [432] deliberate break: cleanup disabled, the install smoke probe must fail
  ${If} $0 == "1"
    !insertmacro AMADEUS_REMOVE_DIR "backend"
    !insertmacro AMADEUS_REMOVE_DIR "backend.old"
    !insertmacro AMADEUS_REMOVE_DIR "licenses"
    RMDir "$INSTDIR"
  ${EndIf}
!macroend

!endif ; AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
