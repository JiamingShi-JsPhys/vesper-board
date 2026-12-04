; NSIS 安装脚本：dist\VesperBoard -> VesperBoard-1.1.0-beta.7-setup.exe
; 用免安装的 NSIS 编译：
;   & "$env:TEMP\nsis\nsis-3.11\makensis.exe" packaging\windows_installer.nsi
;
; 行为：
;   * 先读 HKCU 卸载项里的 DisplayVersion / InstallLocation（也认 Inno Setup 的
;     _is1 项），装过就默认沿用原目录、覆盖升级，不需要先手动卸载；
;   * 安装位置在向导里可以自由改到其它磁盘，`/D=` 对静默安装同样生效；
;   * 覆盖前结束常驻实例；用户数据在 %LOCALAPPDATA%\VesperBoard，不在安装目录里，
;     所以升级不会碰登录状态、设置和转换历史；
;   * 静默：`/S` 跳过所有提问；`/S /D=D:\Apps\VesperBoard` 指定目录（/D 必须最后）。

Unicode True
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!define APP_NAME "晚星看板"
!define APP_EXE "VesperBoard.exe"
!define APP_VER "1.1.0-beta.7"
!define APP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\VesperBoard"
!define INNO_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\{7E2C4A61-3B7F-4C55-9A1E-5D0F2B8C7A31}_is1"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"

; 当前数据目录与改名前的旧目录，卸载时要一起处理。
!define DATA_DIR "$LOCALAPPDATA\VesperBoard"
!define LEGACY_DATA_DIR "$LOCALAPPDATA\WestlakeDock"

Name "${APP_NAME}"
OutFile "..\dist\installer\VesperBoard-${APP_VER}-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\VesperBoard"
InstallDirRegKey HKCU "${APP_KEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!define MUI_ICON "..\build\icon.ico"
!define MUI_UNICON "..\build\icon.ico"
!define MUI_ABORTWARNING
!define MUI_DIRECTORYPAGE_TEXT_TOP "安装位置可以自由选择，包括其它磁盘。$\r$\n升级时会默认沿用上次的目录；登录状态、设置与转换历史始终保存在 %LOCALAPPDATA%\VesperBoard，不会随安装位置变化。"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Var PrevVer
Var PrevDir
Var CmdDir

Function .onInit
  ; 装到当前用户下（HKCU + %LOCALAPPDATA%），不需要管理员；这条也决定了
  ; $SMPROGRAMS / $DESKTOP 指向当前用户的目录，必须在写任何快捷方式前设好。
  SetShellVarContext current

  ; 已安装版本：先看自己写的键，再看 Inno Setup 的（beta.2 之前用过 Inno）。
  ReadRegStr $PrevVer HKCU "${APP_KEY}" "DisplayVersion"
  ReadRegStr $PrevDir HKCU "${APP_KEY}" "InstallLocation"
  ${If} $PrevVer == ""
    ReadRegStr $PrevVer HKCU "${INNO_KEY}" "DisplayVersion"
    ReadRegStr $PrevDir HKCU "${INNO_KEY}" "InstallLocation"
  ${EndIf}

  ; /D= 必须优先于「沿用上次目录」：静默部署时用户已经明确指定了位置。
  ${GetOptions} $CMDLINE "/D=" $CmdDir
  ${If} $CmdDir == ""
  ${AndIf} $PrevDir != ""
    StrCpy $INSTDIR $PrevDir
  ${EndIf}

  ; Inno Setup 写进注册表的 InstallLocation 带尾随反斜杠。留着它拼
  ; "$INSTDIR\VesperBoard.exe" 会出双反斜杠，RMDir /r 对尾随反斜杠也不友好，
  ; 所以在这里统一削掉一次。
  StrCpy $0 $INSTDIR "" -1
  ${If} $0 == "\"
    StrCpy $INSTDIR $INSTDIR -1
  ${EndIf}

  IfSilent done
  ${If} $PrevVer != ""
    ${If} $PrevVer == "${APP_VER}"
      MessageBox MB_OKCANCEL|MB_ICONINFORMATION \
        "检测到本机已安装 ${APP_VER}。$\r$\n$\r$\n继续将覆盖安装同一版本（相当于修复），用户数据会保留。" \
        IDOK done
      Abort
    ${Else}
      MessageBox MB_OKCANCEL|MB_ICONINFORMATION \
        "检测到本机已安装 $PrevVer。$\r$\n$\r$\n将升级到 ${APP_VER} 并覆盖安装到：$\r$\n$INSTDIR$\r$\n$\r$\n安装位置可以在下一步更改；登录状态、设置与转换历史会保留。" \
        IDOK done
      Abort
    ${EndIf}
  ${EndIf}
  done:
FunctionEnd

Section "程序文件" SEC_APP
  SectionIn RO
  ; 升级时先结束正在运行的实例：否则文件被占用，新进程也会被单实例锁挡掉，
  ; 用户看到的还是旧界面。
  nsExec::Exec 'taskkill /IM ${APP_EXE} /F'
  Pop $0
  Sleep 600

  ; 只清空「确实是我们自己的」目录：里面得有主程序或卸载器。用户如果把安装
  ; 位置选在了一个已有其它文件的目录，这里不能替他把整个目录删掉。
  ${If} ${FileExists} "$INSTDIR\${APP_EXE}"
  ${OrIf} ${FileExists} "$INSTDIR\uninstall.exe"
    RMDir /r "$INSTDIR"
  ${EndIf}

  SetOutPath "$INSTDIR"
  SetOverwrite on
  File /r "..\dist\VesperBoard\*.*"

  CreateShortcut "$SMPROGRAMS\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  WriteRegStr HKCU "${APP_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${APP_KEY}" "DisplayVersion" "${APP_VER}"
  WriteRegStr HKCU "${APP_KEY}" "Publisher" "Vesper Board"
  WriteRegStr HKCU "${APP_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${APP_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${APP_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${APP_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${APP_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${APP_KEY}" "NoRepair" 1

  ; 从 Inno Setup 时代（beta.2 及更早）升上来的机器：旧卸载器刚被上面的
  ; RMDir 删掉了，还留着的注册表项会变成「应用和功能」里一个指向空目录的
  ; 幽灵条目，这里顺手清掉。
  DeleteRegKey HKCU "${INNO_KEY}"
SectionEnd

Section "开机自动启动" SEC_AUTO
  WriteRegStr HKCU "${RUN_KEY}" "VesperBoard" '"$INSTDIR\${APP_EXE}"'
SectionEnd

; 卸载走的是另一支回调（un.*），上下文要单独设一次，否则删的是「所有用户」
; 的桌面快捷方式而不是当前用户的。
Function un.onInit
  SetShellVarContext current
FunctionEnd

; 卸载时问一句要不要连用户数据一起删。静默卸载默认保留。
; 数据在 %LOCALAPPDATA%\VesperBoard：设置、登录会话、转换历史、日志。
; 从旧版本升级上来的机器上还可能有 %LOCALAPPDATA%\WestlakeDock，一并清掉。
Section "Uninstall"
  ; 卸载前先结束常驻实例：文件被占用会删不干净，而且程序退出时还会把
  ; settings.json 写回数据目录，等于「删除数据」之后又把目录复活。
  nsExec::Exec 'taskkill /IM ${APP_EXE} /F'
  Pop $0
  Sleep 600

  Delete "$SMPROGRAMS\${APP_NAME}.lnk"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  DeleteRegValue HKCU "${RUN_KEY}" "VesperBoard"
  DeleteRegValue HKCU "${RUN_KEY}" "WestlakeDock"
  DeleteRegKey HKCU "${APP_KEY}"
  DeleteRegKey HKCU "${INNO_KEY}"
  RMDir /r "$INSTDIR"

  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "是否同时删除本机数据？$\r$\n$\r$\n包括登录令牌、会话、设置、转换历史和日志（%LOCALAPPDATA%\VesperBoard）。$\r$\n选择「否」会保留，重装后无需重新登录。" IDNO keep_data
  RMDir /r "${DATA_DIR}"
  RMDir /r "${LEGACY_DATA_DIR}"
  keep_data:
SectionEnd

LangString DESC_SEC_APP ${LANG_SIMPCHINESE} "程序本体、图标与快捷方式。"
LangString DESC_SEC_APP ${LANG_ENGLISH} "Application files and shortcuts."
LangString DESC_SEC_AUTO ${LANG_SIMPCHINESE} "登录 Windows 后自动启动悬浮球。"
LangString DESC_SEC_AUTO ${LANG_ENGLISH} "Start the floating ball with Windows."

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_APP} $(DESC_SEC_APP)
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_AUTO} $(DESC_SEC_AUTO)
!insertmacro MUI_FUNCTION_DESCRIPTION_END
