; Unpack the chunked shuffle4+zstd embedding weights after NSIS extracts backend files,
; driving the live NSIS progress bar and status label without stalling, and clean up the
; unpacked model file on uninstall.

!ifndef AMADEUS_NSIS_MODEL_UNPACK_INCLUDED
!define AMADEUS_NSIS_MODEL_UNPACK_INCLUDED

; Reserve instruction weight inside Section Install so file extraction fills ~0%..58%
; and the streaming model unpack drives ~58%..100% smoothly without jumping backward.
!macro AMADEUS_NOP_16
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
  Nop
!macroend

!macro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
  !insertmacro AMADEUS_NOP_16
!macroend

!macro AMADEUS_RESERVE_UNPACK_PROGRESS
  Goto amadeus_unpack_progress_pad_end
  !insertmacro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_256
  !insertmacro AMADEUS_NOP_256
  amadeus_unpack_progress_pad_end:
!macroend

Function AmadeusUnpackEmbeddedModel
  System::Store "S"

  ${IfNot} ${FileExists} "$INSTDIR\backend\amadeus-backend.exe"
    Abort "安装文件不完整：缺少 backend\amadeus-backend.exe，可能被安全软件隔离。请恢复或放行后重新安装。"
  ${EndIf}

  ; Locate InstFiles child dialog (#32770), progress bar (1004) and status text (1006).
  StrCpy $R1 0
  StrCpy $R2 0
  StrCpy $R3 0
  IfSilent amadeus_unpack_run
  FindWindow $R0 "#32770" "" $HWNDPARENT
  ${If} $R0 <> 0
    GetDlgItem $R1 $R0 1004
    GetDlgItem $R2 $R0 1006
    ${If} $R1 <> 0
      SendMessage $R1 0x0408 0 0 $R3 ; PBM_GETPOS
    ${EndIf}
  ${EndIf}

  amadeus_unpack_run:
  DetailPrint "正在安装本地记忆模型…"
  nsExec::Exec '"$INSTDIR\backend\amadeus-backend.exe" --unpack-model --progress-hwnd $R1 --status-hwnd $R2 --progress-start $R3 --progress-end 29900'
  Pop $0
  ${If} $0 != "0"
    Abort "本地记忆模型安装校验失败（退出码 $0），请确认磁盘空间充足、安装文件没有被安全软件隔离，然后重新安装。"
  ${EndIf}

  DetailPrint "本地记忆模型安装完成。"
  System::Store "L"
FunctionEnd

Function AmadeusFinishUnpackProgress
  IfSilent amadeus_finish_bar_done
  System::Store "S"
  FindWindow $R0 "#32770" "" $HWNDPARENT
  ${If} $R0 <> 0
    GetDlgItem $R1 $R0 1004
    ${If} $R1 <> 0
      SendMessage $R1 0x0402 30000 0 ; PBM_SETPOS -> 100%
    ${EndIf}
  ${EndIf}
  System::Store "L"
  amadeus_finish_bar_done:
FunctionEnd

!macro AMADEUS_RUN_POSTINSTALL_MODEL_UNPACK
  Call AmadeusUnpackEmbeddedModel
  !ifdef UNINSTKEY
    ; Add the ~552 MiB unpacked weight expansion over the packed .amz payload without
    ; re-walking the entire install tree on disk.
    ReadRegDWORD $1 SHCTX "${UNINSTKEY}" "EstimatedSize"
    ${IfNot} ${Errors}
      IntOp $1 $1 + 551000
      WriteRegDWORD SHCTX "${UNINSTKEY}" "EstimatedSize" "$1"
    ${EndIf}
  !endif
!macroend

!macro AMADEUS_CLEANUP_UNPACKED_MODEL_UNINSTALL
  System::Store "S"
  StrCpy $R0 "$INSTDIR\backend\_internal\hf_cache"
  IfFileExists "$R0\*.*" 0 un_amadeus_cleanup_done

  FindFirst $R1 $R2 "$R0\models--*"
  ${DoWhile} $R2 != ""
    StrCpy $R3 "$R0\$R2\snapshots"
    IfFileExists "$R3\*.*" 0 un_amadeus_next_model
    FindFirst $R4 $R5 "$R3\*"
    ${DoWhile} $R5 != ""
      ${If} $R5 != "."
      ${AndIf} $R5 != ".."
        StrCpy $R6 "$R3\$R5\onnx"
        Delete "$R6\model.onnx_data"
        Delete "$R6\model.onnx_data.amadeus-tmp"
        Delete "$R6\model.amz.*"
        RMDir "$R6"
        RMDir "$R3\$R5"
      ${EndIf}
      FindNext $R4 $R5
    ${Loop}
    FindClose $R4
    RMDir "$R3"
    RMDir "$R0\$R2"
    un_amadeus_next_model:
    FindNext $R1 $R2
  ${Loop}
  FindClose $R1

  RMDir "$R0"
  RMDir "$INSTDIR\backend\_internal"
  RMDir "$INSTDIR\backend"
  RMDir "$INSTDIR"

  un_amadeus_cleanup_done:
  System::Store "L"
!macroend

!endif ; AMADEUS_NSIS_MODEL_UNPACK_INCLUDED
