# Changelog

本项目按 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 组织，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

### 修复

- **CI 从 beta.6 起一直是红的**（`test_integrity_rejects_symlinked_pycache`）：
  用例构造插件清单时漏传了插件目录，`has_bytecode()` 见 `path is None` 直接
  返回「没有字节码」，这条断言从写下那天起就没成立过。Windows（管理员）和
  Linux 的 runner 能建目录符号链接，所以只有 CI 撞上；没权限的机器一直安静跳过
- 插件字节码扫描不再依赖 `Path.rglob()` 是否返回符号链接目录（3.12 与 3.13
  的实现就不一样，不能押注）：改成自己遍历目录树，
  `__pycache__`、`*.pyc`、符号链接、目录 junction、指向插件目录之外的子目录
  一律按残留字节码拒绝加载；清理时只摘链接本身、不跟进去 `rmtree`；登记时
  清不掉就拒绝登记，免得出现「装好了却永远加载不起来」
- 字节码判定改成大小写无关：Windows 与默认的 macOS 文件系统不区分大小写，
  `__PyCache__/plugin.cpython-312.PYC` 照样会被 importlib 打开，按字符串精确
  比较会漏过去。插件目录本身是链接时一律拒绝，避免清理和哈希以链接目标为准

### 变更

- CI 的 macOS 任务只在打 tag 时跑：免费 macOS runner 经常抢不到（`The job was
  not acquired by Runner of type hosted`），每次 push 都白留一个红叉；测试与
  打包在 tag 上仍然覆盖 macOS，平时只跑 Windows / Linux

## [1.1.0-beta.7] — 2026-12-04

转换不再依赖外部程序：Filee 的日常格式用一个 Python 引擎重写了；转换页补上
「删除已添加文件」和「历史记录」；安装包会先读本机版本，再就地覆盖升级。
另外修掉了「今天」页把「当天没课」显示成「课表还没同步」的老毛病。

同日重发（版本号不变，资产已替换）：作业详情补上 Canvas 的两个可用日期；
校内 Canvas 解析到内网地址时作业交不上去；设置页按「悬浮球 / 主窗口 / 语言」重排。

### 新增

- **内置 Python 转换引擎**（`wsdock/convert/native.py`）：图片互转、图片/文档
  转 PDF、PDF 转图片、文本与 Office 文档转 PDF，全部在本进程里完成，不下载
  任何东西、不弹子进程。覆盖范围：png/jpg/webp/bmp/gif/tif/ico、pdf、
  txt/md/html/csv、docx/xlsx/pptx
- **最小 OOXML 读写**（`wsdock/convert/ooxml.py`）：只拆 `word/document.xml`、
  `xl/worksheets/*.xml`、`ppt/slides/*.xml` 和它们的 rels；写 `.docx` / `.xlsx`
  时只生成打开所必需的部件。读之前先卡部件数量与单部件大小，压缩炸弹在这里
  不成立
- **引擎路由**（`wsdock/convert/engine.py`）：手动指定了 Filee 就全走 Filee；
  否则内置引擎优先，只有它做不了的格式（音视频、复杂版式）才回退到 Filee，
  两个都没有时给出「需要 Filee」的明确提示，而不是假装成功
- **转换页删除**：每个排队文件右侧一个 ×，只移出列表、不删原文件；顶部新增
  「清空列表」，清空前会说明这一点
- **转换历史**：完成/失败各记一条（文件名、目标格式、时间、输出路径、所用
  引擎），支持单条删除与清空；记录存在 `convert_history.json`，删记录不会删
  输出文件，点记录可直接打开输出目录
- **作业可用日期**：`Assignment` 新增 `available_at`（Canvas `unlock_at`，开放）
  与 `available_until`（`lock_at`，可提交至）。列表与详情接口都解析，详情里
  各占一行、按本地时区显示；「可提交至」与截止时间相差不到一分钟时不重复显示

### 变更

- 「文件转换」插件不再声明 `[[requires]] filee`：安装插件不再顺带下载 300 MB
  的 .NET 运行时；已经装了 Filee 的机器仍会被自动识别并作为补充
- 打包裁剪保留 `Qt6Pdf`（约 3 MB）：PDF→图片、PDF→DOCX 靠它渲染和取字
- 界面去掉说明性文案：转换页不再常驻「内置引擎 · pyfilee 1.0.0」这类副标题，
  文件区去掉「× 只移出列表」的提示，历史空状态只留一行标题；插件卡只显示
  名字、版本与动作，不再铺 `description`。引擎名仍能在转换历史的每条记录里看到
- **设置页重排**：删掉「形象」段，形象选择并入「常规」；常规里只有一张「外观」
  卡，上半是悬浮球（形象、大小、柔光、状态点、角标内容、层级、显示与否），
  下半是主窗口（字号、主题），同类相邻；「语言」单独成一张卡（跟随系统 /
  中文 / English）。导入形象失败改为弹窗提示，不再写到看不见的账号页

### 修复

- 「今天」页把「今天没课」说成「课表还没同步」：现在按真实状态分成三种——
  没登录、登录失效（含具体原因）、今天确实没课。同步成功但当天无课时显示
  「今天没有课」，课表页的空白周也不再说「本周没有安排」
- 「下一节」只看今天和明天：周五傍晚会显示「课表里没有明天的安排」，而真正的
  下一节课在下周一。现在本周没有更晚的课时，会多问一次未来七天，卡片直接写
  「周一 08:00」；这次查询有半小时缓存，失败也不影响整轮刷新
- 这一轮没拉到课表、显示的是上一轮数据时，明确标注「显示的是上次同步的课表」
- PDF 转 DOCX 遇到扫描件（没有文字层）时给出「可能是扫描件」的说明，不再
  产出一个空文档
- 输出同名文件时统一加 ` (1)`、` (2)` 序号，任何路径都不会覆盖已有文件
- **校内 Canvas 的作业交不上去**：旧代码对所有上传地址都要求「解析到公网」，
  而 `canvas.westlake.edu.cn` 解析到 10.x，于是报「下载地址指向非公网地址」
  直接拒绝。现在同源上传走带会话 cookie + CSRF 的通道（Canvas 本地存储需要
  这两样才会把附件标记为可用），跨域（对象存储）仍走无凭据通道并做公网校验；
  401 按来源区分「登录失效」与「对象存储拒绝」
- **上传响应里的地址能把令牌带出去**：`_request()` 原来只对 `http` 开头的字符串
  判同源，分页 `Link: <@evil.example/...>` 会被拼成 `https://canvas.edu@evil.example`，
  PAT 随请求发往外部主机。现在统一 `urljoin` 后再判同源，同源判断改用与 requests
  一致的 urllib3 解析器（userinfo、反斜杠、伪装域名都判为不同源），上传回调的
  `Location` 也改走 `urljoin`
- 作业详情的时间按 UTC 显示（Canvas 给的就是 UTC），改为本地时区

## [1.1.0-beta.6] — 2026-12-04

登录续期与窗口层级修正：AMS 的会话不再靠隐藏浏览器去续，而是在 HTTP 层用
统一身份认证的票据直接换新；气泡与提示的层级也补齐了置顶层切换后的同步。

### 新增

- **AMS 会话静默续期**（`wsdock/sso.py`）：从已存的 IAM 会话拿 CAS 票据，
  在 `/sso/login` 上换一份新的 AMS `SESSION`，再回写加密会话。整条链是纯 HTTP，
  实测 0.34 秒，不弹窗、不需要重新输密码；换票时下发的 `rememberMe` 一并保存
- 续期成功后顺带刷新 `rememberMe`，会话失效后的第一次刷新就能自愈，不必等用户
  发现课表是空的
- 设置 → 账号页的三个站点入口与续期共用同一份主机白名单

### 变更

- 启动时不再为「AMS 会话没落盘」拉起不可见的登录窗：先走 HTTP 续期，只有 IAM
  也一起失效时才提示用户重新登录
- 拒绝跨域跳转时只记录 `scheme://host/path`，不再把 query 写进日志
- 日志脱敏规则补上 URL 里的 `ticket=` 与裸 CAS 票根 `ST-…`

### 修复

- **每次启动都要重新登录 AMS**：隐藏登录窗会停在 IAM 的 `authenticate` 页——
  AMS 前端那层换票端点（`/portal-service/jwt/cas/login`）对未认证请求返回空 200，
  QWebEngine 里又不会执行自动提交表单，于是永远等不到新会话。改为走
  `https://ams.westlake.edu.cn/sso/login?ticket=…` 这条标准 CAS 回调
- **悬浮球气泡被其它窗口压住**：置顶层 / 普通窗口层 / 贴桌面切换后，气泡与提示
  没有跟着重新设置原生窗口层级，而 `WindowStaysOnTopHint` 只在建窗那一刻生效
- `_collect_ams` 首轮失败、次轮成功时 `err` 没有清空，课表已经拿到却仍显示
  「登录已失效」（所有「失败一次后重试成功」的路径都会中招）

## [1.1.0-beta.5] — 2026-12-04

插件依赖运行时：插件可以声明自己需要的外部工具，插件中心点「＋」之后自动
下载、校验、解压、探测并落地，不需要用户自己找目录放。

### 新增

- **插件依赖声明**（`manifest.toml` 的 `[[requires]]`）：名字、版本、来源、
  摘要与 `exclude` 选包规则；宿主按声明准备运行时
- **自动准备**（`wsdock/hub/runtime.py`）：解析 → 下载 → SHA-256 校验 →
  安全解压 → 探测版本 → 原子落地 → 写 `installed.json`；界面是带进度与取消的
  模态对话框（QThread + 取消），单个依赖失败不影响已装好的插件
- 转换页找不到 Filee 时只保留「获取」与「选择」，并给一次性「重新准备」入口

### 变更

- 供应链收紧：只走 https 并逐跳校验重定向（`github.com` / `githubusercontent.com`
  白名单，其它来源走 `net.require_public_host`）；`checksums` 与 `sha256`
  都没有时直接失败，不降级为「先下载再说」
- 解压按敌意输入处理：拒绝 `..`、绝对路径、盘符、冒号（NTFS 备用流）、Windows
  保留名与符号链接；条目数 20k、解压 3 GB、下载 600 MB 为上限
- 运行时目录按插件 id 全局共享，`installed.json` 记录声明者（`owner`），
  别的插件想覆盖仍在使用的目录会被拒绝
- `installed.json` 的 `source` 去掉签名查询串，避免把临时凭据抄进用户目录

### 修复

- GitHub API 匿名限额（60 次/小时，共享出口 IP 常年 403）：回落到
  `releases/latest` 的 302 与 `expanded_assets` 正则抓取，两个端点都不吃限额
- 准备线程的窗口关闭事件改走取消路径，避免「关掉窗口、线程继续跑、还能再开一个」
- 进度对话框在取消后仍可能收到 `settled`，重复收尾会二次 `deleteLater`

## [1.1.0-beta.4] — 2026-12-04

插件可扩展性版本：插件中心能装用户自己打包的插件，内置「文件转换」插件
可以直接下发给用户，账号页补上三个常用站点入口。

### 新增

- **导入自定义插件包**：插件中心新增「导入…」，接受 `.zip`。按「压缩包是敌意
  输入」处理——绝对路径 / 盘符 / `..` / 反斜杠 / 冒号（NTFS 备用流）/ NUL /
  符号链接 / 加密条目一律拒绝，解压总量、压缩包体积、条目数、目录深度均有上限，
  每条路径 `resolve()` 后确认仍在暂存目录内；先解到 `plugins/` 之外的暂存目录，
  用户在权限确认框点「导入」之后才 rename 落地，与随包安装共用同一套完整性登记
- **文件转换插件（`vesper.convert`）**：随包目录里可直接安装。宿主实现整张页面
  （文件队列、目标格式、输出目录、进度、取消），插件只声明「有哪些目标格式」。
  转换走独立进程 `filee-cli.exe`：参数列表、无 shell、Windows 作业对象限内存并
  关句柄即杀整棵树、超时与取消都终止进程树、输出路径必须落在用户选定目录内
- **任务栏/侧栏新增「文件转换」页**：可多次添加文件、批量转换、逐个显示状态、
  随时停止；输出目录与上次选择的格式会记住
- **设置-账号新增 Canvas / AMS / 统一身份认证三个入口**：只保留标题与「打开」，
  不再需要一个「常用入口」插件

### 变更

- 移除 `vesper.links`（常用入口）插件，它的三个入口改为设置页里的三行
- 视图类型新增 `convert`：插件声明目标格式表，界面由宿主提供
- 动作按钮补上 `:disabled` 样式：以前禁用状态和可用状态长得一样

### 修复

- 转换进程探测超时后可能永久阻塞界面（`subprocess.run` 超时后仍会无超时地
  等管道 EOF）
- 探测失败、杀进程失败、完整性登记失败等路径补日志：生产日志级别是 INFO，
  原先写在 DEBUG 上的诊断信息等于没有
- 插件加载失败不再显示成「这个插件没有界面」，改为显示具体错误；被停用的插件
  单独提示
- 导入确认框与各类警告改成纯文本渲染：清单里的名字是未受信内容，按富文本渲染
  会被 `<img>` 一类标签利用

## [1.1.0-beta.3] — 2026-12-03

安全修复版本：把插件权限边界、Cookie 隔离、OIDC 请求控制、下载安全与
完整性校验从「设计承诺」补成「实现约束」。

### 修复

- **插件 API 不再暴露宿主内部对象**：删除 `HostAPI.broker` / `HostAPI.gate`。
  以前插件可以直接 `api.broker.session_for()` 拿登录 Cookie、`api.gate.confirm()`
  绕过用户确认；现在只能走 `get()` / `session_for()` / `oidc_request()` / `propose()`
- **写操作票面与执行单分离**：`ActionTicket` 改为不可变、不含执行回调，默认 120 秒
  过期；真正的回调留在宿主 `ActionGate` 内部。插件改票面不再影响实际执行内容
- **补上写操作确认界面**：宿主弹出确认框，确认/取消都只由宿主调用；审计写入失败时
  拒绝执行（失败关闭）
- **公共后缀不能作为授权域**：`auth = ["cn"]` / `["edu.cn"]` 在清单解析期即被拒绝，
  运行期也兜底；新增 `=host` 精确匹配写法，清单不再接受 IP 字面量
- **旧版 Cookie 绑定来源域**：Canvas / AMS 的旧 `name -> value` 快照分别绑定到
  `canvas.westlake.edu.cn` / `ams.westlake.edu.cn`，不再产生能发往任意主机的 cookie
- **OIDC 插件请求只开放 GET**：POST 需要宿主逐路径登记，插件侧一律拒绝；写操作必须
  走 `propose()`
- **端口与重定向收紧**：插件网络、基础 URL、认证请求只允许 443；重定向必须保持
  同源（scheme + host + port），拒绝 userinfo
- **基础 URL 只认精确主机**：`settings.json` 里的 Canvas / AMS 地址不再接受
  `*.westlake.edu.cn` 任意子域或 8443 等非标准端口
- **附件下载加固**：逐跳校验目标为 https + 443 + 公网地址，拒绝回环/私网/链路本地/
  云元数据地址；按附件元数据或全局上限（512 MiB）限制下载量，失败删除半截文件；
  上传地址同样做公网校验
- **Canvas 写请求不再自动重试**：GET/HEAD/OPTIONS 保留重试；POST/PUT/PATCH/DELETE
  遇到 5xx 或网络异常直接返回/抛出。提交作业失败时先回查 Canvas 提交状态，
  已提交就按成功处理，避免重复提交
- **插件完整性覆盖字节码**：加载前清理 `__pycache__` / `*.pyc`，加载期间禁止写字节码，
  目录里残留 `.pyc` 时 `verify()` 直接判失败
- **响应体流式读取**：插件 HTTP 响应最多读 2 MB，读满即停，不再先 `resp.text`
  把整包响应吞进内存
- **登录窗子框架限制在校内域**：不再允许校外 iframe 嵌入登录页；`data:` / `blob:`
  导航一并拒绝
- **明文主密钥显式告警**：Linux 无 Secret Service 时，启动日志明确提示
  `key.plain` 只提供 0600 文件权限，不能防同一账户下的恶意程序；会话 cookie /
  AMS 令牌退到 `.plain` 时也会逐次告警

### 修复（同一轮审查的第二遍）

第一版修完之后用五个审查角色（安全 / Python / 静默失败 / 代码质量 / 测试有效性）
重做了一遍，又找出这些：

- **权限快照不可再改**：`api.manifest = parse({...})` 此前一行就能给自己扩权，
  现在 `manifest` 是只读属性，权限在构造时冻结成元组，构造后赋值一律拒绝
- **`dir()` 里不再有宿主对象**：`_HostAPI__broker` / `_HostAPI__gate` 曾被反射
  拿到，能直接调 `gate.confirm()` 跳过用户确认；改为注入窄能力闭包
- **会话钉死在请求主机**：`PluginSession` 的授权范围从可写属性移进闭包，
  `session_for()` 只对调用时那个主机有效
- **插件请求也做地址校验**：白名单只约束域名，不约束它解析到哪儿。域名指到
  内网（`10.0.0.5` / `::1` / 云元数据地址）现在会被拒绝；Canvas 与插件 API
  共用同一份实现（`wsdock/net.py`）
- **公共后缀判定补形状规则**：`com.pl` / `ac.jp` / `co.il` 此前全漏，等于把整片
  域名授权出去；`firma.pl` 这类真实机构域名不受影响
- **主密钥读不出来时不再重建**：以前一次瞬时 DPAPI 失败就会生成新密钥并覆盖，
  让已有设置、Cookie、审计永久解不开
- **钥匙串写失败不再降级明文**：写入失败直接上抛，不写 `key.plain`、
  不删旧密文；只有「本机确实没有凭据服务」才允许 0600 明文
- **提交回查不会再把上一次当本次**：只认 `started` 之后、且 attachments 覆盖
  本次上传 file_id 的提交
- **单门课拉取失败不再静默吞掉**：记 warning 并汇总到 `last_errors`，
  首页不会无声少报作业
- **插件启用状态写盘失败会回滚**：界面提示「这次改动没有生效」，不再假装成功
- **完整性记录写失败会回滚安装**：`record()` 不再恒定返回 True，
  否则装完报成功但永远加载不了，错误文案还会诬告「被篡改」
- **认证通道隔离代理与 netrc**：OIDC 改用 `trust_env=False` 的独立会话，
  企业代理和 `~/.netrc` 都拿不到 `client_secret` 与 refresh token
- **OIDC 令牌按 provider 分开存**：多个后端共用一份存储时不再互相覆盖
- **文件落盘权限创建即生效**：临时文件用 `os.open(..., 0o600)` 创建，
  不再有「已写好、权限还没收紧」的窗口；`security` 与 `vault` 的两套原子写合成一份
- **新增回归测试并做变异验证**：审计指出有 6 处安全闸门「删掉后测试仍全绿」，
  本轮补齐的用例都验证过「删掉被测防护必须变红」
- **cookie 分发补上域绑定回归**：`CookieAuth.session()` 的 `allows(host)` 过滤
  此前删掉仍全绿——落盘 `cookie_map` 里未登记域的 cookie 会进插件会话
- **CSRF 用例不再真联网**：原补丁打在 `session.get` 上，而 `_ensure_csrf()` 走
  `session.request`，每次真连 canvas 并等完三次重试退避（约 4.5 s）；现在毫秒级，
  且区分「页面 meta 优先」与「拿不到页面回退 cookie」两条路径
- **测试不再写用户真实数据目录**：`Shell` 启动会初始化
  `%LOCALAPPDATA%\VesperBoard`，此前跑一次 `test_shell.py` 就覆盖真实的
  `cookies.bin` / `canvas_session.bin`；现在各平台基准目录全部指向临时目录
- **`Settings.load()` 校验磁盘值的类型**：`settings.json` 同账户可写，
  `"poll_minutes": "abc"` 之前会让定时器在 UI 线程崩掉；现在逐字段收敛，
  非法值回退默认值，合法值原样保留
- **校内主机名只留一份**：设置白名单、`CookieAuth` 授权域、旧版 cookie 归属
  三处硬编码合并到 `wsdock/campus.py`，新增服务不会只改一处
- **插件数据目录单一入口**：审计 / 启用状态 / 完整性 / 插件存储四处各自拼
  `data_dir() / "hub"`，改为统一走 `paths.hub_dir()`
- **附件 id 去重从平方级改为线性**：两万个链接从约 1.0 s 降到 5 ms，
  2 MB 的作业描述不会再卡住 UI 线程
- **预发布版之间的更新提示不再失效**：`_version_tuple()` 此前只抽数字，
  `1.1.0-beta.3` / `1.1.0-beta.4` / `1.1.0` 全解析成 `(1, 1, 0)`，
  于是 beta 用户既升不到下一个 beta，也升不到正式版；现在按 SemVer
  比较（预发布排在正式版之前，`beta.10 > beta.9`）

### 工程

- **版本号统一为 `1.1.0-beta.3`**：`version.json`、`wsdock/version.py`、
  两个 README、`CHANGELOG`、`docs/security-audit.md`、Inno Setup / NSIS /
  PyInstaller 三个打包脚本、`build_deb.sh`、`wsl_pack_linux.sh` 全部对齐；
  macOS 的 `CFBundleVersion` 仍取点分数字（Apple 只接受数字段），
  完整版本写在 `CFBundleShortVersionString`，且由 `version.json` 派生
- 依赖升级：PySide6 6.12.1、cryptography 51.0.0
- 新增 `requirements.lock`：运行时依赖的完整传递闭包 + SHA-256，CI 用
  `--require-hashes` 安装
- CI 在 push 到 main / PR 时运行，测试矩阵覆盖 Ubuntu、Windows、macOS
- GitHub Actions 固定到提交 SHA

## [1.0.2] — 2026-11-25

### 变更

- **本机数据全加密**：`settings.json`、`archived.json`、`reminders.json` 和 `dock.log`
  改用 **AES-256-GCM** 封装后再写盘，主密钥 32 字节随机数，由 Windows DPAPI
  （macOS 钥匙串 / Linux secret-tool）保管；文件被拷走或改名都解不开
- 登录窗的 Chromium 页面缓存改成内存缓存，启动与退出时清空 `web-profile/`、
  `web-cache/` 和 `%APPDATA%` 下的 QtWebEngine 目录
- 改名前的 `WestlakeDock` 残留目录在新目录已存在时于启动时清理，不再留第二份凭据与旧日志

### 新增

- 设置 → 高级 → 「导出诊断日志（明文）」：日志平时是密文，排障时才解出一份

## [1.0.2] — 2026-11-23

院徽版本：形象里加入四个书院的院徽球，并让应用能自己检查更新。

### 新增

- **院徽球**：Alpha / Beta / Gamma / Delta 四个书院各一个，直接用院徽本身的形状
  （四叶草 / 六边形 / 圆盘），背景透明，浅色桌面和深色桌面上都不带白边
- **检查更新**：设置 → 常规 里有「检查更新」，读仓库根目录的 `version.json` 取最新版本号；
  国内网络下依次回落到 jsDelivr 镜像、GitHub `releases/latest` 的跳转与 release atom，
  API 只做最后兜底

### 修复

- 检查更新此前只打 `api.github.com`，被 403 / 限流时就报「检查失败，请稍后再试」
- 设置页作者页的徽标绘制用了未导入的 `QPen`，会抛 `NameError`

### 说明

- 本版本的「形象」只到四个院徽球。书院拟人形象和其余换装仍在重绘，留在本地备份里，
  不随这一版发布

## [1.1.0] — 计划中

把 1.0.0 里因为版权原因收起来的形象，和安卓端一起放进这个版本。

### 新增

- 四个书院角色 α / β / γ / δ：idle + hover 已实装，其余五种状态（同步中 / 上课 /
  紧急 / 完成 / 出错）缺图时回落到 idle
- 可导入的默认形象包：`packs/小西·水手裙`、`packs/小贝塔`（1.0.0 安装包里不带）
- 安卓客户端 `Coding/Vesper_Board_Android`：Kotlin + Compose，WebView 登录，
  登录页有「取消 / 完成」两条出路，完成后读 cookie 交给原生层

### 变更

- 形象清单拆成两套：1.0.0 只发布图标球与默认小西，其余进本版本

## [1.0.0] — 2026-11-21

第一个对外版本。

### 新增

- 悬浮球：数字是未交作业数，6 小时内或已逾期变红；悬停向左滑出「上课中 / 下一节 / 下一件」；
  拖动后自动吸附屏幕边缘并记住位置；右键菜单可切换置顶层 / 普通窗口层 / 贴桌面
- 作业面板：按逾期 / 今天 / 明天 / 未来 7 天 / 更晚分组，重名课程自动合并，
  「仅提醒」类作业折叠在底部且不计入数字
- 提交：选多个文件 → 确认 → Canvas 三步上传；已交的收进「已提交 · N」，按钮变成「新提交」
- 详情页：作业正文、附件、课程文件，可直接打开或下载到 `~/Downloads/VesperBoard/`
- 归档：免修 / 换课 / 助教批改的作业右键收进「已归档 · N」，可恢复
- 课表：今天 + 本周七天，教室名清洗成 `E13-207` 这种；正在上的课标「进行中」
- 成绩、消息（Canvas 公告 + AMS 通知，侧栏红点）、开课前与 DDL 前提醒、勿扰时段
- 每日早报、待交角标、专注 25 分钟、导出 `.ics`、中英双语、开机自启、托盘菜单
- 形象页：卡片式切换，64–128 px 可调；支持导入自定义形象（`docs/custom-skin.md`）
- 角色说话：状态短句用气泡显示在人物头顶，45 秒内不重复，打开面板时自动收起
- 主题：跟随系统 / 浅色 / 深色三档，切换即时重建面板；光晕与右上角标点默认关闭
- 面板头部：应用名、按时段变化的问候语、Canvas 用户名
- 设置页：常规 / 形象 / 账号 / 高级四组，作者页保留项目仓库与 star 入口

### 变更

- 应用改名为 **Vesper Board（晚星看板）**；数据目录 `WestlakeDock` → `VesperBoard`，
  首次启动把旧目录整体搬过来（复制成功后才删旧的），DPAPI 熵不变，旧令牌无需重新输入
- 形象清单收敛为两套：图标球（晚星看板）+ 默认小西
- `requirements.txt` 固定版本；CI 增加 `test` job，构建前必须通过 `pytest`
- README 隐私段落按实际行为重写（提交功能会把文件交给 Canvas）
- 登录窗改为置顶并在显示时提到最前，不再被置顶的面板/悬浮球挡住；
- 主动登录从干净状态开始（清 cookie 与缓存）：修复旧会话导致 canvas↔iam
  反复重定向、登录页一直白屏；静默续期仍注入旧 cookie
- 紧急状态只统计清单里显示的项目：折叠进「更早」的逾期旧作业不再触发紧张表情
- 提醒时间对话框与设置页的警告框也改为置顶显示，不再被面板压住静默续期用的隐藏窗不抢焦点

### 打包

- Windows onedir（446 MB，zip 179 MB）与 NSIS / Inno 安装脚本
- Linux onedir（574 MB，zip 215 MB）与 `.deb`，在 WSL 里用 `scripts/wsl_build_linux.sh` 交叉构建
- macOS `.app` 只能走 GitHub Actions（`.github/workflows/build-desktop.yml`），本机无法产出
- PyInstaller 后处理裁掉 devtools pak、多余翻译与 `qtwebengine_locales`，
  并把 `assets/pet` 收窄到 `mascot`（`WESPER_SHIP_ALL_SKINS=1` 可放开）

### 安全

- 令牌用 Windows DPAPI 加密存本机，`.bin` 与 `web-profile` 都不进仓库、不进安装包
- 凭据不外发：上传/下载落到对象存储时走不带 `Authorization`、不带 cookie 的
  `TransferSession`；上传后的 `Location` 回调必须是 Canvas 自己的域名，跨来源绝对 URL
  直接拒绝；cookie 注入绑定到服务自己的主机；发请求前丢弃所有没有域名的 cookie
- 登录窗的域名判定改后缀匹配（原来的子串匹配会把 `westlake.edu.cn.evil.com`
  当成校内域）；会话校验改用绑定域名的连接且不跟随重定向
- 卸载前先结束常驻实例，避免文件占用与「删完数据目录又被写回来」
- 数据目录迁移失败时继续用旧目录、下次重试，不再建空目录把重试堵死；
  单实例检查提前到任何数据目录操作之前
- Windows 卸载脚本统一到 `VesperBoard`，选择删除数据时同时清理
  `%LOCALAPPDATA%\VesperBoard` 与改名前的 `WestlakeDock`
- 日志改轮转（1 MB × 2）；设置 / 归档 / 提醒改原子写；下载文件名按 Windows 规则清洗
- 下载与上传一样强制 https；POSIX 数据目录收紧到 0700；原子写临时文件带 pid 且
  `O_EXCL` 打开；导入形象不解引用符号链接
- CI 加 `permissions: contents: read`，构建依赖拆到 `requirements-build.txt` 固定版本
- 安卓：关掉 `allowBackup` 与明文流量，登录前清空 WebView cookie，
  `clear()` 连用户名一起清；删掉未使用的权限与 WorkManager 依赖；
  产物改为签名的 release 构建（非 debuggable、无 Compose tooling）
- 回归测试覆盖：上传/下载不带凭据、跨来源拒绝、cookie 域名绑定与无域名丢弃、
  迁移删除旧目录、迁移失败回退、域名后缀判定、文件名清洗、base URL 白名单
- DeepSec `shield scan --layer all --no-remote-l3`：源码 0 findings，产物 0 findings
- 遗留的一处 SSRF 提示位于 `tools/paper_gen.py`（开发期出图脚本），该目录不进发行包
