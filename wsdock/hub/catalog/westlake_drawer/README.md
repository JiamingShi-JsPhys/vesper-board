# 西湖 Drawer 知识库

`westlake.drawer` 是**独立可安装**的可选插件：在插件中心「未安装插件」里点「＋」安装后才启用。它把 [Westlake Drawer](https://westlake-drawer.github.io/)
的课程、笔记与学习路径索引带进 Vesper Board，并缓存在宿主的加密 KV 里。

## 列表、检索与详情

- 顶部搜索框：按标题、课程、学科、仓库、作者、描述匹配；
- 「类型」「学科」两个下拉框做分类筛选，结果数实时更新；
- 列表直接显示作者与 Star（`笔记 · ★ 3`），不用点开；
- 点卡片在右侧看详情：GitHub / Drawer 跳转链接在顶部，下面是作者、
  仓库、学科、课程、路径和描述；
- 详情下方有 Drawer 的四个页签：概览、README、Contributing、License。
  概览来自 notes-index，另外三个来自链接仓库的默认分支；上游缺文件时
  页签里会直接写「没有提供」，不拿别的内容顶替；私有仓库只能看概览；
- 作者取 notes-index 里该笔记的 `sidebar_label`（如「薛杰特」），抓不到
  才退回仓库 owner；Star 取 GitHub 仓库页，缓存 24 小时。私有/已删除的
  仓库拿不到 Star，列表里就不显示星数。

## 编译 PDF

每张笔记卡片右侧有「编译 PDF」：宿主下载该资源链接的 GitHub 仓库默认分支源码，
在临时目录里用本机 `xelatex` 编译带 `\documentclass` 的 `.tex`，把生成的 PDF
存到你选择的文件夹。

- **需要本机安装 TeX Live（Windows）或 MacTeX（macOS）**；没有 `xelatex` 时
  会明确提示，不会假装成功；
- 仓库必须是**公开**的。私有或已删除的仓库 GitHub 返回 404，插件会直接说明；
- 编译在临时目录进行，使用 `-no-shell-escape` 并限制读写范围；TeX 不是沙箱，
  只编译你信任的仓库；
- 编译可能要几分钟，对话框中可以取消；单遍超过 10 分钟会中止；
- 优先编译仓库根目录的入口文档；根目录没有入口时才向下找两层，最多 6 个。

## 权限

- `network = ["westlake-drawer.github.io", "github.com",
  "raw.githubusercontent.com"]`（后者只用于取仓库页 Star 和笔记作者标签）
- 不读取本地文件、不写 Canvas/AMS、没有认证凭据。

## 数据源

按顺序尝试：

1. `https://westlake-drawer.github.io/api/v1/catalog.json`
   （Drawer 的正式 Catalog 出口；带 subjects / learningPaths）
2. `https://westlake-drawer.github.io/search-index.json`
   （当前线上出口；只有 entries，插件自动归一化）

两个出口都只接受 `https://`，且由宿主 `HostAPI.get()` 做域名与重定向校验。
响应超过 2 MB 或中途断开时不会写入缓存。

## 缓存与刷新

- 首次打开且没有缓存时同步一次；
- 缓存 6 小时内直接使用，不联网；
- 作者/Star/页签缓存在 `meta.v2`，24 小时刷新；失败不会存成「没有」；
- 刷新失败保留上一次成功的数据；
- Catalog 解不开 / schema 不兼容时拒绝覆盖旧缓存；
- 手动刷新：插件命令 `refresh`（当前 UI 尚未挂命令按钮，可由未来 Host Service 或测试调用）。

缓存键：`catalog.v1`、`catalog.sync`、`meta.v2`，位于 `%LOCALAPPDATA%\VesperBoard\hub\westlake.drawer.json`（加密）。

## 校验

- 只接受 Drawer 站内绝对路径（`/notes/...`），拒绝 `http(s)://`、`//host`、
  `..`、query/fragment 和反斜杠；
- 重复资源 ID 视为整份 Catalog 不合法；
- 条目上限 5000；
- 标题、描述、课程等字段有长度上限，控制字符会被清掉。

## 代码

| 文件 | 作用 |
|---|---|
| `plugin.py` | 视图、命令与供未来服务调用的纯数据接口 |
| `catalog.py` | 下载、校验、缓存与同步状态 |
| `models.py` | Catalog / Entry / Subject / LearningPath 与字段校验 |
| `search.py` | 本地加权检索 |
| `resolver.py` | ID / URL 解析与站内链接限制 |

当前视图只有 `catalog`：学习路径会排在资料前面；未来如果 Host 支持多视图或
`knowledge.catalog.v1` 服务，`plugin.py` 的 `search_resources` / `get_resource` /
`list_subjects` / `learning_paths` 可以直接作为服务实现。
