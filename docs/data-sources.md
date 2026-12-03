# 可接入数据与来源清单

> 2026-11-29 整理。依据：本仓库已实测的接口、`wsdk` 代码、westlake_survival 文档、公开站与两套门户的源码/路由。
> 图例：**状态** ✅ 已接入 ｜ 🟡 可接入未做 ｜ ⚪ 待验证 ｜ ⛔ 不可用
> **层级** L1 读 ｜ L2 深链 ｜ L3 写（需确认）
> **方式** REST 官方 API ｜ 内部 校内未公开 JSON 接口 ｜ HTML 页面解析 ｜ CLI 外部工具 ｜ OIDC 标准认证

---

## 1. 已接入（Vesper Board 1.0.2，实测可用）

| 数据 | 来源与端点 | 认证 | 方式 | 层级 |
|---|---|---|---|---|
| 用户资料 | Canvas `/api/v1/users/self` | Token / IAM | REST | L1 |
| 课程列表 | `/api/v1/courses?include[]=total_scores` | Token / IAM | REST | L1 |
| 作业列表 | `/api/v1/courses/:id/assignments` | Token / IAM | REST | L1 |
| 作业详情 | `/api/v1/courses/:cid/assignments/:aid` | Token / IAM | REST | L1 |
| 提交记录 | `/assignments/:aid/submissions` | Token / IAM | REST | L1 |
| 交作业 | 三步上传 + `POST /submissions` | Token / IAM | REST | L3 |
| 课程文件 | `/courses/:id/files`、`/files/:id/download` | Token / IAM | REST | L1 |
| 公告 | `/api/v1/announcements` | Token / IAM | REST | L1 |
| 成绩 | 课程 `total_scores` + 各次提交 `score` | Token / IAM | REST | L1 |
| 课表 | AMS `/portal-service/api/v1/schedule/get-calendars` | IAM | 内部 | L1 |
| 通知 | AMS `/api/v1/notice-view/get-all-notice` | IAM | 内部 | L1 |
| 首页摘要 | AMS `/api/v1/home/index` | IAM | 内部 | L1 |

> Canvas 令牌与 IAM 会话都只存在本机（DPAPI + AES-256-GCM）。

---

## 2. 可接入、尚未做

### 2.1 AMS 内部接口（路由已确认，字段待抓）

| 数据 | 端点（路由名，来自前端 bundle） | 层级 | 状态 |
|---|---|---|---|
| 待办 | `todo-view/search`、`todo-view/todo-menu/search` | L1 | 🟡 |
| 站内信 | `notification-view/search`、`update-notification-state` | L1/L3 | 🟡 |
| 评教 | `feedback/*`、`evaluation-question-category/*` | L1/L3 | 🟡 |
| 培养方案进度 | `get-program-completion-result` | L1 | 🟡 |
| 服务菜单（权限内） | `common/home/get-all-menus` | L1/L2 | 🟡 |
| 学期 / 周次 / 课程 | `getCurrentSemester`、`get-weeks`、`get-lessons` | L1 | 🟡 |
| 日程订阅 | `save-subscribe`、周期设置 | L3 | 🟡 |

风险：字段未抓过真实响应；有频率限制；写操作需确认卡片。

### 2.2 门户 `my.` / 办事大厅

| 数据 | 来源 | 层级 | 状态 |
|---|---|---|---|
| 服务目录 | 办事大厅（`my.` 内嵌） | L1+L2 | ⚪ 表单字段未探明 |
| 我的待办 / 进行中 / 抄送 | 门户待办接口 | L1 | 🟡 |
| 流程进度 | 门户流程页 | L1 | ⚪ |
| 个人卡片（未读邮件 / 在借 / 待办数） | 门户首页组件 | L1 | ⚪ |

### 2.3 图书馆 `catalog.lib.westlake.edu.cn`

| 数据 | 层级 | 状态 |
|---|---|---|
| 书目检索 | L1 | 🟡 |
| 在借与应还 | L1 | 🟡 |
| 在线续借 | L3 | 🟡 |
| 座位预约 | — | ⛔ 汇图 zhishulib + 企业微信 OAuth，桌面端拿不到 token |

### 2.4 场地与体育

| 数据 | 层级 | 状态 |
|---|---|---|
| 17 类场地空闲 / 推荐 | L1 | 🟡 |
| 我的预约 | L1 | 🟡 |
| 预约 / 取消 | L3 | 🟡 |
| 体育场馆场景 / 可约 / 我的预约 | L1 | 🟡（服务端表单配置不全） |

### 2.5 自助文印（联创云）

网点列表、待打印作业、上传云打印（L3）、取消作业（L3）—— 🟡

### 2.6 校园生活（公开）

| 数据 | 来源 | 状态 |
|---|---|---|
| 教学日历 / 周次 / 假期 | `westlake.edu.cn/academics/academic_calendar/` | 🟡 HTML |
| 班车时刻 | 校内页面 / westlake_survival 快照 | 🟡 |
| 活动预告 | `news_events/EventCalendars/`（HTML 内嵌日期条目） | 🟡 |
| 食堂 / 咖啡 | 爱采坊 `westlake.icaifang.cn` | ⚪ |
| 公寓信息 | 校内页面 | ⚪ |
| 校区地图 / 720° | 官网 | L2 🟡 |

### 2.7 公开站（免登录）

| 数据 | 来源 | 状态 |
|---|---|---|
| 新闻 / 科研 / 人物 / 专题 | `news_events/westlakenews/*` | 🟡 |
| 讲座与活动 | `EventCalendars`、各学院站点 | 🟡 |
| 招聘岗位 / 宣讲会 | `careers/OpenPositions` + moka ATS | 🟡 |
| 学院动态 | science / engineering / sls / medicine 子站 | 🟡 |
| 全站搜索 | `was5/web/search` | 🟡 |

### 2.8 其他

| 数据 | 来源 | 层级 | 状态 |
|---|---|---|---|
| 未读邮件 / 摘要 | `mail.westlake.edu.cn`（IMAP 或门户卡片） | L1+L2 | ⚪ |
| 一卡通余额 / 消费 | 待确认 web 接口 | L1 | ⚪ |
| HPC 大模型 | `hpc-api.westlake.edu.cn/v1`（OpenAI 兼容，校内/VPN） | L1 | 🟡 |
| 官方 AI 问答 | `chatbot.westlake.edu.cn`（Dify） | L1 | 🟡 |
| 仪器共享检索 | `share.westlake.edu.cn/genee` | L1 | 🟡 |
| 学术库 CARSI / DOI→PDF | 校图书馆订阅 | L1 | 🟡 |
| 科研进展 / 导师名录 | 官网 + 科研系统 | L1 | 🟡 |
| 就业岗位 / 宣讲 | 就业网 | L1 | 🟡 |
| 培养方案 / 课程目录 | 教务公开页 | L1 | 🟡 |
| 讲义下载（OneDrive/SharePoint） | 分享链接 | L1 | 🟡 |

### 2.10 高性能计算中心与官方 VPN

| 数据 | 来源 | 认证 | 方式 | 层级 | 状态 |
|---|---|---|---|---|---|
| VPN 连接状态 / 隧道路由 | `remotework.westlake.edu.cn` | IAM | HTML / 内部 | L1 | 🟡 |
| 校外可达性提示、一键打开 VPN | 同上 | — | 深链 | L2 | 🟡 |
| HPC 模型网关（DeepSeek / GLM / Qwen，OpenAI 兼容） | `https://hpc-api.westlake.edu.cn/v1` | IAM 换 NewAPI 令牌 | REST | L1 | 🟡 |
| HPC 令牌同步 | IAM → NewAPI | IAM | 内部 | L1 | 🟡 |
| 集群登录 / 作业队列 / 配额 | 待确认（SSH 或门户） | ？ | ？ | L1 | ⚪ |
| 仪器共享检索与预约 | `share.westlake.edu.cn/genee` | IAM | AJAX | L1 | 🟡 |

说明：
- HPC 网关与校内系统一样**只在校园网或 VPN 内可达**；校外先连 VPN。
- 应用只做「状态显示 + 引导打开 VPN + 模型对话」，不代连 VPN、不保存 VPN 凭据。
- 集群作业与配额没有公开文档，需登录后抓一次响应确认。

### 2.9 可选后端

| 来源 | 能提供什么 | 方式 | 约束 |
|---|---|---|---|
| westlake_survival（CLI/Python/MCP） | 90+ 服务：SIS、图书馆、预约、文印、班车、新闻、HPC… | 进程外调用 | PolyForm NC；Alpha；不打包 |
| BETA-SDC IAM | OIDC 身份、memberships、`authorization/check` | OIDC + REST | 社区平台，不是学校官方 |

---

## 3. 明确不可用 / 不做

| 项 | 原因 |
|---|---|
| 图书馆座位 | 企业微信 OAuth 签名，桌面端无法完成 |
| 选课 / 抢课 | 不绕过权限系统，产品明确不做 |
| 一卡通门禁 / 扫码 | 需要 NFC / 摄像头 |
| 审批流内部节点 | 流程引擎在学校侧，只做发起与进度深链 |
| 课堂签到 | 依赖定位 / 教师端 |
| 旧 OPAC 入口 | 已 404 摘除 |

---

## 4. 认证矩阵

| 认证 | 覆盖的系统 | 存储 |
|---|---|---|
| Canvas 个人令牌 | Canvas | DPAPI 加密 |
| IAM SSO 会话 cookie | AMS、门户、图书馆、预约、体育、文印、邮箱 | DPAPI 加密 |
| OIDC（Keycloak） | BETA-SDC 社区平台 | AES-GCM + 钥匙串 |
| 免登录 | 公开站、校历、班车、招聘、培养方案 | — |
| IMAP（待定） | 邮箱 | 需用户单独授权 |

---

## 5. 汇总

- **领域**：12（学业、教学、Canvas、门户、图书馆、场地、体育、文印、校园生活、公开站、邮箱/一卡通、科研）
- **数据项**：约 **65** 项
- **已接入**：**12** 项（Canvas 9 + AMS 3）
- **可接入未做**：约 **43** 项
- **待验证**：约 **8** 项
- **不可用**：6 项

---

## 6. 建议的接入顺序

| 优先级 | 数据 | 理由 |
|---|---|---|
| **P0** | AMS 待办、通知、培养方案进度 | 同一会话即可，补全“今天该做什么” |
| **P0** | 公开站活动、教学日历 | 免登录、解析成本低，立刻丰富首页 |
| **P1** | 门户待办、服务目录深链 | 把“去哪办”接上 |
| **P1** | 图书馆在借 / 续借、场地空闲 / 预约 | 高频、有写操作，验证动作门 |
| **P2** | 文印、邮件、一卡通、科研工具 | 按需插件化 |

验证方式：每一项在接入前先抓一次真实响应（登录态下），确认字段与频率限制，再写适配器；不凭路由名猜字段。
