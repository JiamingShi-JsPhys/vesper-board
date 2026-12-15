; NSIS 安装脚本：dist\VesperBoard -> VesperBoard-1.3.13-setup.exe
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
;   * 应用内更新：`/S /NOAUTOSTART=1 /RESTART=1 /APPDIR=<当前目录>`。
;     `$INSTDIR` 随后会被 `RMDir /r` 整棵删掉，所以不论来自 /D=、/APPDIR=
;     还是注册表，都要先过 `ValidateInstDir`。

Unicode True
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!define APP_NAME "晚星看板"
!define APP_EXE "VesperBoard.exe"
!define APP_VER "1.3.13"
; NSIS 的 VIProductVersion 要求四段数字，不能用 APP_VER 直接代替。
!define APP_VER4 "1.3.13.0"
!define APP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\VesperBoard"
!define INNO_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\{7E2C4A61-3B7F-4C55-9A1E-5D0F2B8C7A31}_is1"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"

; 当前数据目录与改名前的旧目录，卸载时要一起处理。
!define DATA_DIR "$LOCALAPPDATA\VesperBoard"
!define LEGACY_DATA_DIR "$LOCALAPPDATA\WestlakeDock"

Name "${APP_NAME}"
OutFile "..\dist\installer\VesperBoard-${APP_VER}-setup.exe"

; 安装包自己的版本信息：用户下载的就是这个文件，属性里一片空白会直接拉低
; SmartScreen / 杀软的信任评分。
VIProductVersion "${APP_VER4}"
VIAddVersionKey /LANG=2052 "ProductName" "晚星看板"
VIAddVersionKey /LANG=2052 "CompanyName" "Vesper Board"
VIAddVersionKey /LANG=2052 "FileDescription" "晚星看板 安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${APP_VER}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${APP_VER}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "Copyright (C) 2026 Vesper Board"
VIAddVersionKey /LANG=2052 "OriginalFilename" "VesperBoard-${APP_VER}-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\VesperBoard"
; 这里**不能**用 InstallDirRegKey：它会在 .onInit 之前就把 $INSTDIR 填成上次
; 的目录，于是「$INSTDIR 还是不是默认值」这个判据失效，/D= 与 /APPDIR= 的
; 优先级也就无从区分。上次的目录改在 .onInit 里显式读、显式赋值。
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
Var SkipAuto
Var RestartApp
Var CmdAppDir

; $INSTDIR 可能来自 /D=、/APPDIR= 或 HKCU 的 InstallLocation，随后会被
; `RMDir /r` 整棵删掉。这里不接受空、UNC、盘根、盘符相对路径、`..` 穿越、
; 尾随点或空格，以及几个「绝对不能删」的目录。
; 结论放 $R0（0 可用 / 1 不合法）。卸载器只能 Call `un.` 开头的函数，所以
; 主体写成宏，两边各插一次，各自决定不合法时怎么办：安装回落到默认位置，
; 卸载直接停下——卸载时猜错就是误删。
!macro CheckInstDirBody
  StrCpy $R0 0
  StrLen $1 $INSTDIR
  ; 首字符是反斜杠的都不属于这里：盘根、UNC 共享、以及 `\\?\C://...` 这种
  ; 扩展前缀（RMDir 会照样解开它）。
  StrCpy $2 $INSTDIR 1
  ${If} $INSTDIR == ""
  ${OrIf} $2 == "\"
  ${OrIf} $1 < 4
    StrCpy $R0 1
    Return
  ${EndIf}
  ; 盘符相对路径：`C:foo` 由系统按「C 盘当前目录」解释，删的不一定是这里。
  StrCpy $2 $INSTDIR 1 1
  ${If} $2 == ":"
    StrCpy $3 $INSTDIR 1 2
    ${If} $3 != "\"
      StrCpy $R0 1
      Return
    ${EndIf}
  ${EndIf}
  ; 尾随的 `.` 和空格会被 Win32 抹掉：`C://Windows.` 就是 `C://Windows`。
  StrCpy $3 $INSTDIR "" -1
  ${If} $3 == "."
  ${OrIf} $3 == " "
    StrCpy $R0 1
    Return
  ${EndIf}
  ; `..` 穿越：RMDir 会先归一化，`Programs\..\..\..\Windows` 就是灾难。
  StrCpy $4 0
  check_inst_dots:
    StrCpy $5 $INSTDIR 2 $4
    StrCmp $5 "" check_inst_dots_done
    ${If} $5 == ".."
      StrCpy $R0 1
      Return
    ${EndIf}
    IntOp $4 $4 + 1
    Goto check_inst_dots
  check_inst_dots_done:
  ${If} $INSTDIR == "$LOCALAPPDATA"
  ${OrIf} $INSTDIR == "$LOCALAPPDATA\Programs"
  ${OrIf} $INSTDIR == "$PROFILE"
  ${OrIf} $INSTDIR == "$DESKTOP"
  ${OrIf} $INSTDIR == "$DOCUMENTS"
  ${OrIf} $INSTDIR == "$WINDIR"
  ${OrIf} $INSTDIR == "$PROGRAMFILES"
  ${OrIf} $INSTDIR == "$PROGRAMFILES64"
    StrCpy $R0 1
  ${EndIf}
!macroend

Function ValidateInstDir
  !insertmacro CheckInstDirBody
  ${If} $R0 == 1
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\VesperBoard"
  ${EndIf}
FunctionEnd

Function un.ValidateInstDir
  !insertmacro CheckInstDirBody
  ${If} $R0 == 1
    ; 卸载时不能猜：认不出来的路径一个字节都不删。
    MessageBox MB_OK|MB_ICONSTOP|MB_SETFOREGROUND \
      "安装目录看起来不正常：$\r$\n$INSTDIR$\r$\n$\r$\n为避免误删，已停止删除程序文件。" \
      /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Function .onInit
  ; 装到当前用户下（HKCU + %LOCALAPPDATA%），不需要管理员；这条也决定了
  ; $SMPROGRAMS / $DESKTOP 指向当前用户的目录，必须在写任何快捷方式前设好。
  SetShellVarContext current

  ; 应用内自动更新会带这两个开关：
  ;   /NOAUTOSTART=1  不要替用户打开「开机自启」（保留他原来的选择）
  ;   /RESTART=1      装完由安装器拉起新版本（此时旧进程已被 taskkill）
  ${GetOptions} $CMDLINE "/NOAUTOSTART=" $SkipAuto
  ${GetOptions} $CMDLINE "/RESTART=" $RestartApp

  ; 应用内自动更新还会把自己的安装目录带过来。
  ${GetOptions} $CMDLINE "/APPDIR=" $CmdAppDir
  ${If} $CmdAppDir != ""
    ; Qt 会给带空格的参数加引号，这里自己摘掉成对的引号。
    StrCpy $0 $CmdAppDir 1
    ${If} $0 == '"'
      StrCpy $CmdAppDir $CmdAppDir "" 1
    ${EndIf}
    StrCpy $0 $CmdAppDir "" -1
    ${If} $0 == '"'
      StrCpy $CmdAppDir $CmdAppDir -1
    ${EndIf}
  ${EndIf}

  ; 已安装版本：先看自己写的键，再看 Inno Setup 的（beta.2 之前用过 Inno）。
  ReadRegStr $PrevVer HKCU "${APP_KEY}" "DisplayVersion"
  ReadRegStr $PrevDir HKCU "${APP_KEY}" "InstallLocation"
  ${If} $PrevVer == ""
    ReadRegStr $PrevVer HKCU "${INNO_KEY}" "DisplayVersion"
    ReadRegStr $PrevDir HKCU "${INNO_KEY}" "InstallLocation"
  ${EndIf}

  ; /D= 由 NSIS 自己解析，不会留在 $CMDLINE 里（GetOptions 取不到），而且在
  ; .onInit 之前就已经写进 $INSTDIR。所以判据是「$INSTDIR 还是不是默认值」：
  ; 不是，说明用户用 /D= 指定了位置，优先级最高，别再覆盖它。
  ; 优先级 /D= > /APPDIR= > 注册表。
  ${If} $INSTDIR != "$LOCALAPPDATA\Programs\VesperBoard"
    Nop
  ${ElseIf} $CmdAppDir != ""
    ; /APPDIR= 比注册表可信：它由正在运行的程序给出，而 HKCU 里的
    ; InstallLocation 同一个用户随时能改。
    StrCpy $INSTDIR $CmdAppDir
  ${ElseIf} $PrevDir != ""
    StrCpy $INSTDIR $PrevDir
  ${EndIf}

  ; 注册表里的 InstallLocation 谁都能写（本仓库的 /D= 测试就曾把它指到
  ; %TEMP%，之后每次静默安装都装进临时目录——真实事故）。沿用它之前
  ; 验一遍：那里得真的装着本应用，且不许落在临时目录里。
  ${If} $INSTDIR != "$LOCALAPPDATA\Programs\VesperBoard"
    ${AndIfNot} ${FileExists} "$INSTDIR\VesperBoard.exe"
      StrCpy $INSTDIR "$LOCALAPPDATA\Programs\VesperBoard"
    ${Else}
      StrLen $0 "$TEMP"
      StrCpy $1 "$INSTDIR" $0
      ${If} $1 == "$TEMP"
        StrCpy $INSTDIR "$LOCALAPPDATA\Programs\VesperBoard"
      ${EndIf}
    ${EndIf}

  ; Inno Setup 写进注册表的 InstallLocation 带尾随反斜杠。留着它拼
  ; "$INSTDIR\VesperBoard.exe" 会出双反斜杠，RMDir /r 对尾随反斜杠也不友好，
  ; 所以在这里统一削掉一次。
  StrCpy $0 $INSTDIR "" -1
  ${If} $0 == "\"
    StrCpy $INSTDIR $INSTDIR -1
  ${EndIf}

  Call ValidateInstDir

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
  Call ValidateInstDir
  ; 先判断「这确实是我们自己的目录」——证据是主程序（含改名前的
  ; WestlakeDock.exe）。必须**在删主程序之前**判断：下面为了确认进程退出会
  ; 把 exe 删掉，删完再判断就永远为假，`RMDir /r` 会被跳过，旧版本留下的
  ; 废弃文件就清不掉了。`uninstall.exe` 这种通用名字不算证据，别人的应用也有。
  StrCpy $3 0
  ${If} ${FileExists} "$INSTDIR\${APP_EXE}"
  ${OrIf} ${FileExists} "$INSTDIR\WestlakeDock.exe"
    StrCpy $3 1
  ${EndIf}

  ; 升级时先结束正在运行的实例，而且是「确认结束了」才算数。
  ; 只 taskkill + 固定 Sleep 不够：进程有时还在收尾，`RMDir /r` 对占用的文件
  ; 是**静默跳过**，`File` 在 /S 模式下同样只跳过不报错——结果就是注册表和
  ; `_internal` 都成了新版本，主程序还是旧 exe，用户看到「已更新」却仍在跑
  ; 旧代码（1.3.11 那次更新就这样翻车过）。
  ; 现在拿「能不能删掉主程序」当判据：删不掉就再 taskkill，最多等 10 秒；
  ; 还不行就明确报错退出，绝不假装装好。
  ${If} ${FileExists} "$INSTDIR\${APP_EXE}"
    StrCpy $2 0
    ${Do}
      Delete "$INSTDIR\${APP_EXE}"
      ${IfNot} ${FileExists} "$INSTDIR\${APP_EXE}"
        ${ExitDo}
      ${EndIf}
      nsExec::Exec 'taskkill /IM ${APP_EXE} /F'
      Pop $0
      Sleep 500
      IntOp $2 $2 + 1
      ${If} $2 >= 20
        SetErrorLevel 2
        MessageBox MB_ICONSTOP|MB_OK "晚星看板还在运行，主程序文件被占用，这次更新没法替换它。$\r$\n$\r$\n请先退出晚星看板（托盘图标右键 → 退出），再重新运行这个安装包。"
        Abort
      ${EndIf}
    ${Loop}
    ; 刚退出的进程还会短暂占着映像，给系统一点时间松开句柄。
    Sleep 300
  ${EndIf}

  ; 清空确认过是我们自己的目录（判据见上）。
  ${If} $3 == 1
    RMDir /r "$INSTDIR"
  ${EndIf}

  SetOutPath "$INSTDIR"
  SetOverwrite on
  File /r "..\dist\VesperBoard\*.*"

  ; 拷完再确认主程序确实落地了：万一别的程序（杀软扫描、资源管理器）又把它
  ; 占住，宁可在这里报错，也不要留下「版本号是新的、跑的是旧的」这种状态。
  ${IfNot} ${FileExists} "$INSTDIR\${APP_EXE}"
    SetErrorLevel 3
    MessageBox MB_ICONSTOP|MB_OK "没能写入主程序文件，更新没有完成。$\r$\n$\r$\n请关闭晚星看板后重新运行这个安装包。"
    Abort
  ${EndIf}

  ; 升上来的机器可能留着旧名字的图标，指向已经被删掉的目录——点它只会
  ; 「没反应」，用户会以为新版坏了。同名图标下面马上会重建，这里只清旧名。
  ; 也清公共桌面：早期版本用管理员装过的话，图标在 $COMMONDSKTOP 里；
  ; 没有写权限时 NSIS 会静默跳过，没有副作用。
  Delete "$DESKTOP\Vesper Board.lnk"
  Delete "$DESKTOP\WestlakeDock.lnk"
  ; 注意是 $COMMONDESKTOP：写成 $COMMONDSKTOP 时 makensis 只给一条
  ; 「unknown variable」警告，命令被当成无效语句丢掉，清理静默失效。
  Delete "$COMMONDESKTOP\Vesper Board.lnk"
  Delete "$COMMONDESKTOP\WestlakeDock.lnk"
  Delete "$SMPROGRAMS\Vesper Board.lnk"
  Delete "$SMPROGRAMS\WestlakeDock.lnk"
  ; 早期安装器把快捷方式放进「晚星看板」子文件夹；升级后那个入口还在，
  ; 开始菜单里就会出现两个同名项，而且可能指向旧目录。
  Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"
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

  ; 应用内更新是静默安装，`.onInstSuccess` 在 /S 下不会跑（1.3.11 的两次自动
  ; 更新实测都没能把程序拉起来）。这里补一次：注册表和快捷方式都写完了，
  ; 拉起新版本是这一步的最后动作。
  IfSilent 0 restart_done
  ${If} $RestartApp == "1"
    ; 用 ExecShell 而不是 Exec：交给系统按「打开程序」的方式拉起，工作目录
    ; 是程序自己的目录，也不会被安装器的进程树/作业对象带走。
    ExecShell "open" "$INSTDIR\${APP_EXE}"
    StrCpy $RestartApp 0        ; .onInstSuccess 若也会跑，别再拉第二个
  ${EndIf}
restart_done:
SectionEnd

Section "开机自动启动" SEC_AUTO
  ; 自动更新时跳过：用户可能在应用里关掉了自启，静默安装不该把它重新打开。
  ; 交互安装（没带 /NOAUTOSTART）仍是默认勾选，行为不变。
  ${If} $SkipAuto != "1"
    WriteRegStr HKCU "${RUN_KEY}" "VesperBoard" '"$INSTDIR\${APP_EXE}"'
  ${EndIf}
SectionEnd

; 静默安装结束后由安装器拉起新版本：应用进程此时已经被 taskkill，
; 不会撞上命名互斥量把「自己启动自己」挡掉。
Function .onInstSuccess
  ${If} $RestartApp == "1"
    ExecShell "open" "$INSTDIR\${APP_EXE}"
  ${EndIf}
FunctionEnd

; 卸载走的是另一支回调（un.*），上下文要单独设一次，否则删的是「所有用户」
; 的桌面快捷方式而不是当前用户的。
Function un.onInit
  SetShellVarContext current
FunctionEnd

; 卸载时问一句要不要连用户数据一起删。静默卸载默认保留。
; 数据在 %LOCALAPPDATA%\VesperBoard：设置、登录会话、转换历史、日志。
; 从旧版本升级上来的机器上还可能有 %LOCALAPPDATA%\WestlakeDock，一并清掉。
Section "Uninstall"
  ; 先验目录再动手：认不出来的路径由 `un.ValidateInstDir` 直接 Abort，
  ; 连注册表都不会碰。
  Call un.ValidateInstDir

  ; 卸载前先结束常驻实例：文件被占用会删不干净，而且程序退出时还会把
  ; settings.json 写回数据目录，等于「删除数据」之后又把目录复活。
  nsExec::Exec 'taskkill /IM ${APP_EXE} /F'
  Pop $0
  Sleep 600

  Delete "$SMPROGRAMS\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  DeleteRegValue HKCU "${RUN_KEY}" "VesperBoard"
  DeleteRegValue HKCU "${RUN_KEY}" "WestlakeDock"
  DeleteRegKey HKCU "${APP_KEY}"
  DeleteRegKey HKCU "${INNO_KEY}"
  ; 同上：目录里没有我们自己的主程序就不动它。
  ${If} ${FileExists} "$INSTDIR\${APP_EXE}"
  ${OrIf} ${FileExists} "$INSTDIR\WestlakeDock.exe"
    RMDir /r "$INSTDIR"
  ${EndIf}

  IfSilent keep_data
  MessageBox MB_YESNO|MB_ICONQUESTION "是否同时删除本机数据？$\r$\n$\r$\n包括登录令牌、会话、设置、转换历史和日志（%LOCALAPPDATA%\VesperBoard）。$\r$\n选择「否」会保留，重装后无需重新登录。" IDNO keep_data
  RMDir /r "${DATA_DIR}"
  ; 诊断目录只放我们自己写的两个文件：逐个删再 RMDir，不用 /r（万一里面被
  ; 塞了 junction，递归删除会跟进去删别处）。
  Delete "${DATA_DIR}-diag\boot-trace.log"
  Delete "${DATA_DIR}-diag\startup-error.log"
  RMDir "${DATA_DIR}-diag"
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
