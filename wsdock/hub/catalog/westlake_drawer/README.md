# 西湖 Drawer 知识库

`westlake.drawer` 是**独立可安装**的可选插件：在插件中心「未安装插件」里点「＋」安装后才启用。它把 [Westlake Drawer](https://drawer.westlakehive.com/)
的课程、笔记与工具索引带进 Vesper Board，并缓存在宿主的加密 KV 里。

## 列表、检索与详情

- 顶部搜索框：按标题、课程、学科、学期、仓库、作者、中英文描述匹配；
- 首次进入会盖一层蒙版走四步讲解（搜索与筛选 → 列表 → 详情 → 下载）；
  之后点工具条右侧的「用法」可以再看一遍；
- 三级筛选：「类型」「学科」「所属课程」。课程下拉依赖学科——选了「物理」，
  课程里只剩物理的课；当前课程不在结果里时自动回到「全部」；
- 列表直接显示 PDF 数量、作者与 Star（`笔记 · 2 PDF · ★ 3`），不用点开；
- 点卡片在右侧看详情：GitHub / Drawer 跳转链接在顶部，下面是学科、课程、
  学期、作者、Star、仓库和描述；
- 详情下方有 Drawer 的四个页签：概览、README、Contributing、License。
  概览来自 notes-index，另外三个来自链接仓库的默认分支；上游缺文件时
  页签里会直接写「没有提供」，不拿别的内容顶替；私有仓库只能看概览；
- 作者取 notes-index 里该笔记的 `sidebar_label`（如「薛杰特」），抓不到
  才退回仓库 owner；Star 取 GitHub 仓库页，缓存 24 小时。私有/已删除的
  仓库拿不到 Star，列表里就不显示星数。

## 下载 PDF

每张笔记集自带若干 PDF（`/api/v1/note-sets` 的 `pdfs[]`），详情里一条一个
「下载」按钮：宿主弹保存对话框（默认下载目录、文件名带笔记名），流式写入
并显示进度，可取消。

- 优先走站内镜像 `/api/v1/pdfs/<sha256>`（校园网内更快），失败（HTTP 错误、
  断流、不是 PDF）时自动退回 GitHub release 的原始文件；两个地址都写在视图里；
- 先写 `.part` 再原子替换，失败不会留下半截文件，也不会毁掉同名旧文件；
- `Content-Length` 与实收字节不一致、或内容不是 `%PDF-` 时判失败——断流
  留下的坏 PDF 不会被当成成功；
- 上限 256 MB；状态为 `failed` 的条目不显示按钮（上游 release 已经 404）。

## 权限

- `network = ["drawer.westlakehive.com", "westlake-drawer.github.io",
  "github.com", "raw.githubusercontent.com"]`（后两个只用于取仓库页 Star、
  笔记作者标签和 PDF；`westlake-drawer.github.io` 是旧静态站的兜底）
- 不读取本地文件、不写 Canvas/AMS、没有认证凭据；
- 所有请求都是匿名 GET：不带 Cookie、Canvas/AMS 令牌或本机路径。发往 GitHub
  的请求只包含公开仓库名和笔记路径，GitHub 能看到你的 IP，和直接用浏览器
  打开这些公开页面一样；
- `drawer.westlakehive.com` 解析到校园网地址，属于宿主 `LAN_HOSTS` 里写明
  的第一方服务例外；插件清单加不进这个名单。

## 数据源

按顺序尝试：

1. 平台接口（`https://drawer.westlakehive.com`）
   - `/api/v1/resources`（主数据，必达）
   - `/api/v1/subjects`（学科中文名，可选）
   - `/api/v1/note-sets`（学期与 PDF，可选）
2. `https://westlake-drawer.github.io/api/v1/catalog.json`
   （旧 Catalog 出口；带 subjects / learningPaths）
3. `https://westlake-drawer.github.io/search-index.json`
   （最旧的线上出口；只有 entries，插件自动归一化）

三个来源都只接受 `https://`，由宿主 `HostAPI.get()` 做域名、重定向与地址校验。
响应超过 2 MB 或中途断开时不会写入缓存。平台接口缺 `subjects` / `note-sets`
时不算失败，只是少了学科中文名或 PDF。

## 缓存与刷新

- 首次打开且没有缓存时同步一次；
- 缓存 6 小时内直接使用，不联网；
- 作者/Star/页签缓存在 `meta.v2`，24 小时刷新；失败不会存成「没有」；
- 刷新失败保留上一次成功的数据；
- Catalog 解不开 / schema 不兼容时拒绝覆盖旧缓存；
- 手动刷新：插件命令 `refresh`（当前 UI 尚未挂命令按钮，可由未来 Host Service 或测试调用）。

缓存键：`catalog.v1`、`catalog.sync`、`meta.v2`，位于 `%LOCALAPPDATA%\VesperBoard\hub\westlake.drawer.json`（加密）。

## 校验

- 条目只接受 Drawer 站内绝对路径（`/notes/...`），拒绝 `http(s)://`、`//host`、
  `..`、query/fragment 和反斜杠；
- PDF 地址只接受 `https://` + `github.com` / `release-assets.githubusercontent.com`
  / `objects.githubusercontent.com`，其余整条丢掉；
- 重复资源 ID 视为整份 Catalog 不合法；
- 条目上限 5000，PDF 每条上限 12 个；
- 标题、描述、课程等字段有长度上限，控制字符会被清掉。

## 代码

| 文件 | 作用 |
|---|---|
| `plugin.py` | 视图、命令与供未来服务调用的纯数据接口 |
| `catalog.py` | 下载、校验、缓存与同步状态 |
| `models.py` | Catalog / Entry / PdfFile / Subject / LearningPath 与字段校验 |
| `search.py` | 本地加权检索 |
| `resolver.py` | ID / URL 解析与站内链接限制 |

当前视图只有 `catalog`：旧静态站的策划学习路径会排在资料前面（平台接口还
没有对应端点）；未来如果 Host 支持多视图或 `knowledge.catalog.v1` 服务，
`plugin.py` 的 `search_resources` / `get_resource` / `list_subjects` /
`learning_paths` 可以直接作为服务实现。
