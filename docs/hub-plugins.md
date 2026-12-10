# 插件框架（`wsdock/hub`）

Vesper Board 的核心只做五件事：**加载插件、发会话、给加密存储、拦写操作、渲染声明式视图**。
业务一律在插件里——包括 Canvas、课表这些以后从 `wsdock/` 搬进来的模块。

## 目录

```
wsdock/hub/
├─ manifest.py     清单解析与校验
├─ loader.py       发现与加载（内置 + 用户目录）
├─ registry.py     启用状态、视图/命令汇总、取数
├─ api.py          插件能看到的 HostAPI 与权限拦截
├─ auth.py         认证后端：校内 Cookie / OIDC(Keycloak)
├─ store.py        按插件隔离的加密键值存储
├─ catalog.py      随包插件目录的安装/更新
├─ catalog/        所有可选插件源码（<id>/manifest.toml）
└─ actions.py      写操作门 + 加密审计
```

## 随包插件目录

`wsdock/hub/catalog/<id>/` 是仓库里所有可选插件的唯一来源。插件中心「检查更新」
只重扫这个目录，按清单里的 `version` 判断有没有新版本；因此**升级插件必须升
版本号**，否则代码改了也不会被识别。安装和更新都会先把文件复制到
`<数据目录>/.installing/`，成功后才改名进 `plugins/`，并重新登记完整性哈希；
更新失败会回滚旧目录。回滚只用改名、不先删文件：先删新目录再改名失败，新旧
两份会一起丢。更新在两次改名之间被杀时，下次更新会先把 `.installing/<id>.backup`
还原回 `plugins/<id>/` 再继续。已加载的插件不做热替换，页面会提示重启后生效。

这个目录**不要放 `__init__.py`**：同级的 `catalog.py` 是模块，目录一旦成为
常规 Python 包，`from . import catalog` 会优先导入目录而不是模块。

## 一个插件长什么样

```
my_plugin/
├─ manifest.toml
└─ plugin.py        # entry = "plugin"
```

```toml
id = "westlake.library"
name = "图书馆"
version = "1.0.0"
api = 1                  # 宿主 API 主版本，目前只有 1
kind = "inproc"          # inproc（同进程）| process（子进程，P1）
entry = "plugin"         # inproc 且含 "." 时按模块名导入

activation = ["onStartup", "onView:library"]

[permissions]
network = ["catalog.lib.westlake.edu.cn"]   # 只能 GET 这些域（只走 443）
auth    = ["=canvas.westlake.edu.cn", "oidc:iam.example.org"]
write   = ["library.renew"]                  # 白名单写动作码
files   = "none"                             # none | read

[[views]]
id = "library"
title = "图书馆"
icon = "book"
order = 30
kind = "list"            # list | table | cards | timeline | convert

[[commands]]
id = "search"
title = "检索图书"
keys = ["ctrl+shift+l"]
```

## 插件代码约定

```python
api = None

def activate(host_api) -> None:      # 可选，宿主加载时调用一次
    global api
    api = host_api

def read_view(view_id: str) -> dict:  # 每个 view 都要能读
    return {
        "title": "图书馆",
        "kind": "list",
        "search": "搜索课程、笔记或作者…",
        "facets": [
            {"id": "kind", "label": "类型",
             "options": [{"value": "notes", "label": "笔记"}]},
        ],
        "items": [
            {"title": "量子力学", "subtitle": "物理 · 量子力学 · 薛杰特",
             "note": "笔记 · 2 PDF · ★ 3", "badge": "笔记",
             "url": "https://drawer.westlakehive.com/notes/physics/",
             "facets": {"kind": "notes", "subject": "physics",
                        "course": "quantum-mechanics"},
             "search": "Physics Quantum Mechanics JieteXue",
             "detail": {
                 "description": "个人学习笔记。",
                 "fields": [["作者", "薛杰特"], ["仓库", "JieteXue/notes"]],
                 "downloads": [{"label": "PDF v1.0",
                                "url": "https://github.com/JieteXue/notes/releases/download/v1/notes.pdf",
                                "name": "量子力学 - PDF v1.0.pdf"}],
                 "links": [{"label": "在 GitHub 打开",
                            "url": "https://github.com/JieteXue/notes"}],
                 "compile": {"repo": "JieteXue/notes", "name": "量子力学"},
             }},
        ],
        "empty": "没有借阅记录",
        "updated": 1700000000,
    }

def run_command(command_id: str):     # 可选
    ...
```

`read_view()` 在**后台线程**执行，宿主用它的返回值渲染界面：不要在里面创建
或修改 `QWidget`/Qt 对象，也不要依赖只在主线程成立的全局状态。读取慢不会
冻结窗口——超过 120 毫秒会显示「加载中」遮罩；30 秒还不返回，宿主会换成一页
超时说明（结果作废，可以点刷新重试）。用户切走时结果可能被丢弃，所以要把它
写成「随时可重入、结果可丢弃」的纯数据读取；页面上的刷新按钮走的也是同一条
后台路径，重复点击不会叠加请求。

视图可以带 `search` 与 `facets`：宿主渲染搜索框和下拉筛选，按 `items[].facets`
做 AND 过滤。点卡片时宿主不再打开外链，而是在右栏显示 `detail`：

* `detail.description`、`detail.fields`（`[标签, 值]` 列表）和
  `detail.links`（`{"label", "url"}`，只放 https 且域名在清单里）；
* `detail.downloads = [{"label": "PDF v1.0", "url": "https://github.com/…pdf",
  "fallback": "https://…/mirror.pdf", "name": "量子力学 - PDF v1.0.pdf"}]`
  时显示「下载」按钮：宿主把文件流式写到用户选的路径（默认下载目录），带进度条
  和取消，先写 `.part` 再原子替换。`fallback` 可选，主地址失败（HTTP 错误、
  断流、不是 PDF）时再试它一次。地址必须是 https、443、无 userinfo，且主机在
  `permissions.network` 里；
  重定向逐跳校验，跨域只允许 GitHub release 的资源主机
  （`release-assets.githubusercontent.com` / `objects.githubusercontent.com`）。
  下载量上限 256 MB；`Content-Length` 与实收字节不一致、或内容不是 PDF 时
  判失败，不会留下半截文件。插件拿不到文件名之外的任何路径控制权。
* `detail.compile = {"repo": "owner/name"}` 的旧字段仍然会被解析，但插件页
  已经不再显示「编译 PDF」入口：下载源码并跑 `xelatex` 这条路依赖本机环境、
  失败面太大，留给独立的转换工具处理。
* `note` 是列表右侧的短标签（类型、Star 等）；`stars` 是数字，宿主会把它与
  `badge` 组合成 `笔记 · ★ 3`。

**多级筛选**：`facets` 里的某一项可以写 `"depends": ["subject"]`，宿主会在
上一级选择变化后按剩余条目重算这一级的选项（选了学科，课程下拉只剩该学科的
课程；当前值不在了就回到「全部」）。选项只受「除自己以外」的选择影响，所以
不会因为当前选中的课程把列表缩成一项。插件侧只需要在每项的 `facets` 里给出
对应字段（如 `{"subject": "physics", "course": "quantum-mechanics"}`）。

**首次进入的讲解**：宿主会在第一次打开插件页时自动盖一层蒙版，按「工具条 →
列表 → 详情 → 下载入口」走一遍；看过记在 `settings.json` 的
`plugin_tour_seen`，之后可以用工具条上的「用法」再打开。插件不需要为它做
任何事——讲解指向的是宿主自己的控件。


### HostAPI（全部能力）

| 方法 | 说明 |
|---|---|
| `api.get(url, params=None, headers=None)` | 受控 GET，只允许 https + 443 + 声明过的域；重定向逐跳校验、只允许同源 |
| `api.session_for(url)` | 返回**受限客户端**（只有 `get`），不暴露 cookie 与原始 `requests.Session` |
| `api.oidc_request(name, path, method="GET")` | 宿主代为请求 OIDC 后端；**只开放 GET**；插件拿不到 Access Token 或 `OidcAuth` 对象 |
| `api.store_get/set/delete` | 按插件隔离的加密 KV，可带 TTL |
| `api.propose(code, title, detail, run)` | **唯一的写入口**；`code` 必须在 `permissions.write` 里 |
| `api.toast(text)` / `api.log(msg)` | 提示与日志（日志自动加密落盘） |

通过公开接口拿不到：`AuthBroker`、`ActionGate`、vault 主密钥、原始令牌、
原始会话、任意文件系统、任意 UI 控件。`api.broker` / `api.gate` 已经删除——
以前这两个公开属性可以直接绕过权限清单和用户确认。

注意分寸：inproc 插件与宿主**同进程**，Python 的反射、`gc`、`__closure__`
仍然能挖到宿主对象。这里做的是接口边界（挡住照文档调用的越界、挡住顺手改
字段的扩权），**不是代码沙箱**。要跑不可信代码，必须等独立进程宿主。

**域名写法**：`example.com` 匹配自己和子域；`=canvas.example.com` 只匹配
精确主机。公共后缀（`cn`、`edu.cn`、`co.uk`）不允许作为授权值，IP 字面量也
不允许。所有请求只走 443，重定向必须保持同源（scheme + host + port）。

插件声明的域名还必须**解析到公网地址**：白名单只约束域名，不约束它的 A 记录，
否则「声明自己的域名、再把它指到 192.168.1.1」就能让宿主当内网探测器。宿主
自己的第一方校内服务是例外——目前只有 `drawer.westlakehive.com`（校园网 10.x），
名单写死在 `wsdock/hub/api.py` 的 `LAN_HOSTS`，插件清单里加不进来。`detail.downloads`
的重定向跨域也只放行 GitHub release 的资源主机。

第三方插件默认**不启用**：安装后需要在插件卡片上点「启用」并再次确认——inproc
插件与宿主同进程，权限 API 不是安全沙箱；只装你信任的插件。

## 写操作门

1. 插件 `propose()` → 生成一张不可变的展示票（`ActionTicket`，默认 120 秒有效），
   真正的执行回调留在宿主内部的 `ActionGate` 里；
2. 宿主 UI 弹窗展示，用户确认；
3. 只有宿主调用 `ActionGate.confirm(ticket_id)` 才执行回调；插件拿不到 gate；
4. 确认前先写审计；审计不可写就拒绝执行（失败关闭）。审计写入 `hub/audit.json`
   （AES-256-GCM），只记插件、动作码、结果，不记载荷。

## 认证后端

### 校内 Cookie（现状）

宿主用精确的服务域名登记（`canvas.` / `ams.` / `iam.westlake.edu.cn`），
`CookieAuth` 只对**完全相同**的主机分发会话；旧版没有 domain 的 Canvas / AMS
快照在读取时按各自来源绑定，不再产生能发给任意主机的 cookie。

### OIDC / Keycloak（BETA-SDC IAM 等）

```python
OidcAuth(OidcConfig(
    issuer="https://iam.example.org/auth/realms/main",
    client_id="<platform>-web",
    redirect_uri="http://127.0.0.1:8765/cb",
    platform="<platform-code>",
))
```

- 授权码 + PKCE(S256)，令牌以 AES-256-GCM 存进宿主命名空间（key 按 provider
  名分开，多个后端共用一份存储也不会互相覆盖），过期自动刷新；
- `/api/v1/me/profile`、`/api/v1/me/memberships` 直接用用户令牌；
- `/api/v1/authorization/check` 走 client_credentials，**凭据只从环境变量读**：
  `IAM_SERVICE_CLIENT_ID` / `IAM_SERVICE_CLIENT_SECRET`。

> **状态：已实现，尚未接入发行版。** 当前 `main.py` 构造 `AuthBroker` 时没有
> 传 `oidc=`，所以插件调 `api.oidc_request(...)` 会得到「没有这个认证后端」。
> 接入方式是在宿主启动时注册：`AuthBroker(oidc={"iam": OidcAuth(...)})`。
> 在那之前，插件不要依赖这条通道。

## 启用状态

`hub/state.json`（加密）：**新插件默认关闭**，需要用户主动启用。只有随包分发、
已在宿主里登记的内置插件默认开启（`is_enabled(..., default=is_builtin(manifest))`）。
用户手动关掉的记 `enabled=false`；写盘失败时状态回滚，界面会提示「这次改动没有生效」。

## 随包可选插件（`hub/catalog/`）

`hub/builtin/` 是装好即用的插件；`hub/catalog/` 放的是**可选插件**：随安装包
分发但不加载、不在侧栏出现。插件中心的「未安装插件」列的就是它，用户点卡片
右侧的「＋」才复制进用户插件目录并登记完整性记录（`catalog.install()`），
所以离线也能装，装完立刻启用。

- `catalog.available()`：目录里有、用户目录里没有的插件；
- `catalog.install(manifest)`：`.installing` 暂存 → 改名 → `integrity.record`，
  任何一步失败都回滚，不留半装状态；
- 插件 id 会拼进目标路径，`install()` 自己也会按 `_ID_RE` 再拦一道 `..`。

## 插件依赖的外部程序（`[[requires]]`）

有些插件的活不在 Python 里，而在另一个程序里（转换页就是这样：宿主管队列和
进度，外部引擎程序负责转）。这类依赖写进清单，**由宿主统一准备**——插件自己
不下载、不解压、不碰路径，用户也不会遇到「装完了还得自己去官网找 exe」。

```toml
[[requires]]
id = "converter"                  # 装到 <data>/runtime/converter/，全局唯一
name = "外部转换引擎"
provider = "github"               # github | url
repo = "OWNER/REPO"               # 取 releases/latest（示例名，换成真实仓库）
asset = "converter-*-win-Portable.zip"
checksums = "converter-*-SHA256SUMS.txt"
exe = "converter-cli.exe"         # 压缩包内的相对路径，可带 * 或 **/
probe = ["version"]               # 跑通并输出这段才算装好（默认就是 version）
platforms = ["win"]
exclude = ["*arm64*"]             # 可选：从 asset 的命中里剔掉
```

| 字段 | 说明 |
| --- | --- |
| `id` | 运行时目录名，全局共享。小写，不能以点或空格结尾（Windows 会把它吃掉） |
| `provider` | `github` 走 Releases API，失败自动退回发布页（匿名 API 只有 60 次/小时） |
| `asset` / `checksums` | 资源名的 glob；`checksums` 指向发布者给的 SHA256 清单 |
| `sha256` | 想钉死版本时直接写摘要，优先级高于 `checksums`（上游换包会立刻失败） |
| `url` | `provider = "url"` 时用；只接受 https，且主机必须解析到公网 |
| `exe` | 压缩包内的相对路径；`**/converter-cli.exe` 能抗住上游改目录结构 |
| `probe` | 装完必须跑通并有输出，否则整目录回滚——「文件在」不等于「能用」 |
| `exclude` | 名字更短的 arm64 包会赢过 x64，用它可以明确排除 |

宿主的几条硬规矩：

- **仓库地址本身不是信任根**。`repo` 只决定从哪里取包；摘要能挡住下载链路
  被替换，但挡不住仓库自己换包。要钉死版本就用 `sha256`，它优先于 `checksums`。
- **只走 https，逐跳校验**。下载的重定向由宿主自己跟：每一跳都要是 https 且
  主机属于 GitHub（`github.com` / `githubusercontent.com`）；`provider = "url"`
  走另一套，要求解析结果是公网地址（挡「把域名指到内网」的 SSRF）。
- **没有摘要就不装**。`checksums` 和 `sha256` 都没有时直接失败，不降级成
  「裸奔下载」。
- **解压是攻击面**。拒绝绝对路径、`..`、盘符、ADS 冒号、Windows 保留名
  （含 `CON.txt`、`COM¹`）与符号链接；条目数 20k、解压 3 GB、下载 600 MB 上限。
- **装好要能证明**。找不到 `exe` 或 `probe` 没输出，整目录回滚。
- **一个 id 一个主人**。运行时目录按 id 全局共享，`installed.json` 记着是谁装
  的；别的插件想覆盖会被拒绝，除非原目录已经失效。

什么时候准备：用户点插件卡片的「＋」之后，安装完立刻做（`shell._prepare_requires`）。
下载失败**不回滚插件**——插件本身是好的，缺的是运行时；用到它的页面会给出
「重新准备」的入口，不必卸载重装。

页面怎么找它：`runtime.executable(id)` 拿绝对路径（已校验没有跑出安装目录），
`runtime.version_of(id)` 拿探测到的版本。转换页把这批 id 交给
`convert.find(explicit, runtime_ids)`，id 从清单读，不在代码里写死。

## 自检

```powershell
python main.py --hub-check
```

打印已加载插件、注册的视图、读一次第一个视图，并列出还没安装的随包插件。

## 待办

- `process` 插件宿主（stdio JSON-RPC）：接 `westlake_survival` 这类外部实现
- 把现有 Canvas / 课表改写为插件

---

想找「下一个插件写什么」，见 [plugin-roadmap.md](plugin-roadmap.md)：那份文档按「实用 / 能学到东西」筛选了候选，并标出哪些需要先给宿主补能力。

### 信任边界

`catalog/` 在安装目录里，和 `wsdock/*.py`、`VesperBoard.exe` 同级。能改这个目录
的人同样能改程序本体，所以随包插件不做单独签名——加一层「只防第三方、不防本地」
的签名只会让流程看起来更安全。真正的边界是安装目录的写权限：

- 安装包默认装到 `%LOCALAPPDATA%\Programs\VesperBoard`，属于当前用户；想收紧就
  装到管理员目录并配合磁盘权限。
- 删除插件目录时只动 `plugins/` 与 `.installing/` 里面的路径；链接（junction /
  符号链接）只摘不跟，越界路径直接拒绝（`catalog._safe_rmtree`）。校验不只看
  最终路径：路径中间任何一层是链接同样拒绝——名字在 `plugins/` 里、实际指向别处
  的情况下，删下去和越界没有区别。插件中心里的「卸载」走的是同一条路径。
- 「＋」安装随包插件不再二次确认权限：它的代码和安装包一起分发，信任级别等同于
  程序本身。用户自己打包的 `.zip` 仍然先弹权限清单（`importer` 那条路径）。
