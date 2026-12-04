# 安全审查 · 西湖课业助手（2026-11-20）

范围：`main.py`、`wsdock/`、`tools/`、`tests/`（共 34 个 py 文件，约 7100 行），
运行环境 `%LOCALAPPDATA%\VesperBoard`。

## 一、结论

| 项 | 结果 |
|---|---|
| 硬编码密钥 / 令牌 | 无 |
| 凭据落盘 | Windows DPAPI 加密，仅本机本用户可解 |
| 依赖真实性 | 5 个第三方包全部真实存在，无幻觉包 |
| 出网域名 | 只有学校两个域名，无遥测 |
| DeepSec | 1 条 medium（开发工具，非发布代码） |
| 发现并修复 | 3 处（见第五节） |

## 二、密钥

- 全仓扫描 `api_key|secret|password|token=|Bearer|sk-…|AKIA…|ghp_…`：只命中
  `canvas.py` 里拼 `Authorization` 头和 i18n 里的说明文案，**没有任何字面量密钥**。
- 令牌与会话存 `canvas_token.bin` / `canvas_session.bin` / `ams_session.bin`，
  由 `wsdock/security.py` 走 `CryptProtectData`（带固定 entropy、
  `CRYPTPROTECT_UI_FORBIDDEN`）。文件被拷到别的机器 / 别的 Windows 账号下无法解密。
- 空值会直接删除文件；登出同样 unlink。
- 设置页的令牌/会话输入框是 `Password` 回显，不落 `settings.json`
  （该文件注释里明写 "never contains secrets"，实测也确实没有）。

## 三、隐私

**出网**：`canvas.westlake.edu.cn`、`ams.westlake.edu.cn` 两个域名，外加登录窗加载的
学校 SSO 页面（那些页面自身的第三方资源不受本程序控制）。无分析/上报 SDK。

**落盘**（全部在 `%LOCALAPPDATA%\VesperBoard`）：

| 文件 | 内容 | 敏感度 |
|---|---|---|
| `*.bin` | DPAPI 加密的令牌/会话 | 中（加密） |
| `settings.json` | 刷新间隔、层级、分组开关、ball 坐标 | 低，无凭据 |
| `archived.json` | 归档的作业标题/课程 id | 低 |
| `debug/ams_lessons.json` | 课表快照 | 低 |
| `dock.log` | 运行日志 | 见下 |
| `web-profile/` | QtWebEngine 的 cookie 与缓存 | **见下** |

两个需要知道的事实：

1. **日志曾经写了真实姓名**（`ams 登录成功（<姓名>）`）。已改为不输出姓名。
2. **`web-profile/Cookies` 里 cookie 是明文**（`value` 有值、`encrypted_value` 为空），
   包含 Canvas 的 `_normandy_session`、AMS 的 `SESSION`。这是 QtWebEngine 的行为，
   与普通浏览器的 profile 同级：同一 Windows 账号下的任何程序都能读到。程序自己另存
   了一份 DPAPI 加密的副本用于静默登录。要更强可以登录后清 profile，代价是 SSO 免密续期失效。

**只读自己的 profile**：`browser_cookies.read_cookies()` 打开的是本程序
`web-profile/Cookies`（`mode=ro`），不会去读 Edge / Chrome 的 cookie 库。

## 四、依赖（幻觉包核对）

声明依赖只有 `PySide6>=6.5`、`requests>=2.28`。
venv 实际安装 12 个包，全是这两个的传递依赖（certifi、charset-normalizer、idna、
urllib3、shiboken6、PySide6 及其子包），没有多余项。

逐一核对 PyPI：

| 包 | 版本 | PyPI |
|---|---|---|
| PySide6 | 6.12.0 | ✅ 存在，同为最新 |
| requests | 2.34.2 | ✅ 存在，同为最新 |
| Pillow | 13.0.0 | ✅（仅 tools/ 用，不进 app venv） |
| numpy | 2.5.5 | ✅（同上） |
| pytest | 9.2.0 | ✅（仅测试） |

## 五、DeepSec

命令：`python -m deepsec shield scan <src> --layer all --no-remote-l3`
（扫的是剔除 `.venv`/缓存后的源码副本，29 个文件）

**唯一一条 medium**：`sast_ssrf_fetch_user_url`，定位 `tools/paper_gen.py:81`
—— 那是开发工具访问本机 Paper MCP（`127.0.0.1:29979` 常量），不在发布范围，
属于规则对 `urlopen(req)` 变量的启发式误报。

不过它指出的方向是对的，顺着查出**应用侧一个真实问题**并已修：

> `settings.json` 里 `canvas_url` / `ams_url` 任何同用户进程都能改，
> 改了之后程序会把带会话 cookie 的请求发到那个地址。

修复：`Settings.load()` 里加 `safe_base_url()` 白名单——1.1.0-beta.3 起只接受 `https`、
**精确等于** `canvas.` / `ams.` / `iam.westlake.edu.cn`、且端口为 443（或省略）的地址，
否则回落默认。实测拒绝：`http://` 降级、`evil.example.com`、
`canvas.westlake.edu.cn.evil.com`、`https://user:pw@evil.com`、`file://`、
`https://canvas.westlake.edu.cn:8443`、其他 `*.westlake.edu.cn` 子域。

## 六、本轮修掉的三个问题

1. **DPAPI 悬垂指针**：`security._blob()` 返回的结构体只存了 `create_string_buffer`
   的裸指针，buffer 一出作用域就被回收，`CryptProtectData` 读到的是已释放内存。
   已把 buffer 挂到结构体上保活。
2. **日志泄露姓名**：改为只记录「身份已识别=True/False」。
3. **base URL 未校验**（SSRF / 会话外泄路径）：见上。

改完 `pytest` 37 项全过。

## 七、剩下的风险（已知、已接受）

- 明文 cookie profile（QtWebEngine 行为），影响面 = 同 Windows 账号的程序。
- 内置登录窗加载的是学校页面，页面里的第三方资源不受控。
- `tools/` 下的立绘自动化脚本会操作键鼠与剪贴板，只在手动运行且 ChatGPT/Paper 在前台时生效，
  不随程序启动。
- 程序未做代码签名；从别人那里拿到安装包时无法验证来源。

---

# 1.0.0 复查（2026-11-20 晚）

打包与跨平台改造之后重扫一遍。范围：`main.py`、`wsdock/`、`tools/`、`tests/`、
`packaging/`、`.github/`，以及 `dist/` 下四个产物。

## 结果

| 项 | 结果 |
|---|---|
| 源码密钥字面量 | 0 命中（含 .nsi/.iss/.sh/.ps1/.spec） |
| 产物里的本机信息 | 0 命中（`<用户名>` / 真实姓名 / `@westlake`） |
| `.deb` 里的构建路径 | 0 命中 |
| 依赖真实性 | pyinstaller 6.22.3、pillow 13.0.0、pefile 2024.8.26 均在 PyPI |
| DeepSec | 仍是那 1 条 medium（`tools/paper_gen.py:81`，本机 MCP 常量，非发布代码） |
| 测试 | 43 项通过 |

## 本轮修掉 / 处理掉的

1. **日志里的真实姓名**：`dock.log` 里两条历史记录（`ams 登录成功（<姓名>）`）已删除。
   代码在上一轮已改成只记布尔值，新日志不再出现姓名。
2. **`.gitignore` 漏了构建产物**：`dist/`（576 MB + 三个安装包）、`build/`、`.venv*/`
   之前没被忽略，直接 `git add .` 会把整个安装包塞进仓库。已补上。
3. **未使用的 Inno Setup 安装器**（14 MB）已从临时目录删除；NSIS 工具链保留在
   `%TEMP%\nsis`，方便重打安装包。

## 新增的已知风险（打包/跨平台带来）

| 风险 | 说明 | 建议 |
|---|---|---|
| macOS 钥匙串写入时密码在 argv | `security add-generic-password -w <密码>` 是命令行参数，同一台机器上的其它进程在那一瞬间能从 `ps` 看到 | 窗口只有毫秒级；若在意，改用 `keyring` 库（走 Security.framework，不进 argv） |
| Linux 无 `secret-tool` 时降级为明文文件 | 写 `canvas_token.bin.plain`，权限 0600 | 桌面发行版一般都有 libsecret；没有时至少权限是本用户可读 |
| WebEngine profile 的 cookie 是明文 | Chromium profile 的固有行为，三端一致 | 影响面 = 同账号下的进程；程序另存了 DPAPI/钥匙串加密的一份 |
| 二进制未签名 | Windows SmartScreen、macOS Gatekeeper 都会拦 | 面向他人分发前需代码签名/公证 |
| 安装包内含校方角色立绘 | `assets/pet/` 是学校 IP，属授权问题而非安全问题 | 公开发布前取得授权，或删掉该目录后重打（程序会退回矢量圆球） |
| 打包工具来源 | NSIS 3.11 来自 SourceForge 的官方 zip；Inno Setup 来自 GitHub 官方 release（已弃用） | 两者均未做签名校验；只应在本机打包，别在共享机器上跑 |
| `pefile` 装进了 mamba 的全局 Python | 为了查看 DLL 依赖装的，只在审计时用过 | 与发行无关；想清掉可 `pip uninstall pefile` |

## 出网清单（未变）

`canvas.westlake.edu.cn`、`ams.westlake.edu.cn`，以及内置登录窗加载的学校 SSO 页面。
无遥测、无分析 SDK；打包产物里也没有任何回调地址。

---

# 数据加密一览（2026-11-20 深夜）

用户问"这些信息加密了吗"。逐个文件回答：

| 位置 | 内容 | 加密 |
|---|---|---|
| `canvas_session.bin`（Canvas cookie jar） | 账号会话 | ✅ Windows DPAPI；macOS 钥匙串；Linux `secret-tool` |
| `ams_session.bin`（AMS SESSION） | 账号会话 | ✅ 同上 |
| `canvas_token.bin`（手动粘贴的令牌） | 访问令牌 | ✅ 同上 |
| `settings.json` | 形象/大小/分组/刷新间隔/球坐标 | ❌ 明文，但**不含任何凭据** |
| `archived.json` | 归档的作业标题与课程 id | ❌ 明文（只暴露你在上哪些课） |
| `dock.log` | 运行耗时、数据刷新、登录页 URL | ❌ 明文；已去掉姓名 |
| `debug/ams_lessons.json`、`web-cache/` | 课表快照、网页缓存 | ❌ 明文 |
| `web-profile/Cookies` | 登录窗的会话 cookie | ⚠️ **原为明文，已修**（见下） |

Linux 上没有 `secret-tool` 时会降级成 `*.bin.plain`（权限 0600）——这一点没有变，
报告里也一直标着。

## 本轮修复：登录窗不再把 cookie 写盘

QtWebEngine 的 cookie 库是明文的，里面就是 Canvas / AMS 的会话——等于把钥匙摊在
磁盘上。改动两处：

1. `login.py` 里 profile 的持久化策略从 `ForcePersistentCookies` 改成
   `NoPersistentCookies`：cookie 只存在于登录窗的内存里，关闭即消失。
   会话仍然可用——登录过程中我们通过 `cookieAdded` 实时抓取，随即经 DPAPI 存成
   `canvas_session.bin` / `ams_session.bin`，API 请求用的是这份。
2. 启动时清理旧版本留下的明文库（`web-profile/Cookies*` 与
   `web-profile/Network/Cookies*`），日志里记一行「已清理明文 cookie」。

配套改动：登录窗创建时把 DPAPI 里的会话 cookie **注入内存 profile**
（`LoginWindow._seed_cookies`），所以「静默续期」不会因为拿不到磁盘 cookie 而退化成
要求重新输密码。实测注入后窗口内已有 AMS `SESSION` 与 Canvas `_normandy_session`。

验证：清空后启动，`web-profile/Cookies` 不再生成；数据刷新正常（用的是 DPAPI 会话），
45 个测试通过。

---

# 1.0.0 复查（2026-11-21 晚）：凭据隔离与卸载

外部评审指出两处 P0 问题。两处都属实，已修：

## 1. 上传/下载会把 Canvas 凭据发给第三方域名

`CanvasClient` 原来把 `Authorization: Bearer <token>` 设在 Session 的默认请求头上，
cookie 又是用 `jar.update({...})` 注入的（domain 为空，`http.cookiejar` 会把它发给任意主机）。
而 `_upload_one()` 直接拿这个 Session POST Canvas 返回的 `upload_url`——
按 Instructure 的流程，这个地址常常是 Amazon S3 之类的外部对象存储。
两条凭据就这样随上传请求一起出去了。`download()` 对外部附件地址同理。

**修复**（`wsdock/net.py`、`wsdock/canvas.py`、`wsdock/ams.py`）：

- `set_cookies()` 把每个 cookie 绑定到服务自己的主机，不再有 domain 为空的 cookie
- `TransferSession`：干净 Session，不带 Authorization、不带 cookie，只用于外部上传/下载
- `_request()` 拒绝访问与 Canvas 不同来源的绝对 URL（分页 `Link` 也是输入）
- 上传成功后 `Location` 回调必须是 Canvas 自己的域名，否则直接报错，不跟过去
- 下载按目标来源分流：Canvas → 带凭据；外部 → `TransferSession`

判定用 `same_origin()`：scheme + 主机 + 端口全等，不做后缀匹配。

新增回归测试 10 项：`tests/test_canvas.py`（上传/下载不带凭据、跨来源拒绝、cookie 绑定域名）、
`tests/test_net.py`（来源比较、去重优先级）、`tests/test_paths.py`（迁移后删旧目录）。

## 2. 卸载删不掉真正的数据目录

改名后数据目录是 `%LOCALAPPDATA%\VesperBoard`，但 `windows_installer.nsi` /
`windows_installer.iss` 还在删 `%LOCALAPPDATA%\WestlakeDock`；安装目录与可执行文件名
也还停留在 `WestlakeDock.exe`。选择「同时删除本机数据」时，真正的令牌与会话会留在磁盘上。

**修复**：

- 两个安装脚本全部改成 `VesperBoard` / `VesperBoard.exe` / `%LOCALAPPDATA%\Programs\VesperBoard`
- 卸载时同时删除 `VesperBoard` 与 `WestlakeDock` 两个数据目录（注册表 Run 值也一并清）
- `paths._migrate_legacy()`：先复制到 `.migrating` 临时目录再改名，**完整成功后才删除旧目录**；
  复制失败就保留旧的，下次启动再试

## 顺带修掉的

- `requirements.txt` 固定版本（`PySide6==6.12.0`、`requests==2.34.2`）
- CI 增加独立的 `test` job，构建前必须 `pytest` 通过
- README 的隐私段落改成实际行为（原来写的「不上传任何数据」与提交功能矛盾）
- 版本号保持 1.0.0：尚未发布，直接覆盖原构建

## 仍然成立的风险

- 手动创建 Canvas Personal Access Token 的分发方式，按 Instructure 的 API Policy
  属于开发测试用途；面向其他学生发行前需要走 OAuth 并取得学校管理员许可
- AMS 接口未取得学校书面的第三方客户端许可
- 校方形象与校徽的授权、项目 LICENSE、Qt LGPL 义务：见 `LICENSE` 与 `THIRD_PARTY_LICENSES.txt`

## 重打包复扫（2026-11-21 21:30）

修完凭据与卸载问题后，对 `releases/Vesper_Board_1.0.0`（发行源码，不含 `tools/`）
重新跑 `deepsec shield scan --layer all --no-remote-l3`：33 个文件，0 findings。

---

# 第二轮复查（2026-11-21 晚，zcode 只读审查）

用 `zcode` 对全仓做了一次只读审查（显式禁用 Edit/Write）。它给了 19 条，我逐条
对着代码核过：**P0 1 条、P1 4 条全部属实**，P2 里有 10 条是真问题、2 条不修并记录。
下面只写确认过的。

## P0

**登录窗按子串判断域名**（`ui/login.py` 的 `_on_cookie`）：`if "westlake.edu.cn" in domain`
会把 `westlake.edu.cn.evil.com` 判成校内域，其 cookie 经 `save_cookie_map` 持久化，
下次 `_seed_cookies` 又按原域名注入回浏览器。改成 `net.in_domain()` 的后缀匹配；
回放时再过滤一次，存坏的旧 map 也不会被重放。

## P1

1. **登录校验绕过隔离层**：`_canvas_session_works` / `_ams_person_name` 用裸
   `requests.get(cookies=dict)`（无域名 cookie）且默认跟随重定向。改为
   `GuardedSession` + `set_cookies` 绑定域名 + `allow_redirects=False`。
2. **卸载不结束进程**：NSIS / Inno 卸载段都补上 `taskkill /IM VesperBoard.exe /F`。
   否则文件占用删不干净，程序退出时还会把 `settings.json` 写回去，数据目录「复活」。
3. **迁移失败留下空目录**：`data_dir()` 原来在迁移失败后仍 `mkdir`，下次启动
   `root.exists()` 成立就永久跳过迁移。现在失败时返回旧目录继续用，下次再试。
4. **迁移早于单实例锁**：`main()` 把 `already_running()` 提到最前；非 Windows 的
   `QLockFile` 改放数据目录的父级（`root_dir().parent`），不再触发迁移。

## P2（已修）

- `net.origin()` 捕获畸形端口（`https://h:abc/`）→ 按不同来源处理，不再抛 ValueError
- `_dedupe` 直接丢弃**没有域名**的 cookie（最危险形态），并加锁（六线程共享 Session）
- `TransferSession.trust_env = False`：不读环境代理、不让 `.netrc` 附加 basic auth
- `Retry-After` 非数字时回退 3 秒（原来是裸 `float()`）
- 下载文件名补上控制字符、结尾点/空格、`CON`/`NUL` 等保留名、超长截断
- `clear_cookies` / `clear_ams_cookies` 改走 `save_secret(path, "")`，同时清 `.plain` 与钥匙串
- 互斥量改用 `WinDLL(use_last_error=True)`，名字去掉版本号（升级共存期也只允许一个实例）
- `dock.log` 改 `RotatingFileHandler`（1 MB × 2）
- `settings/archive/reminders` 改 `os.replace` 原子写
- `safe_base_url` 用 hostname 重建，丢掉 `user:pass@`

## 未修（记录）

- 登录窗的会话校验仍在 UI 线程执行，最长 6 秒（`_throttled` 每 4 秒一次）。要彻底
  解决得把它挪进线程池，属于界面结构调整，留到下一轮。
- Canvas 错误响应体 `resp.text[:160]` 仍会进日志（不含凭据，服务端可控内容）。

## 复核阶段发现的新问题（已修）

第二轮复核（同一次 zcode 调用）在验证改动时又抓到三条，其中一条是我自己引入的：

- **单实例检查被调用了两次**：把 `already_running()` 提到 `main()` 开头时，旧调用没删。
  Windows 上第二次 `CreateMutexW` 会返回 `ERROR_ALREADY_EXISTS`（即使属主是自己），
  于是程序把自己当成「已有实例」直接退出 —— 打包后的 exe 双击秒退。
  修复：删掉旧调用，并让函数幂等（`_MUTEX` / `_LOCK` 已持有直接返回 False）。
- **`CreateMutexW` 不清零 last error**：成功时残留的上一次 183 会被误读。
  修复：调用前 `ctypes.set_last_error(0)`；句柄为 0 时抛错回退到 `QLockFile`。
- **Inno 的 taskkill 放在 `usPostUninstall` 太晚**：那时文件已经删过了，而进程还锁着 exe。
  修复：挪到 `usUninstall`（NSIS 的位置本来就是对的）。
- **`Retry-After` 的负值 / NaN**：`float()` 能解析成功，但 `time.sleep()` 会抛 ValueError。
  修复：`isfinite` 检查后夹到 `[0, 30]`。

---

# 第三轮：攻击面审查（2026-11-21 深夜）

这一轮不再只看桌面端主流程，而是按攻击面过一遍：凭据、网络、本地文件、代码执行、
供应链、安装器、安卓端、发布卫生。桌面端**没有新的 P0**，上一轮 10 项逐条回归确认未复发；
问题集中在安卓与发布卫生。

## P1（已修）

1. **安卓凭据明文 + 允许云备份**：`SessionStore` 用普通 `SharedPreferences`，
   manifest `allowBackup="true"` —— 换机/云备份会把 Canvas 会话整份带出设备。
   修复：`allowBackup="false"`、`usesCleartextTraffic="false"`。
   加密存储（EncryptedSharedPreferences/Keystore）留作下一步。
2. **1.1.0 快照含不该发布的内容**：`tools/`（会读浏览器缓存与剪贴板）、
   `assets/ref_*` 与 `assets/refs/`（校方/第三方参考图）、README 里的本机绝对路径。
   修复：删除这三类内容，README 改为 `python main.py`，CI 与 1.0.0 对齐。
3. **安卓登录整包回传 cookie 且重登不清理**：`getCookie(BASE)` 拿的是该域下全部 cookie，
   每次点「完成」都保存；重新登录直接复用旧会话。修复：进登录页先
   `removeAllCookies` + `flush`；`SessionStore.clear()` 一并清 `user_name`。

## P2（已修）

- 下载也强制 https（原来跨域附件允许 `http:`，签名 query 会明文过网）
- `browser_cookies` 与登录窗完成判定统一用 `in_domain()`（原来一处 `endswith` 少点边界）
- 数据目录在 POSIX 上 `chmod 0700`（umask 022 建出来是 0755，同机其他用户可读课程名）
- `write_text_atomic` 临时名带 pid 且用 `O_EXCL` 打开（防预置符号链接）
- 导入形象 `copytree(..., symlinks=True)`（不解引用恶意链接）
- CI 加 `permissions: contents: read`；构建依赖拆到 `requirements-build.txt` 固定版本
- 安卓删掉未使用的 `ACCESS_NETWORK_STATE` / `POST_NOTIFICATIONS` 与 `work-runtime-ktx`
- 安卓改为**签名的 release 构建**（`assembleRelease` + 自签名）：不再 `debuggable`，
  也不带 Compose `PreviewActivity`；产物放到 `build/artifacts/VesperBoard-android.apk`
- `autostart` 的 LaunchAgent 标识与钥匙串标签从 `edu.westlake.dock` / `WestlakeDock`
  统一为 `com.vesperboard.app` / `VesperBoard`
- README / SECURITY 里过时的「粘贴 Admin-Token」说明改为登录窗流程

## 记录未修

- macOS 钥匙串写入仍用 `security -w <值>`，值会短暂出现在 `ps` 里（需要用
  Security.framework 绑定才能彻底解决，本机无法验证 macOS）
- 传递依赖（certifi/urllib3/shiboken6）未做 hash 锁定；GitHub Actions 仍 pin major tag
  而非 SHA（无法离线取得 SHA）
- `dock.log` 有两条写入通道（logging 与手工 append），轮转只覆盖前者
- 安卓会话仍是明文 prefs（现由 `allowBackup=false` + 应用沙箱保护）

---

# 第四轮复核（2026-11-22 凌晨）

针对最近改动（干净登录、置顶、主题令牌、紧急状态、可移植脚本）的复审。无新增 P0；两条 P1 已修。

1. **`warn_on_top` 缺 `QMessageBox` 导入**：设置页导入形象失败时会抛 `NameError`，
   警告框永远弹不出来。已在 `widgets.py` 补导入。
2. **登出不清 `cookies.bin`**：静默续期会拿残留的 IAM/Canvas SSO cookie 把会话「复活」，
   登出在下一个刷新周期被自动撤销。新增 `session.clear_cookie_map()`，
   两个登出入口都调用；配合已有的 `clear_cookies` / `clear_ams_cookies`。

P2 处理：
- 主动登录改用**一次性内存 profile**（`QWebEngineProfile(self)`），从构造上就没有旧 cookie，
  不再依赖 `deleteAllCookies` + 600 ms 的竞态窗口；也避免与静默续期窗争同一个持久 profile。
- `--login-check` 自检改为 `seed=False`，不再带真实凭据导航。
- WSL 脚本加 `set -u`；登录窗注释里的超时数字与实际值对齐。

未改（记录）：
- 登录窗置顶后切到其它应用仍浮在最前。这是「不被面板遮挡」的代价；
  可选的改进是失焦时撤置顶、重新激活时恢复。
- `render_qss` 仍是子串替换；已核对样式表输入全是常量，无用户可控文本，暂不构成问题。

## 数据落盘加密（1.0.1 之后）

### 威胁模型

「同机其它用户 / 文件被拷走 / 云同步把数据目录搬走 / 远程入侵者拿到文件读取权限」
这几种情况下，攻击者能读到文件，但不应该有这台机器的用户凭据（DPAPI 主密钥）。

### 设计

- **算法**：AES-256-GCM（`cryptography` 的 `AESGCM`），每条记录独立 12 字节 nonce，
  tag 自带完整性校验，篡改会在解密时抛 `InvalidTag`，不会解出垃圾数据。
- **密钥**：32 字节 `os.urandom`，只以 DPAPI 密文（`key.bin`）落盘；
  macOS 写登录钥匙串、Linux 写 Secret Service，两者都不可用时降级为 0600 的
  `key.plain`（与旧令牌的降级路径一致，文档里明说不假装安全）。
- **绑定**：AAD = `"VesperBoard/" + 逻辑名`（settings / archived / reminders / log），
  两个密文文件对调或改名都会解密失败。
- **覆盖范围**：设置、归档、提醒、日志（`LogSink` 按大小轮转，逐帧加密）。
- **不在范围**：导入的形象图片（非敏感）、下载的附件与导出的 `.ics`
  （用户主动导出、需要分享）、Chromium 的运行期缓存（改为内存缓存 + 启动/退出清理）。
- **迁移**：旧版本留下的明文 JSON 仍可读，下一次写入自动转成密文；
  `.plain` 兄弟文件在首次写入后被覆盖清零再删除。

### 已知限制

- DPAPI 保护的是「同一 Windows 账户」：以该用户身份运行的恶意程序同样能解密。
  要抵御这一层需要主密码（未实现）。
- 密钥丢失（换账户、重装系统、删除 `key.bin`）等于数据丢失，程序会退回默认设置。
- Windows 上 `os.chmod(0o600)` 只动只读位，真正的保护来自 DPAPI 与用户目录 ACL。


---

## 1.0.3 改动：解不开的文件不再被覆盖

**问题**：`vault.read_bytes` 在 `unseal` 失败时返回 `None`，调用方按默认值继续跑；
下一次保存（改设置、清提醒）就把那份**仍可能救回来的密文**覆盖掉了。换账户、
`key.bin` 暂时读不到、文件被改过一个字节，都会走到这条路上——用户看到的是
「设置全没了」，实际是被自己的默认值冲掉的。

**现在**：

- 读失败时把路径记进 `_BLOCKED`，返回默认值让界面照常起来（不崩）。
- `write_bytes` 发现目标在 `_BLOCKED` 里就抛 `VaultError("… 拒绝用新内容覆盖")`，
  原文件一个字节都不动。
- 只有显式 `vault.release(path)` 才解除写保护——留给「用户确认放弃旧内容」的界面用。
- `reset_cache()` 同时清空写保护（测试与换密钥时用）。
- 日志从 `warning` 升到 `error`，明确写「本次只读，不会覆盖」。

单测：`tests/test_vault.py::test_corrupt_ciphertext_is_read_only` —— 造一段坏密文，
断言读回默认值、写入被拒、文件字节不变、`release` 之后才可写。

### 主窗口（`wsdock/ui/shell.py`）的数据边界

- 搜索索引只存在内存（`Shell._build_index`），不落盘：标题、课程名都是用户数据。
- 窗口不新增任何持久化文件；插件卸载时先 `PluginStore(id).clear()` 删掉该插件的
  加密 KV，再删目录，删除目标必须正好是 `plugins/<合法 id>`（`uninstall_target`），
  内置插件和任意其它路径一律拒绝。
- 日志只记数量与插件 id，不记作业标题、邮件主题。
- 消息页的「已读」只存 `Notice.uid` 列表，文件 `<数据目录>/msg_read.json`，
  AAD `msg:read`，走同一套 vault；文件里没有标题，读不出来就当没读过，不影响使用。
- 主窗口的提交走和面板同一条路：对话框里选文件 → 二次确认 → `worker.request_submit`；
  附件下载先弹系统「保存附件」，用户选定路径后 `worker.request_download` 才发请求。
- 归档写 `archived.json`（AAD `archived`，同一套 vault）；归档只影响显示，不改 Canvas。
- 插件安装只读 `manifest.toml`（不执行插件代码），确认权限后才把目录复制到
  `plugins/<id>`；先复制到 `.installing` 再改名，半途失败不会留下半个插件。
  装好后默认**不加载**，需要在插件卡片上再点一次「启用」。

### 2026-12-03 第三方审核整改（插件边界 / 网络 / 退出）

- **OIDC 不再交给插件**：`HostAPI.oidc()` 已移除，改为 `api.oidc_request(name, path, method)`；
  令牌只由宿主注入，插件只拿 JSON；只允许 GET/POST、issuer 同源相对路径，不跟重定向。
- **会话不再外露**：`api.session_for(url)` 返回只有 `get()` 的 `PluginSession`，
  不暴露 cookie 与原始 `requests.Session`；重定向逐跳校验、只允许同主机。
- **插件 GET 重定向**：`api.get()` 手动跟 3xx，每一跳重新检查 https / 域名，
  跨主机直接拒绝；响应只给 `status/text/content_type` 快照。
- **第三方插件默认关闭**：内置插件仍默认启用；用户插件必须在卡片上「启用」并二次确认。
  `kind = "process"` 目前没有进程宿主，Registry 明确拒绝加载并写日志。
- **退出不再强杀线程**：`Worker.stop()` 只做协作式停止 + 等待，超时保留引用让进程退出，
  不再 `terminate()`（避免写 cookie / AES 文件到一半被杀）。
- **登录窗收窄**：主框架只允许 `https://*.westlake.edu.cn`；禁止新窗口、下载、证书错误；
  登出时清掉仍存活登录窗的 WebEngine cookie 与 HTTP 缓存。
- **日志导出脱敏**：`wsdock/redact.py` 抹掉 Authorization / Cookie / 签名参数 / 常见令牌。
- **Windows 数据目录 ACL**：`paths._harden_dir()` 用 `icacls` 去掉继承，只保留当前用户 + SYSTEM。
- **AMS 重定向**：不再自动跟随 3xx，重定向按「登录已失效」处理，避免把请求带去别的域名。

### 2026-12-03 源码审查整改（code-review-1.1.0）

- **Worker 唤醒竞态**：`_wake.clear()` 移到读取任务之前，生产者的 `set()` 不再被吞；
  提交/详情/下载不再最坏等一个轮询周期。
- **日志导出统一脱敏**：日志导出一律走 `redact_sensitive_data()`；新增裸 JWT 规则。
  （旧设置页与 `panel.py` 已删除，更新检查抽到 `ui/updates.py`。）
- **Vault 只读降级**：`Settings.save()` 把 `VaultError` 转成 `OSError`；插件状态、审计、
  插件缓存、归档的写入点都补了 `VaultError`，主密钥损坏时不再整页崩。
- **插件完整性锚定**：安装完成时把插件目录每个文件的 SHA-256 写入 `hub/integrity.json`；
  每次加载前比对，不一致拒绝执行；卸载时清除记录。内置插件不走这套。
- **OIDC 重定向纪律**：discovery / token / profile / 授权检查全部 `allow_redirects=False`；
  endpoint 必须在 issuer 同源；issuer 必须是 https。
- **恶意清单防护**：`order = "abc"` 这类字段改为抛 `ManifestError`，不再打穿单插件隔离。
- **QLabel 纯文本**：标题/说明/Toast 强制 `PlainText`，插件或公告文本不会被当作富文本解析。
- **消息角标**：改用 `MessagesPage.unread_count("all")`，并新增 `unread_changed` 信号，
  读完消息后角标即时归零。
- **插件默认关闭 + 完整性**：用户插件必须通过安装界面安装并手动启用；`process` 清单明确拒绝。
- **杂项**：用户插件 dotted entry 不再 `import` 任意模块；URL 只打开 https 且受插件域名
  白名单约束；`icacls` 用进程 SID 并只在成功时记为已加固；下载默认目录走
  `QStandardPaths`；插件状态扫描加 `_scanned`；Toast 改单例定时器。

### 2026-12-03 外部审计整改（1.1.0-beta.3）

针对独立审计提出的插件权限隔离与网络边界问题，本版做了以下实质修改。
回归测试见 `tests/test_hub.py`、`tests/test_canvas.py`；**注意**：本节初稿写了
「每一条都有对应回归测试」，事后用变异测试核对，其中 6 处防护删掉后测试仍然全绿
（详见下一节），那句话不成立，已随下一节的补测一起修正。

- **删除 `HostAPI.broker` / `HostAPI.gate`**：插件不再能直接拿认证管理器或写操作门；
  `PluginSession` 的原始会话改放闭包，不再有 `_PluginSession__raw` 属性。
- **`ActionTicket` 不可变、不含回调**：票面与内部执行单分离，默认 120 秒过期；
  确认前先写审计，审计不可写则拒绝执行。宿主 UI 增加确认框（`ui/shell.py`）。
- **公共后缀与 IP 不能作为授权域**：`auth = ["cn"]` 这类清单直接拒绝；新增 `=host`
  精确匹配；运行期 `host_allowed()` 对公共后缀再兜一层。
- **旧版 Cookie 按来源绑定**：Canvas / AMS 的旧快照分别绑定各自主机，不再产生
  无 domain cookie。
- **OIDC 插件请求只开放 GET**：POST 需宿主逐路径登记（`allowed_posts`），插件侧拒绝。
- **端口与重定向**：插件网络、基础 URL、认证请求只允许 443；重定向必须同源。
- **下载 SSRF 与配额**：逐跳校验 https / 443 / 公网 IP，拒绝回环、私网、链路本地、
  云元数据地址；按元数据或 512 MiB 上限截断，失败删除半截文件；上传地址同样校验。
- **写请求不自动重试**：仅 GET/HEAD/OPTIONS 重试；作业提交异常时先回查提交状态。
- **字节码缓存**：加载前清理 `.pyc`，加载期间禁止写入；残留 `.pyc` 时完整性校验失败。
- **响应体流式上限**：插件 HTTP 响应最多读 2 MB。
- **登录窗**：子框架同样限制在校内域，拒绝 `data:` / `blob:` 导航。
- **明文密钥告警**：Linux 无 Secret Service 时启动日志明确提示降级强度。

仍未完成、需要发行工程配合的项：独立进程插件宿主、完整传递依赖哈希锁定、
SBOM、Windows Authenticode 签名。这些不是代码层能单独解决的，已在
`CHANGELOG.md` 的 1.1.0-beta.3 说明中标注为后续版本工作。

### 2026-12-03 第二轮审查整改（ecc 五角色 + 变异测试）

用 ecc 套件的五个角色（security-reviewer / python-reviewer / silent-failure-hunter /
code-reviewer / pr-test-analyzer）对上一版修复重做一遍审查。结论按「审计方自己
能不能绕过」组织，不按代码行数组织。

**权限边界还能绕的三条（都已修）**

- `_HostAPI__broker` / `_HostAPI__gate` 出现在 `dir()` 里，`api._HostAPI__gate.confirm(t)`
  可以跳过用户确认。改为注入三个窄能力闭包，`dir()` 里不再有任何宿主对象。
- `api.manifest` 是普通槽 → 一行 `api.manifest = parse({...})` 就能给自己扩权。
  改为只读 property，权限在 `__init__` 快照成不可变元组，构造后 `__setattr__`
  直接拒绝。
- `PluginSession._allowed` 可写 → 拿 canvas 的客户端去读 ams。授权范围移进闭包，
  且 `session_for()` 把会话钉死在请求时那个主机（`"=" + host`）。

**静默失败里最要命的四条（都已修）**

- 主密钥读失败 → 生成新密钥并覆盖 → 已加密的设置/Cookie/审计**永久**解不开。
  现在只有 `FileNotFoundError` 才算「没有密钥」，读不出/解不开一律抛 `VaultError`
  并且不重建。
- 钥匙串写失败被当成「不可用」→ 会话 cookie 静默降级明文，还顺手删掉原密文。
  现在写入失败直接上抛，不写明文、不删旧密文；只有「本机确实没有凭据服务」
  才允许 0600 明文。
- 单门课拉取失败 `return []` 且无日志 → 首页少报作业，最可能害人错过 ddl。
  现在收集到 `last_errors` 并记 warning，全部失败才抛错。
- 提交失败后的回查把**上一次**的提交当成本次成功。现在只认 `started - 5` 秒之后、
  且 attachments 覆盖本次上传 file_id 的提交。

**测试有效性（这是最重要的一条）**

`pr-test-analyzer` 做了约 28 个变异实验，结论：18 条安全用例里真正在验证防护的
约 8 条。**6 处安全闸门在删掉后测试仍然全绿**：`_require_public_https` 里的
`_resolve_public` 调用、hub `_parse_https` 的 userinfo、`OidcAuth._endpoint` 同源、
`OidcAuth.allowed_posts`、PKCE 的数学关系、`CookieAuth.cookie_map` 的域绑定。
另有若干恒真断言（半截文件叫 `.part`，却断言 `big.bin` 不存在）。

本轮补的用例都做过变异验证（删掉被测防护 → 用例必须变红），包括：

- `HostAPI.get()` / `PluginSession.get()` 的目标地址校验（域名指到内网也拒绝）；
- OIDC 的 POST 白名单、issuer 端口与 userinfo、endpoint 同源、PKCE 三元组关系；
- 两个 provider 共用一份 store 时令牌互不覆盖；两条 401 路径都清盘上令牌；
- 文件落盘 0600 是「创建即生效」而非「写完再 chmod」，失败不留 `.tmp`；
- `CookieAuth.session()` 只分发已登记域的 cookie，且旧版 jar 在未登记域上连读都不读；
- 「带端口就拒」与「只拒非标准端口」能区分开（补了 `https://host:443/` 的正向对照）；
- `Settings.load()` 对磁盘上的怪类型逐字段回退默认值，合法值不被连带打回。

**新增的边界**

- `HostAPI.get()` / `PluginSession.get()` 每一跳都做地址校验（`net.require_public_host`）：
  白名单只约束域名，不约束它解析到哪儿，否则插件把域名指到 `192.168.1.1` 就成了
  内网探测器。Canvas 与插件 API 现在共用同一份实现（`wsdock/net.py`），不再各写一遍。
- 公共后缀判定从「黑名单」补成「黑名单 + 形状规则」：两段式、首段是共享前缀
  （`com`/`ac`/`co`…）、次段是两字母国别码，即判为注册局。`com.pl` / `ac.jp` /
  `co.il` 这些此前全部漏过，`firma.pl` 这类真实机构域名不受影响。
- 认证通道改用 `trust_env=False` 的独立会话：企业代理与 `~/.netrc` 都拿不到
  `client_secret` 与 refresh token。
- OIDC 令牌与 discovery 缓存按 provider 名分开存：多个后端共用一个 store 时，
  后登录的不会覆盖前一个的 refresh token。

**仍然是边界、不是沙箱**

inproc 插件与宿主同进程，`gc` / `__closure__` / `inspect` 都能挖到上面的封装。
这一版做的是**接口边界**（挡住照文档调用的越界、挡住顺手改字段的扩权）。
真正的隔离需要设计文档 §12 的独立进程宿主 + 受限 IPC；在那之前，
「只装可信插件」是唯一成立的策略。

### 2026-12-04 数据安全复核（wrasse，1.1.0-beta.6）

新增 AMS 静默续期（`wsdock/sso.py`）之后，对整份源码与本机落盘数据做了一轮复核。

**静态扫描**

- `wrasse audit . --mode standard --focus all --include-tests`：140 个文件，0 findings，
  `skipped: []`；`--focus privacy` 单独再跑一遍，105 个文件，critical / high / medium / low 全 0
- 扫描器有效性反测：用一份语法合法、含伪造 `AKIA…` 与 `log.info(... password=%s)` 的样本，
  正确命中 `secret/provider-key`（critical）与 `log/sensitive-field`（medium），
  确认 0 findings 不是规则引擎静默失效

**运行时取证**（扫描器声明不覆盖的部分）

- 数据目录根下所有文件都是 DPAPI 块头或 `VBX1` 密文帧，没有明文文件
- 解密日志 521 行：JWT、`Authorization`、`Cookie`、`token=`/`ticket=`/`session=`/`usk=`、
  `Bearer`、32+ 位十六进制、姓名、学号、邮箱、`ST-` 票根，十类特征全 0
- 登录窗 `History` 0 条、无 `Cookies` 与 `Login Data`，profile 使用 `NoPersistentCookies`
- 发行包不含 `.bin` / `.log` / `.key` / `.env`；唯一的 `.pem` 是 certifi 的公共 CA

**本轮修掉的两处（都由续期链引入）**

- `sso._follow()` 拒绝跨域跳转时把 `Location` 前 100 个字符写进日志，而 CAS 的
  `Location` 可能带 `?ticket=ST-…`。日志本身加密，但「导出诊断日志」会落成明文；
  改为只记 `scheme://host/path`
- `redact.py` 覆盖了 `token=` / `signature=`，但漏了 `ticket=`，也没有裸票根规则。
  补 `ticket` 参数名与 `\bST-[A-Za-z0-9-]{10,}\b`

两处各补一条回归测试（`tests/test_sso.py`、`tests/test_redact.py`），全量 406 passed / 1 skipped。

### 2026-12-04 上传路径复核（wrasse，1.1.0-beta.7 重发）

这一轮改的是 Canvas 提交：同源上传要带会话 cookie 与 CSRF，等于把「凭据发往
哪个主机」的判断从下载路径扩到了上传路径，改完重新审了一遍。

**静态扫描**

- `wrasse audit . --mode standard --focus all --include-tests`：149 个文件，0 findings，
  `complete: true`、`skipped: []`；`--focus privacy` 单独再跑，同样 0
- 首次 scan 唯一的命中是 `deps/undeclared-import`——`wsdock/net.py` 直接
  `from urllib3.util import parse_url`，而清单里只有 `requests`。虽然 urllib3 一直
  是 requests 的传递依赖，仍按「直接 import 就要直接声明」补进 `requirements.txt`
  与锁文件的 `# via` 注释（版本 `2.8.0` 与锁文件一致，哈希不变）
- 扫描器有效性反测：语法合法的探针（`log.info("... password=%s", password)`）
  被正确命中 `log/sensitive-field`，确认 0 findings 不是规则引擎静默失效

**人工复核（扫描器声明不覆盖的运行时行为）**

- 上传地址来自 Canvas 响应，按不可信输入处理：跨域仍走 `_require_public_https()`
  （https、443、无 userinfo、解析到公网、逐跳校验重定向）；同源分支用 `self.base`
  **重建** authority，只取 path 与 query，不把对端给的主机名交给 requests
- 同源判断 `same_origin()` 改用 `urllib3.util.parse_url`（与 requests 同一解析器），
  `userinfo` 非空、解析失败一律判为不同源；`_request()` 与 `_next_link()` 统一
  `urljoin` 后再判，`Link: <@evil.example/...>`、反斜杠、`canvas.edu.evil.example`
  这类伪装地址都有回归测试
- 上传响应 `Location` 用 `urljoin(upload_url, loc)`，跟随时检查 401、`>=400` 与
  最终 URL 的 `/login`；跨域回调不携带登录凭据
- 新增测试不打印、也不落盘任何令牌：`test_canvas.py` 断言 Authorization 为空、
  cookie 只含会话项，CSRF 从首页 meta 真正取得

全量 462 passed / 1 skipped。报告：`audit/wrasse-2026-12-04-beta7-r3.json`、
`audit/wrasse-report-2026-12-04-r3.html`。

### 2026-12-05 更新链路与插件目录加固（1.1.0-beta.8）

这一轮补的是「自动更新」引入的攻击面：功能把「有没有新版本」变成了「下载并
执行一个 exe」，中间任何一环被改写都等于远程代码执行。

**威胁模型（按攻击者能碰到什么排序）**

| 攻击者位置 | 旧逻辑下能做什么 | 现在 |
|---|---|---|
| 能改系统代理 / 装自定义根证书 | 同时改写 API 响应、校验值与安装包字节 | 更新请求 `trust_env=False`，只认 443，逐跳校验重定向 |
| 能接管仓库或 Release | 换掉资产并改 `digest` | 还要伪造 `SHA256SUMS.txt.sig`；私钥不在任何联网机器上 |
| 只能改 HKCU | 把 `InstallLocation` 指到任意目录，静默安装的 `RMDir /r` 跟过去 | 应用内更新改用 `/APPDIR=`；`$INSTDIR` 统一校验，空、UNC、盘根、系统目录回落默认 |
| 能在插件目录放 junction | 让 `rmtree` 顺着链接删到别处 | 删除只摘链接、不跟进去；越界路径直接拒绝 |
| 能写安装目录里的文件 | 直接换 exe 或源码 | 不在本轮范围（等同「本机已被拿下」），见「明确不做的」 |

**做了什么**

- `wsdock/update_sign.py`：Ed25519 离线签名。发布时
  `python scripts/sign_release.py sign dist/installer` 给 `SHA256SUMS.txt` 出
  `.sig`，公钥内置；验不过就不下载、不执行。与 API 的 `digest` 交叉核对，
  两源不一致同样拒绝。
- `wsdock/update_trust.py`：`WinVerifyTrust` 查 Authenticode。签名存在但无效
  （`TRUST_E_BAD_DIGEST`、`CERT_E_UNTRUSTEDROOT`、过期、吊销）一律拒绝执行；
  当前安装包未签名，只记日志，`REQUIRE_SIGNED` 留作证书到手后的开关。
- `wsdock/ui/updates.py`：`trust_env=False`（不读 `HTTPS_PROXY` /
  `REQUESTS_CA_BUNDLE`）、自建跳转跟随（每跳校验域名与 443）、
  `SHA256SUMS.txt` 限 64 KiB、把「网络失败」与「发布方没给校验值」分开报。
- `wsdock/hub/catalog.py`：`_safe_rmtree()` 不穿 junction；安装、更新、回滚、
  清理暂存全部改走它，越界路径拒绝并记日志。
- `packaging/windows_installer.nsi`：`/APPDIR=` 与 `ValidateInstDir`（安装段、
  卸载段各插一次）。

**明确不做的**

- **插件离线签名**：`wsdock/hub/catalog` 在安装目录里，能写它的人同样能改
  `wsdock/*.py` 或 `VesperBoard.exe`。签名只能拦住「写不进安装目录」的第三方，
  拦不住真正能利用它的人；这条边界写进 `docs/hub-plugins.md`，不再加一层看
  起来安全、实际不增加攻击成本的机制。
- **Authenticode 证书**：要买代码签名证书，不是代码层能解决的。证书到手后把
  `update_trust.REQUIRE_SIGNED` 打开，未签名就会从「记日志」变成「拒绝」。
- **NSIS 对 junction 的 `RMDir /r`**：NSIS 没有可靠的「不穿重解析点」删除原语。
  护栏是「目录里必须有我们自己的 `VesperBoard.exe` 才删」，这条从 beta.1 起就有。

测试：`tests/test_update_sign.py` 与 `tests/test_update_trust.py` 共 30 条，
`tests/test_updates.py` 增 11 条（签名通过、他人密钥、双源不一致、降级重放、
tag 不一致、逐跳跳转、相对 `Location`、跳转上限、大小上限、端口），
`tests/test_catalog.py` 增 5 条（junction、嵌套 junction、路径中间的链接、
文件级重解析点、越界拒绝）。全量 572 passed / 2 skipped。

### 2026-12-05 安全复核（第二轮，1.1.0-beta.8）

第一轮上线前又请了一轮只读审查，四个真问题，全部已修并补了回归用例：

| 问题 | 后果 | 修法 |
|---|---|---|
| 校验值与安装包地址只校验了仓库前缀，没校验 tag | 把地址指到旧发布：旧 `SHA256SUMS.txt` 与旧 `.sig` 自洽，验签必过，用户被「升级」回旧版本（降级重放） | `_trusted_asset_url(url, tag, name)` 把 tag 与文件名都当边界；清单与安装包必须同在命中的那个 tag 下；API 响应里的 `tag_name` 与请求的 tag 逐字核对；安装包名必须完全等于 `VesperBoard-<版本>-setup.exe`，删掉「只有一个就选它」的兜底 |
| `WinVerifyTrust` 返回码分类是 fail-open | `TRUST_E_EXPLICIT_DISTRUST` 等落到 `unknown` 后被放行；`WTD_REVOKE_NONE` 让 `CERT_E_REVOKED` 是死分支 | 补全拒绝码；`unknown` 一律不放行；吊销检查改 `WTD_REVOKE_WHOLECHAIN` + 只查本地缓存，查不到记为 `unverified`（与未签名同档） |
| `ValidateInstDir` 恒假、卸载段无护栏 | `StrCpy $0 $INSTDIR 2` 与 `"\"` 比较永远不成立，UNC、`\\?\`、`..`、`C:foo`、尾随点全可通过；卸载时 `RMDir /r` 没有 exe 判断 | 首字符判 `\`、判盘符相对、判尾随点/空格、逐字符找 `..`；安装段不合法回落默认并再校验，卸载段直接 `Abort`；两处 `RMDir /r` 都要求 `$INSTDIR` 里有 `VesperBoard.exe`（`uninstall.exe` 是通用名，不算证据） |
| 卸载插件仍是裸 `shutil.rmtree` | junction 保护漏在最需要它的路径上；`uninstall_target` 用 `resolve()` 还会把校验对象换成链接那一头 | `uninstall_target` 只做词法校验，卸载改走 `catalog._safe_rmtree`；`_safe_rmtree` 增加「路径中间不能有链接」检查；文件级重解析点改用 `unlink` |

顺带修掉的：`/D=` 在 NSIS 里被自己吃掉（`GetOptions` 取不到），原先那条「`/D=`
优先」是死代码，静默部署会被注册表里的 `InstallLocation` 覆盖；`releases/latest`
的相对 `Location` 会被当成不可信主机；下载与安装按钮连点会并发写同一个 `.part`
或拉起两个安装器；`_UpdateCheck` 的四个候选端点全部静默吞异常。

仍不做的与上一轮一致：catalog 离线签名、Authenticode 证书、NSIS 对 junction
的删除原语。
