<p align="center">
  <img src="assets/app_icon.png" alt="Vesper Board" width="96">
</p>

<h1 align="center">Vesper Board · 晚星看板</h1>

<p align="center">
  <a href="README_en.md">English</a> ｜
  简体中文
</p>

<p align="center">
  <img alt="Version 1.3.13" src="https://img.shields.io/badge/version-1.3.13-1f6feb">
  <img alt="Windows 10 / 11" src="https://img.shields.io/badge/Windows-10%20%2F%2011-1f6feb">
  <img alt="Linux x64" src="https://img.shields.io/badge/Linux-x64-1f6feb">
  <img alt="macOS (CI)" src="https://img.shields.io/badge/macOS-CI%20build-8b8b8f">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776ab">
  <a href="https://github.com/JiamingShi-JsPhys/vesper-board/releases/latest"><img alt="Download" src="https://img.shields.io/badge/download-1.3.13-2ea44f"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-see%20LICENSE-8b8b8f"></a>
</p>

<p align="center">
  <a href="#功能">功能</a> ｜
  <a href="#安装">安装</a> ｜
  <a href="#第一次使用">第一次使用</a> ｜
  <a href="#日常使用">日常使用</a> ｜
  <a href="#隐私与安全">隐私与安全</a> ｜
  <a href="#常见问题">常见问题</a> ｜
  <a href="#参与开发">参与开发</a> ｜
  <a href="#作者与共同作者">作者</a> ｜
  <a href="#许可证与声明">许可证</a> ｜
  <a href="SECURITY.md">安全策略</a>
</p>

Vesper Board 是桌面上的一颗悬浮球：点开就是**还没交的 Canvas 作业**和**今天的 AMS 课表**，作业可以直接在球里选文件提交。它常驻屏幕边缘，不打扰你，鼠标移上去才滑出一条「上课中 / 下一节 / 下一件」。

它不是企业微信或 i西湖的插件（那套客户端不开放第三方插件接口），而是一个独立的桌面小工具，用 Canvas 的 REST API 和学校统一身份认证拿数据。

> 个人作品，与西湖大学官方无关，未获学校背书或授权。使用前请自行确认符合学校与
> Canvas 的使用规定；Canvas 的访问令牌等同你账号的完整 API 权限，只应留在本机。

<p align="center">
  <img src="assets/screenshot.png" alt="今天：下一节课、待交作业与未读消息" width="760"><br>
  <img src="assets/screenshot-courses.png" alt="课程：按时间对齐的完整周课表" width="374">
  <img src="assets/screenshot-homework.png" alt="作业：左侧列表、右侧详情，附件可直接下载" width="374">
</p>

## 功能

- **作业**：按逾期 / 今天 / 明天 / 未来 7 天 / 更晚分组，可折叠；重名课程自动合并；`submission_types: ["none"]` 的条目收进「仅提醒」，不占待交数。
- **提交**：选多个文件 → 确认 → Canvas 三步上传；交过的收进「已提交 · N」，按钮变成「新提交」（会覆盖旧提交）。
- **详情**：老师给的说明正文、附件、课程文件，都能直接打开或下载到 `~/Downloads/VesperBoard/`；Canvas 给了可用日期时，另起一行标「开放 …」与「可提交至 …」（本地时区）。
- **归档**：免修、换课、助教批改的作业右键收进「已归档」，不再出现在清单和数字里，随时可恢复。
- **课表**：今天 + 本周七天，教室名清洗成 `E13-207` 这种；正在上的课会标「进行中」。
  当天没有课时直接写「今天没有课」，不会跟「还没登录 / 登录失效」混为一谈；本周已经
  没课了，「下一节」会往后看到下周一。
- **成绩与消息**：成绩按课程合并，展开能看到是哪次作业拿的分；Canvas 公告与 AMS 通知合并在一个页签，单条已读，侧栏有红点。
- **提醒**：开课前 N 分钟提醒一次，DDL 前 2 小时提醒，勿扰时段内一律不弹；也可以对单条作业挑具体时间。
- **早报与角标**：每天第一条刷新报今天几节课、几个待交、最近一件是什么；角标可显示待交数量，或「离最近截止还有多久」（`-2h` = 逾期两小时）。
- **形象**：小西七种状态（idle / hover / syncing / class / urgent / done / error），卡片式切换，64–200 px 可调；支持导入自己的形象，格式见 [docs/custom-skin.md](docs/custom-skin.md)。
- **院徽球**：Alpha / Beta / Gamma / Delta 四个书院各一个。
- **主题**：跟随系统 / 浅色 / 深色，切换即时生效；光晕与右上角标点默认关闭。
- **文件处理**：把一串步骤排在一批文件上——改名、按类型归档、删重、打包解压、图片压缩与水印、文档转文本或 Markdown、格式互转都能连着跑。点一个操作就排进队列，设置就地打开；排好的队列可以存成预设，下次翻一页就套回来。可选操作按加进来的文件类型给，步骤可以拖动排序，行右侧直接写明这一步会带来什么变化；跑完可整批撤销，导出的报告跟随界面语言。
- **其它**：专注 25 分钟、导出 `.ics`、中英双语、开机自启、托盘菜单、气泡说话。

## 主窗口

托盘菜单 → **打开看板窗口**（开发时也可以 `python main.py --window` 直接开）。悬浮球还是原来的样子，
主窗口是另一个普通窗口，不跟随球移动。

- **左栏**：今天 / 日程 / 作业 / 消息，下面是「插件」段——只列已经装上的插件，没装就不出现，
  底部是插件中心、设置和账号。
- **今天**：顶部搜索（`Ctrl+K`），下面依次是下一节课、今天的课、要交的。搜索只查内存里的快照，
  不写盘、不发网络请求；没登录时右上角出现「登录 Canvas / 登录 AMS」。
- **日程**：周一到周日七列，今天的列高亮；AMS 课表和自建日程画在同一条时间轴上，
  自建日程是虚线框、右键可以删，右上角「＋ 新建日程」直接加，不联网。
- **作业**：按「今天 / 明天 / 7 天内 / 更晚 / 已交」分组；点开是详情对话框——说明、附件下载、
  在窗口里选文件提交（提交前一定弹一次确认，提交后旧提交会被覆盖）、归档；
  已归档的在列表底部单独一段，点一下恢复。
- **消息**：通知 / 公告 / 成绩 / 邮件四个渠道，带未读点与计数，点一条就标已读（只存 uid，
  加密落盘），可以一键全部已读；邮件只读，回复跳网页版。
- **设置**：常规 / 账号 / 作业 / 高级四段。常规里一张「外观」卡——上半是悬浮球（形象、
  大小、柔光、状态点、角标、层级、显示与否），下半是主窗口（字号、主题）；「语言」单独一张卡。
  高级里「检查更新」发现新版本后会问你要不要装：确认 → 下载 → 校验 → 静默覆盖安装 →
  自动重启，登录状态与设置都保留。
- **插件中心**：分「已安装插件」和「未安装插件」两段。已安装的可以停用/卸载（用户插件连同
  加密缓存一起删）；未安装的来自随包目录，点卡片右边的「＋」直接装，装完就能用，不必联网。
  顶部「检查更新」会重扫随包目录 `wsdock/hub/catalog`，按清单里的 `version` 列出比已装新的
  插件；点「立即更新」原子替换用户目录（失败自动回滚），已加载的插件提示重启后生效。
  怎么写插件见 [docs/hub-plugins.md](docs/hub-plugins.md)，后续还能加哪些插件见 [docs/plugin-roadmap.md](docs/plugin-roadmap.md)。

窗口只读快照：数据走同一套 Canvas / AMS 客户端和同一份加密会话，令牌从不经过窗口。从托盘打开时与悬浮球共用一个轮询线程；`--window` 单独启动时自己起一个。

## 数据从哪来

| 功能 | 数据来源 | 方式 |
|---|---|---|
| 待交作业 | Canvas `api/v1/courses` + `assignments` | 官方 REST API，按提交状态过滤 |
| 球里快速提交 | Canvas 文件上传三步接口 | 选文件 → 确认 → 上传 → 提交 |
| 当天课表 | AMS `portal-service/api/v1/schedule/get-calendars` | 复用统一身份认证后的会话 cookie |
| 成绩 / 公告 | Canvas 成绩与 `announcements` | 官方 REST API |
| AMS 通知 | AMS 通知接口 | 与会话 cookie 同一来源 |

## 安装

需要 **Windows 10 / 11**，或者 64 位 Linux 桌面；macOS 提供 Apple 芯片的未签名包（CI 构建），Intel Mac 可从源码运行。

### Windows

- **安装包**：运行 [`VesperBoard-1.3.13-setup.exe`](https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/v1.3.13/VesperBoard-1.3.13-setup.exe)。默认装到 `%LOCALAPPDATA%\Programs\VesperBoard`，不需要管理员权限；会创建桌面与开始菜单快捷方式。
  安装程序会先读注册表里已安装的版本：**装过旧版就直接覆盖安装到原来的目录**（登录状态、设置与转换历史都在 `%LOCALAPPDATA%\VesperBoard`，不受影响），
  安装位置可以在向导里自由改到其它磁盘。同一个版本再跑一次则按「修复」处理。
  安装包没有代码签名，SmartScreen 可能提示「Windows 已保护你的电脑」，点「更多信息」→「仍要运行」。
- **免安装**：解压 [`VesperBoard-1.3.13-win-x64.zip`](https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/v1.3.13/VesperBoard-1.3.13-win-x64.zip)，进入 `VesperBoard` 文件夹运行 `VesperBoard.exe`。
- **静默安装**：`VesperBoard-1.3.13-setup.exe /S`（默认沿用上次目录并保留数据）；
  指定目录用 `/S /D=D:\Apps\VesperBoard`，`/D` 必须是最后一个参数、路径不加引号。

### Linux

- 解压 `VesperBoard-1.3.13-linux-x86_64.zip`，运行 `VesperBoard/VesperBoard`。
  zip 里保留了符号链接，请用会保留链接的 `unzip`、`bsdtar` 或文件管理器解压；
  用 Python 的 `zipfile` 解压会把链接写成文本文件，程序起不来。
- 或者安装 `.deb`（由 `packaging/build_deb.sh` 生成）。

### macOS

从 Release 下载 `VesperBoard-v1.3.13-macOS-arm64.zip`（Apple 芯片；由 CI 在 macOS runner 上构建）。

- 这是**未签名、未公证**的 `.app`：解压后首次打开会被 Gatekeeper 拦下，
  右键 →「打开」→「打开」，或执行 `xattr -dr com.apple.quarantine "Vesper Board.app"`。
- Intel Mac 目前没有预编译包，可从源码运行（`python main.py`），或自己用仓库的
  `.github/workflows/build-desktop.yml` 在 Intel runner 上构建。

### 从源码运行

```powershell
python -m pip install -r requirements.txt
python main.py
```

需要 Python 3.12。Linux 还要有 X11、`libxkbcommon`、`libnss3` 等常规 Qt 依赖。

## 第一次使用

1. 启动后，悬浮球出现在屏幕右侧（位置会记住）。
2. 左键点球打开面板 → 侧栏「设置」→「账号」。
3. 点「登录」，用学校统一身份认证在**应用内窗口**里登录一次。密码只输在学校自己的页面上，程序只保存登录后的会话 cookie，并用系统凭据保护（Windows DPAPI / macOS 钥匙串 / Linux secret-tool）。
4. 登录成功后会自动带出 Canvas 与 AMS 两个会话；面板底部会显示「Canvas 已连接 · 课表 已连接」。

也可以在「账号」页手工粘贴 Canvas 个人访问令牌（旧方式），但登录窗是推荐路径。
令牌等同于账号的完整 API 权限，只应留在本机。

## 日常使用

- **悬停球**：向左滑出「上课中 / 下一节 / 下一件」。
- **左键点球**：展开 / 收起面板。
- **拖动球**：放到任意位置，松手自动吸附屏幕边缘。
- **右键球**：菜单（打开面板 / 立即刷新 / 设置 / 置顶显示 · 普通窗口层 · 贴桌面 / 退出）。
- **作业行**：点「提交」选文件 → 确认后上传；点行本身打开详情；右键可归档或设提醒。
- **课表行**：显示时间、课程、教室、老师；正在上的课高亮。
- **文件处理**：加文件 → 排步骤 → 执行。队列栏顶部可以存 / 翻 / 删预设（第 1 页永远是你自己的队列）。文件行右侧的 × 只把文件移出列表，原文件不动；会改动原文件的步骤在行内标一个「改」字，执行前再逐条确认，跑完能在「最近执行」里整批撤销，也可以只删掉那条记录。只处理一个文件时不再按类型建子目录，直接放进「输出到」。
- **Esc**：收起面板。
- 托盘图标有同样的菜单。

## 隐私与安全

- 不保存密码，不碰企业微信 / i西湖的数据库，**没有遥测，不向开发者回传任何数据**。
- 带凭据的请求只发往 `canvas.westlake.edu.cn` 与 `ams.westlake.edu.cn`。
  上传/下载落到对象存储时改用不带 `Authorization`、不带 cookie 的独立连接；
  Canvas 返回的跨来源回调一律拒绝。
- 只有你点「提交」并在确认框里确认后，选中的文件才会交给 Canvas；Canvas 可能把文件转存到它自己的对象存储。
- **本机数据全加密**：设置、归档、提醒和日志都用 **AES-256-GCM** 加密后再写盘，主密钥由 Windows DPAPI（macOS 钥匙串 / Linux secret-tool）封装——把文件拷到别的机器上解不开。日志要看明文，用「设置 → 高级 → 导出诊断日志」。
- 令牌与会话用 **Windows DPAPI** 加密存本机（`%LOCALAPPDATA%\VesperBoard\*.bin`）；
  macOS 用钥匙串，Linux 用 `secret-tool`，没有 `secret-tool` 时降级为 0600 的 `.plain` 文件。
- 内嵌浏览器（QtWebEngine）使用内存 cookie，不落盘；启动时会清理旧版本留下的明文 cookie 库。
  但 Chromium 自己的 profile 里仍可能有缓存与站点数据，介意的话可删除 `web-profile/` 与 `web-cache/`。
- 卸载时选择「同时删除本机数据」，会清掉 `%LOCALAPPDATA%\VesperBoard` 与改名前的 `%LOCALAPPDATA%\WestlakeDock`。
- 令牌权限范围：Canvas 个人访问令牌不分权限，等同于账号的完整 API 权限。别把它复制到网盘、聊天或截图里。
- **更新包要过两道**：安装包的 sha256 必须同时对上 GitHub API 和发布时用离线私钥签的
  `SHA256SUMS.txt.sig`（Ed25519，公钥内置在程序里）；签名缺失、验不过、两个来源不一致，
  都不会开始下载或执行，只给一个「打开发布页」。地址还绑定到具体版本标签——旧发布里
  那个同名安装包连同它当年真签过的清单是自洽的，钉不住就会被「升级」回旧版本。更新
  请求不读系统代理与自定义 CA，重定向逐跳校验并只认 443——否则「校验通过」证明不了
  任何事。
- 安装包目前**没有** Windows 代码签名证书（Authenticode），系统不会显示发布者；
  介意的话请从发布页手动下载并核对 `SHA256SUMS.txt`。
- 详细审计记录见 [docs/security-audit.md](docs/security-audit.md)，漏洞报告流程见 [SECURITY.md](SECURITY.md)。

## 常见问题

**球变灰了** —— Canvas 连不上：检查校园网 / VPN，或令牌是否过期（设置 → 账号 → 测试）。

**作业列表是空的** —— Canvas 只返回「已选课且已发布」的作业；没截止时间的会排在最后。

**提交失败** —— 只有 `submission_types` 含 `online_upload` 的作业能在球里交；其他类型会显示「打开」，跳转到 Canvas 网页提交。

**AMS 一直失败** —— 先确认浏览器里能打开课表页，再在设置里点「登录」重新走一遍统一身份认证。

**自动更新失败** —— 更新请求不读系统代理（公司代理、抓包工具、自定义根证书都会被绕开），
必须能直连 `github.com` 与 `raw.githubusercontent.com`。失败时页面会给「打开发布页」，
从浏览器下载安装包手动升级即可，效果一样。

## 参与开发

```powershell
python -m pip install -r requirements.txt -r requirements-build.txt
python main.py                     # 运行
python -m pytest tests -q          # 离线单测，不联网
python packaging/make_icon.py      # 由 assets/app_icon.png 生成 build/icon.ico / png
```

打包（详见 [packaging/README.md](packaging/README.md)）：

```powershell
python -m PyInstaller packaging/WestlakeDock.spec --noconfirm --clean --distpath dist --workpath build/pyinstaller
```

Linux 包可在 WSL 里用 `scripts/wsl_build_linux.sh` + `scripts/wsl_pack_linux.sh` 交叉构建。

```
Vesper_Board/
├─ main.py              入口：悬浮球、面板、托盘、气泡
├─ wsdock/              数据层与界面（canvas / ams / worker / ui / theme）
├─ assets/              运行时素材：形象、图标
├─ docs/                设计笔记、导入格式、安全审计
├─ packaging/           PyInstaller spec、安装器脚本
├─ scripts/             WSL 交叉构建辅助
├─ tests/               离线单元测试
└─ licenses/            随安装包分发的许可证全文
```

## 报告问题

**普通缺陷 / 功能建议**：请发到仓库的 [Issues](https://github.com/JiamingShi-JsPhys/vesper-board/issues)。请附上版本号、复现步骤，以及 `dock.log` 里相关的几行。

**安全漏洞（仅限此类）**：请**不要**用公开 Issues。请邮件至 `jiamingshi_git@outlook.com`。

- **标题**：必须以 `report_vesper-board:` 前缀开头，后接简短摘要。
  - 示例：`report_vesper-board: upload sends token to object storage host`
- **正文**：必须包含复现步骤、确切命令行与环境（Windows 版本、Vesper Board 版本）。

提交清晰、可复现的 issue 或 PR 的贡献者，会在下一个版本的发布说明与致谢中列出。

---

## 作者与共同作者

- **Jiaming Shi** · [@JiamingShi-JsPhys](https://github.com/JiamingShi-JsPhys) —— 作者、维护者
- **Octangulus-1130** · [@Octangulus-1130](https://github.com/Octangulus-1130) —— 共同作者：
  AMS 会话静默续期（`wsdock/sso.py`）、悬浮球气泡与提示的窗口层级修正、
  发布前的数据安全复核（自 1.1.0-beta.6 起）

两人共同决定项目方向、审阅代码并对发布内容负责。除共同作者外，提交清晰、
可复现的 issue 或 PR 的同学会在对应版本的发布说明中致谢。

## 致谢

感谢 Qt for Python / PySide6、requests、Python 的维护者，以及所有提交 issue 与 PR 的同学。
共同作者与贡献者名单会随版本更新。

## 商标声明

"Canvas" 是 Instructure, Inc. 的商标；「西湖大学」名称与校徽归学校所有；「小西」等角色形象归其原作者或权利方所有。
本项目是独立的第三方工具，与上述主体没有隶属、赞助或背书关系，仅为说明数据来源与兼容对象而提及这些名称。

## 开源许可

代码目前为「保留所有权利」，详见 [LICENSE](LICENSE)；美术素材不在代码许可范围内。
第三方组件：PySide6 / Qt（LGPL-3.0）、requests（Apache-2.0）、Python（PSF-2.0），
安装目录下的 `licenses/` 附有完整文本，索引见 [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt)。
