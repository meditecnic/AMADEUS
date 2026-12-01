; Tauri v2 NSIS installer hooks entry point.
; Includes the UTF-8 implementation with explicit /CHARSET=UTF8 so Simplified Chinese
; UI copy compiles identically regardless of the build host's ANSI code page.
!include /CHARSET=UTF8 "${__FILEDIR__}\data-location.nsh"
!include /CHARSET=UTF8 "${__FILEDIR__}\stale-cleanup.nsh"

; Data-location checks may abort, so they run before the old program files are moved aside.
!macro NSIS_HOOK_PREINSTALL
  !insertmacro AMADEUS_DATA_LOCATION_PREINSTALL
  !insertmacro AMADEUS_MOVE_OLD_RESOURCES_ASIDE
!macroend

; Every new file is in place here. The old files are deleted before the data-location step,
; which may abort: from this point a failed install must keep the new files, not roll back.
!macro NSIS_HOOK_POSTINSTALL
  !insertmacro AMADEUS_REMOVE_OLD_RESOURCES
  !insertmacro AMADEUS_DATA_LOCATION_POSTINSTALL
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro AMADEUS_REMOVE_INSTALLED_RESOURCES
!macroend
