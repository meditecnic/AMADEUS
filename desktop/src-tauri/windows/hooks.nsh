; Tauri v2 NSIS installer hooks entry point.
; Includes UTF-8 modules with explicit /CHARSET=UTF8 so Simplified Chinese
; UI copy compiles identically regardless of the build host's ANSI code page.
; With tauri.conf.json nsis.compression = "none", NSIS keeps its default non-solid
; zlib compressor (no /SOLID stream seeking); SetCompress auto compresses regular
; files and stores pre-compressed .amz model chunks raw without double compression.
!ifndef AMADEUS_SKIP_COMPRESSOR_OVERRIDE
  SetCompress auto
!endif
!include /CHARSET=UTF8 "${__FILEDIR__}\model-unpack.nsh"
!include /CHARSET=UTF8 "${__FILEDIR__}\data-location.nsh"
