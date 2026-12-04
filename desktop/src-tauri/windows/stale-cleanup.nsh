; Deletes files an earlier Amadeus release installed that this version no longer installs (old
; Python DLLs, extensions, licences). Tauri's installer only copies the new file list and its
; uninstaller only deletes that list, so they would otherwise stay through every upgrade and
; uninstall.
;
; packaging/windows/stale_files.py writes the list while makensis compiles Tauri's installer.nsi:
; every path in packaging/windows/installed-files/*.txt (one list per published release) that
; this installer.nsi does not install. Each listed file is deleted by its relative path; nothing
; else is touched. No directory is walked or removed recursively: directories are tried
; deepest first with RMDir, which only removes an empty one.

!ifndef AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
!define AMADEUS_NSIS_STALE_CLEANUP_INCLUDED

; A file that cannot be deleted is only reported. Deleting by list is idempotent, so the next
; install or uninstall deletes it.
!macro AMADEUS_DELETE_STALE_FILE path
  ClearErrors
  Delete "$INSTDIR\${path}"
  ${If} ${Errors}
    DetailPrint "暂时无法删除旧版文件 $INSTDIR\${path}，下次安装或卸载时会再删除。"
  ${EndIf}
!macroend

; makensis runs in the directory of the installer.nsi it compiles. Defines AMADEUS_STALE_FILES.
!tempfile AMADEUS_STALE_FILES_NSH
!system 'python -I "${__FILEDIR__}\..\..\..\packaging\windows\stale_files.py" installer.nsi "${AMADEUS_STALE_FILES_NSH}"' = 0
!include /CHARSET=UTF8 "${AMADEUS_STALE_FILES_NSH}"
!delfile "${AMADEUS_STALE_FILES_NSH}"
!undef AMADEUS_STALE_FILES_NSH

!endif ; AMADEUS_NSIS_STALE_CLEANUP_INCLUDED
