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
└─ actions.py      写操作门 + 加密审计
```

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
network = ["catalog.lib.westlake.edu.cn"]   # 只能 GET 这些域
auth    = ["westlake.edu.cn", "oidc:iam.example.org"]
write   = ["library.renew"]                  # 白名单写动作码
files   = "none"                             # none | read

[[views]]
id = "library"
title = "图书馆"
icon = "book"
order = 30
kind = "list"            # list | table | cards | timeline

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
        "items": [
            {"title": "在借 2 本", "subtitle": "最近应还 12-03",
             "badge": "借阅", "url": "https://catalog.lib.westlake.edu.cn/"}
        ],
        "empty": "没有借阅记录",
        "updated": 1700000000,
    }

def run_command(command_id: str):     # 可选
    ...
```

### HostAPI（全部能力）

| 方法 | 说明 |
|---|---|
| `api.get(url, params=None, headers=None)` | 受控 GET，只允许 https + 声明过的域；重定向逐跳校验、只允许同主机 |
| `api.session_for(url)` | 返回**受限客户端**（只有 `get`），不暴露 cookie 与原始 `requests.Session` |
| `api.oidc_request(name, path, method="GET")` | 宿主代为请求 OIDC 后端；插件拿不到 Access Token 或 `OidcAuth` 对象 |
| `api.store_get/set/delete` | 按插件隔离的加密 KV，可带 TTL |
| `api.propose(code, title, detail, run)` | **唯一的写入口**；`code` 必须在 `permissions.write` 里 |
| `api.toast(text)` / `api.log(msg)` | 提示与日志（日志自动加密落盘） |

插件拿不到：vault 主密钥、原始令牌、原始会话、任意文件系统、任意 UI 控件。

第三方插件默认**不启用**：安装后需要在插件卡片上点「启用」并再次确认——inproc
插件与宿主同进程，权限 API 不是安全沙箱。

## 写操作门

1. 插件 `propose()` → 生成一张卡片（`ActionTicket`）；
2. UI 展示，用户确认；
3. `ActionGate.confirm(ticket_id)` 才执行回调；
4. 审计写入 `hub/audit.json`（AES-256-GCM），只记插件、动作码、结果，不记载荷。

## 认证后端

### 校内 Cookie（现状）

`CookieAuth(("westlake.edu.cn",))` 复用 `session_store` 里已加密的会话，
按域分发给插件。插件看不到 cookie 原文，只能拿到会话对象。

### OIDC / Keycloak（BETA-SDC IAM 等）

```python
OidcAuth(OidcConfig(
    issuer="https://iam.example.org/auth/realms/main",
    client_id="<platform>-web",
    redirect_uri="http://127.0.0.1:8765/cb",
    platform="<platform-code>",
))
```

- 授权码 + PKCE(S256)，令牌以 AES-256-GCM 存进宿主命名空间，过期自动刷新；
- `/api/v1/me/profile`、`/api/v1/me/memberships` 直接用用户令牌；
- `/api/v1/authorization/check` 走 client_credentials，**凭据只从环境变量读**：
  `IAM_SERVICE_CLIENT_ID` / `IAM_SERVICE_CLIENT_SECRET`。

## 启用状态

`hub/state.json`（加密）：没装过的新插件默认启用；用户手动关掉的记 `enabled=false`。

## 自检

```powershell
python main.py --hub-check
```

打印已加载插件、注册的视图，并真的读一次 `vesper.clock/today`。

## 待办

- `process` 插件宿主（stdio JSON-RPC）：接 `westlake_survival` 这类外部实现
- 主窗口 + 侧栏 + `Ctrl+K`：把 `registry.views()` 渲染出来
- 安装页：展示 `manifest.permission_lines()`
- 把现有 Canvas / 课表改写为内置插件
