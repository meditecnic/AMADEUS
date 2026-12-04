; Tauri v2 NSIS installer hooks entry point.
; Includes the UTF-8 implementation with explicit /CHARSET=UTF8 so Simplified Chinese
; UI copy compiles identically regardless of the build host's ANSI code page.
!include /CHARSET=UTF8 "${__FILEDIR__}\data-location.nsh"
!include /CHARSET=UTF8 "${__FILEDIR__}\stale-cleanup.nsh"

; Last step of the install: every new file is in place and the data-location step is done. An
; install that fails, is cancelled or stops before here leaves old files as Tauri alone would.
!macro NSIS_HOOK_POSTINSTALL
  !insertmacro AMADEUS_DATA_LOCATION_POSTINSTALL
  !insertmacro AMADEUS_STALE_FILES
!macroend

; Tauri has deleted its own files and tried to remove its directories by now.
!macro NSIS_HOOK_POSTUNINSTALL
  !insertmacro AMADEUS_STALE_FILES
  RMDir "$INSTDIR"
!macroend
