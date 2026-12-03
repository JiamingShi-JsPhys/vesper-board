# 数据架构设计 v0.2

> 配套：[architecture.md](architecture.md) · [ui-design.md](ui-design.md) · [hub-plugins.md](hub-plugins.md)
> v0.1 → v0.2 依据 2026-11-28 的数据架构评审修订；变更见 §18。

---

## 1. 五条原则

1. **Source Entity 是事实**：任何来源实体的身份不因聚合、翻译或上游改版而改变。
2. **Canonical Entity 是契约**：适配器只做转换与校验，不把业务规则带进公共模型。
3. **Sync 是事务**：失败的同步不破坏最后一份有效数据；完整同步必须能处理删除。
4. **View Model 是派生**：排序、分组、紧急度、相对时间全部由宿主计算，不写回实体。
5. **数据最小化优先**：能只存元数据就不存正文；能临时取就不长期落盘。

---

## 2. 数据流与所有权

```
上游 API ──▶ Adapter ──▶ Canonical Entity ──▶ Schema 校验
                                              │
                                              ▼
                                    Transactional Sync
                                              │
                                              ▼
                              Encrypted Entity Store（按源）
                                              │
                                              ▼
                                    View Assembler（内存）
                                              │
                                              ▼
                                   View Model ──▶ Declarative UI
```

| 对象 | 所有者 | 职责 | 不做什么 |
|---|---|---|---|
| 上游响应 | Adapter | 读取、分页、限流 | 不落盘、不直接给 UI |
| Canonical Entity | Hub | 结构、校验、存储 | 不做排序与展示判断 |
| Sync State | Hub | 批次、游标、代次、健康 | 不含业务字段 |
| View Model | Assembler | 排序、分组、派生状态 | 不写库 |
| UI Schema | Host UI | 渲染四种视图 | 不认识业务语义 |

**插件永远不写实体库，也不决定 badge/排序/空状态。**

---

## 3. 模型分层

### 3.1 三类

| 层 | 类型 | 说明 |
|---|---|---|
| **主数据** Master | `course` `venue` `document` | 被其他实体引用；一般由上游目录产生 |
| **业务事项** Business | `assignment` `todo` `booking` `loan` `notice` `message` `grade` `event` | 有来源 ID、状态与生命周期 |
| **时间规则/实例** Schedule | `class_rule` `class_occurrence` | 周期性规则 + 派生实例 |

共 **3 类主数据 + 8 类业务 + 2 类课表 = 13 个类型**（v0.1 误写为 12 类、实际列 11 类，已修正）。

`class_occurrence` **不落盘**：由 `class_rule` + 学期映射 + 例外在校历就绪时于内存生成；仅在需要离线展示时作为派生缓存。

### 3.2 主数据字段

| 类型 | 字段 |
|---|---|
| `course` | `code`, `normalized_code`, `name`, `teacher`, `term_id`, `section_id`, `campus`, `group_id` |
| `venue` | `name`, `building`, `room`, `campus`, `capacity` |
| `document` | `course_uid?`, `name`, `size`, `mime`, `resource_ref`（可重新获取的标识，**不存临时下载 URL**） |

### 3.3 业务实体字段

| 类型 | 专有字段 |
|---|---|
| `assignment` | `course_uid`, `submission_status`, `submitted_at`, `points_possible`, `score?`, `submission_types[]`, `attachments[]` |
| `grade` | `course_uid`, `item`, `score`, `points`, `graded_at` |
| `notice` | `published_at`, `read`, `excerpt`（≤200 字，可关闭） |
| `todo` | `kind`, `due_at`, `form_link` |
| `booking` | `venue_uid?`, `start_at`, `end_at`, `cancel_deadline`, `reference_no`（敏感） |
| `loan` | `title`, `barcode`（敏感）, `due_at`, `renewable`, `renew_count` |
| `event` | `category`, `venue`, `start_at`, `end_at`, `organizer` |
| `message` | `thread_ref`, `unread`, `received_at`, `excerpt`（≤100 字，可关闭） |

### 3.4 课表

```text
class_rule
  course_uid, weekday(1–7), start_time, end_time, location, teacher
  pattern: all | odd | even
  week_ranges: [[1,8],[11,16]]          # 教学周，不是自然周
  exceptions: [ {date, action: skip|move, to_date?, start_time?, end_time?, location?, source_updated_at} ]
  term_id
```

`class_occurrence`（派生）：`rule_uid`, `date`, `start_at`, `end_at`, `location`, `status: confirmed|unverified|conflict`。

**例外替换语义**：`move` = 原日期不生成 + 目标日期生成一次；同一 `rule_uid` 一天最多一个实例。冲突时标 `conflict`，不猜。

---

## 4. 统一契约

### 4.1 Entity（所有类型）

```text
uid                # <source>:<type>:<source_id>
source, source_id
type
title, subtitle?
status?            # 仅来源业务状态，见 §8
deep_link?         # 必须过 §13 校验
source_updated_at? # 上游给出的更新时间
fetched_at         # 我们取到的时间
schema             # 本地存储 schema 版本
extra              # 仅白名单字段，见 §12
```

`stale_after / same_as / urgent / badge` **不属于实体**：分别归缓存策略、关系表、视图模型。

### 4.2 同步元数据（按源）

```text
SourceSyncState
  source, sync_generation, sync_id, sync_mode(snapshot|delta), cursor?
  last_success_at, last_attempt_at, last_error?, health
```

### 4.3 关系（跨源）

```text
EntityRelation
  relation_id, from_uid, to_uid, relation_type, confidence, evidence[], created_at
```

首版只实现 `belongs_to_course` 与 `same_candidate`；不实现通用图。

### 4.4 View Model（宿主 → UI）

```text
ViewItem
  uid, title, subtitle, status, temporal_state, urgency, badge,
  due_at?, deep_link?, fetched_at, stale
```

---

## 5. 标识

| 概念 | 规则 |
|---|---|
| `uid` | `source:type:source_id`，**只代表来源身份**，永不被其他源覆盖 |
| `group_id` | 宿主认定的跨源关联（如同一门课），由 `term_id + normalized_code + section_id` 计算，证据不足则不生成 |
| `term_id` | 学期标识，来自校历主数据 |
| 禁止 | 用标题、时间或课程名当主键；用 `course_uid` 互相覆盖 |

Canvas 作业只引用 `canvas:course:123`；AMS 课表只引用 `ams:course:456`；两者通过 `group_id` 在视图层归组。

实体里的 `course_uid` **只指向同源课程实体**，不是跨源共享键；跨源一律看 `group_id`。

---

## 6. 时间模型

### 6.1 三种语义

| 语义 | 字段 | 用途 |
|---|---|---|
| 时刻 Timed | `start_at/end_at/due_at`（UTC epoch）+ `timezone` | 课、预约、截止 |
| 全天 All-day | `start_date` / `end_date_exclusive`（本地日期） | 假期、校历节点 |
| 规则 Rule | `weekday` + `start_time/end_time`（本地墙钟）+ `pattern` + `week_ranges` | 课表 |

**全天事项不得转成 UTC 午夜**，否则跨时区会偏移一天。

### 6.2 时区优先级

1. 上游明确返回；
2. 来源机构默认时区（校内数据 `Asia/Shanghai`）；
3. 用户为该数据源配置的时区；
4. 都不可得 → 标 `timezone_unresolved`，**不生成确定提醒**。

保存 `source_timezone`（解释原始时间）与 `user_timezone`（展示）两个概念，互不覆盖。

### 6.3 教学周

- 学期映射来自 **AMS 学期接口（主）** + 公开校历（校验/补充）；
- 单双周指**教学周**，不是自然周；
- 校历缺失 → 课表标 `unverified`，不推断单双周、不给出"下一节"的确定时间；
- 两个来源冲突 → `calendar_conflict`，保留双方来源与时间，降级可信度，不自动覆盖。

---

## 7. 同步事务

### 7.1 两种模式

| 模式 | 规则 |
|---|---|
| `snapshot` | 全部页成功 + 校验通过才提交；提交时对"本批次未出现"的旧实体写 tombstone |
| `delta` | 只 upsert 与 tombstone；**不得**把未出现推断为删除 |

### 7.2 提交流程

```
开始：分配 sync_id / generation / cursor
  ↓
收集：分页 → 转换 → Schema 校验（整批，不允许半批）
  ↓
完整性：页数完整、无重复 uid、无异常空页、总数符合预期
  ↓
原子提交：upsert + tombstone + SourceSyncState 一起写
  ↓
成功 → 更新缓存与 health；失败 → 丢弃本批，保留上一份
```

### 7.3 删除

- 实体删除只写 `deleted_at`（tombstone），保留 7 天后清理；
- 下游视图过滤 tombstone；
- `snapshot` 未出现的旧实体才可标删除；`delta` 永不。

### 7.4 防旧覆盖新

每次提交校验 `generation`：请求发起时的代次 ≠ 当前代次 → 丢弃。无 `source_updated_at` 的接口只靠代次与序列号。

### 7.5 刷新合并的 key

`source + 查询参数 + 分页游标 + 用户身份`，不相关的请求不得合并。

---

## 8. 状态

| 层 | 字段 | 取值 | 归属 |
|---|---|---|---|
| 来源状态 | `status` | assignment: pending/submitted/graded/exempt/closed；todo: open/done；booking: reserved/cancelled/expired；loan: on_loan/returned；notice/message: read/unread | 上游，可持久化 |
| 派生状态 | `temporal_state` | normal / due_soon / overdue | Assembler，**不落盘** |
| 派生状态 | `urgency` | normal / warning / urgent | Assembler，由 `due_at - now` 与规则算 |

派生状态不反向写回实体；时间过去不会让实体"变脏"。

---

## 9. 缓存与保留

### 9.1 两个新鲜度概念

| 概念 | 位置 | 含义 |
|---|---|---|
| `stale_after` | 实体/源 | 超过多久需要重新取（不等于删除） |
| `max_age` | 视图请求 | 该视图允许用多旧的缓存（首页 30 分钟、详情页 0） |

### 9.2 统一保留策略 `StoragePolicy`

```text
max_entities_per_source = 2000
max_bytes_per_source     = 2 MB
max_bytes_per_entity     = 4 KB（含 extra ≤ 512 B）
retention_days           = 学期结束 + 30 天（元数据）/ 30 天（通知摘要）
eviction_priority        = 见下
```

v0.1 的"逐类型 500/300/200"与"单源 2000"相加会超限（2600），本版改为**按上限统一计算，类型只影响淘汰顺序**。

淘汰顺序（先淘汰）：已完成且超期 → 过期通知/活动 → 已归档旧作业 → 其他历史。**永不淘汰**：未交作业、未完成待办、当前学期课表、未归还借阅、未来预约。发生淘汰时界面提示一次，不静默。

---

## 10. 存储

```
<数据目录>/hub/
├─ entities/<source>.json     # 实体 + tombstone，AES-GCM
├─ source/<source>.json       # SourceSyncState，AES-GCM
├─ relations.json             # 跨源关系，AES-GCM
├─ state.json                 # 插件启用状态，AES-GCM
├─ audit.json                 # 写操作审计，AES-GCM
└─ views/                     # 不持久化（仅内存）
```

- **AAD 绑定**：`app_id + store_kind + source + schema_version + 逻辑文件名`，防止文件被换位；
- **写入顺序**：序列化 → Schema 校验 → 加密 → 写 tmp → `flush+fsync` → `os.replace` → （可选）fsync 目录；**临时文件只含密文**；
- **单写入者**：每个源同一时刻只有一个提交者（写队列/锁），不做多进程并发写；
- **插件程序文件不加密**，由签名/哈希保证供应链安全。

---

## 11. 版本、损坏与恢复

| 错误 | 含义 |
|---|---|
| `UPSTREAM_CHANGED` | 上游契约变化 |
| `INVALID_RESPONSE` | 数据不符合当前契约 |
| `UNSUPPORTED_SCHEMA` | 本地缓存版本高于当前程序（降级安装） |
| `MIGRATION_FAILED` | 迁移失败 |
| `STORAGE_CORRUPTED` | 密文/文件损坏 |

**损坏流程**：原文件改名 `.corrupt` 保留只读 → 停止写入 → 尝试恢复 → 失败则重新同步 → 提示用户。`.corrupt` 不进入正常路径、不被自动清理。

**迁移**：逐级、幂等；旧文件在新文件验证通过前保持可用；`*.migrating` 记录阶段，启动时按阶段清理或续做。

---

## 12. 敏感数据与 `extra`

### 12.1 数据分级

| 级别 | 示例 | 策略 |
|---|---|---|
| Public | 活动名称、公开地点 | 可长期缓存 |
| Personal | 课程、作业、预约记录 | 加密缓存 |
| Sensitive | 成绩、借阅条码、预约编号、消息摘要 | 最小保留；按需获取；可单选清理 |
| Secret | Cookie、Token、密码 | **禁止进入实体存储** |

### 12.2 `extra` 规则

- 只允许插件 manifest 声明的扩展字段名，**不接收任意原始响应对象**；
- 递归脱敏：命中 `token|cookie|secret|authorization|password` 的键值直接丢弃；
- 仅 JSON 基础类型；单实体 `extra` ≤ 512 B（v0.1 的 2 KB 取消）；
- 日志不记录 `extra` 与正文；需要排查时记录 uid 的短哈希。

### 12.3 成绩/借阅

成绩默认**只在打开成绩页时获取**，不长期落盘；用户可开启离线快照（默认关）。借阅条码在 UI 掩码显示。

---

## 13. 链接安全

| 字段 | 用途 | 规则 |
|---|---|---|
| `deep_link` | 原系统页面 | https；host ∈ 来源白名单；拒绝 `file:`/`javascript:`；跳转后复检最终域名 |
| `resource_ref` | 可重新获取的资源标识 | 不含签名参数；下载时经宿主受控接口换取临时 URL |
| 临时 URL | 一次性下载 | **不入库**，仅在内存中使用 |

禁止把 Cookie/Token 拼进任何链接。

---

## 14. 视图契约（宿主 → UI）

```json
{
  "title": "今天",
  "kind": "list",
  "items": [
    {
      "uid": "canvas:assignment:88123",
      "title": "实验报告 3",
      "subtitle": "生物化学 · 明天 18:00",
      "status": "pending",
      "temporal_state": "due_soon",
      "urgency": "warning",
      "badge": "待交",
      "due_at": 1764511200,
      "deep_link": "https://canvas.westlake.edu.cn/courses/12/assignments/88123",
      "fetched_at": 1764490000,
      "stale": false
    }
  ],
  "empty": "没有待办",
  "updated": 1764490100,
  "source_health": {"canvas": "ok", "ams": "degraded"}
}
```

v0.1 把这段称为"插件输出"是错的：它是 **View Assembler 的输出**，插件只提供实体。

---

## 15. 错误与健康

`AUTH_EXPIRED` / `PERMISSION_DENIED` / `RATE_LIMITED` / `NETWORK_UNAVAILABLE` / `UPSTREAM_CHANGED` / `INVALID_RESPONSE` / `UNSUPPORTED_SCHEMA` / `MIGRATION_FAILED` / `STORAGE_CORRUPTED` / `INTERNAL_ERROR`

`source_health`: `ok | degraded | auth_expired | rate_limited | broken`；每个源独立，一处坏不拖垮整页。

---

## 16. 测试矩阵（M1 必过）

| 场景 | 期望 |
|---|---|
| 上游删除一条作业 | 完整同步后写 tombstone |
| 第 3 页失败 | 保留上一份完整快照，不提交半批 |
| 两次同步顺序颠倒 | 旧代次不得覆盖新数据 |
| 同一课程两个来源 ID | uid 独立，group_id 可关联 |
| 不同课程同名作业 | 不自动合并 |
| 切换电脑时区 | 课程原始时间不变，展示按用户时区 |
| 全天假期跨时区 | 日期不偏移 |
| 校历缺失 | 不推断单双周，标 `unverified` |
| 校历与课程冲突 | `calendar_conflict`，不覆盖 |
| `extra` 含 Token | 入库前拦截 |
| 深链指向未授权域名 | 拒绝打开 |
| 缓存超上限 | 按策略淘汰，关键事项保留，提示一次 |
| 替换文件期间强杀 | 旧或新文件至少一份完整 |
| 降级到旧版本程序 | `UNSUPPORTED_SCHEMA`，不覆盖高版本缓存 |

**三个硬指标**：数据不丢、实体身份不变、错误数据不进正常展示。

---

## 17. 决策记录

| 事项 | 决定 |
|---|---|
| 校历来源 | AMS 学期接口为主，公开校历校验/补充；冲突不覆盖 |
| 门户待办 | M2 接入，不阻塞 M1 |
| 跨源去重 | M1 只做 `belongs_to_course` 的确定性关联；模糊匹配 M2 且只出候选 |
| 成绩快照 | 默认不长期保存，按需获取，可选缓存 |
| 存储引擎 | 加密 JSON；不做 SQLite 迁移 |
| `class_occurrence` | 内存派生，不落盘 |
| 班车 | 不建独立实体：按时间规则处理，展示为 `event`/时刻条目 |
| 实体数量 | 3 主数据 + 8 业务 + 2 课表 = 13 类 |

---

## 18. v0.1 → v0.2 变更

1. 修正实体计数（12 → 13），按主数据/业务/课表分层；
2. `uid` 与 `group_id` 分离，删除"共享 course_uid"的表述；
3. 新增同步事务：snapshot/delta、tombstone、完整性检查、generation 防旧覆盖；
4. 课表拆为 `class_rule` / `class_occurrence`，明确教学周、时区、例外替换、冲突状态；
5. 时间三语义（时刻/全天/规则），时区优先级，禁止按运行设备时区解释；
6. `extra` 改为白名单 + 脱敏 + 512 B，新增数据四级分类与敏感字段策略；
7. 状态拆为来源状态与派生状态，派生不落盘；
8. §14 改为"宿主 → UI"契约，明确所有权；
9. 存储：AAD 绑定、写入顺序、单写入者、临时文件只含密文；
10. 错误分类新增 `UNSUPPORTED_SCHEMA` / `MIGRATION_FAILED` / `STORAGE_CORRUPTED`，补恢复流程；
11. 容量策略统一为 `StoragePolicy`，修正 2000 条与逐类型上限的矛盾；
12. 深链分三类并做域名/协议校验；临时 URL 不入库；
13. 测试矩阵补 14 个场景，明确三个硬指标；
14. 记录 7 项决策。

---

## 19. 待定

1. 成绩离线快照的默认开关（建议默认关）。
2. `notice.excerpt` 是否默认保存（建议默认开、可关）。
3. `group_id` 的 `term_id` 取值来源：AMS 学期接口是否稳定。
4. 插件自定义实体类型是否允许（建议不允许，只能映射到 13 类）。
