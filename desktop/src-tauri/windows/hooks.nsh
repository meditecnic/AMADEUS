; Tauri v2 NSIS installer hooks entry point.
; Includes the UTF-8 implementation with explicit /CHARSET=UTF8 so Simplified Chinese
; UI copy compiles identically regardless of the build host's ANSI code page.
!include /CHARSET=UTF8 "${__FILEDIR__}\data-location.nsh"
!include /CHARSET=UTF8 "${__FILEDIR__}\stale-cleanup.nsh"

; Data-location checks may abort, so they run before any old file is removed.
!macro NSIS_HOOK_PREINSTALL
  !insertmacro AMADEUS_DATA_LOCATION_PREINSTALL
  !insertmacro AMADEUS_REMOVE_STALE_RESOURCES
!macroend

!macro NSIS_HOOK_POSTINSTALL
  !insertmacro AMADEUS_DATA_LOCATION_POSTINSTALL
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  !insertmacro AMADEUS_REMOVE_INSTALLED_RESOURCES
!macroend
