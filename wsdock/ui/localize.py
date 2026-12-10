"""新 UI 的英文层。

`ui/shell.py` 与 `ui/pages/*` 是直接用中文写的；这里在控件树层面做一次翻译，
不改动几百个调用点。切回中文时用第一次保存的原文恢复。

- 静态文案：查 `_EN`（先查旧 i18n 表里的中文→英文，再查新增表）。
- 带数字/名称的文案：用 `_PATTERNS` 逐条匹配。
- 只处理界面控件（QLabel/按钮/输入框/下拉框/菜单），不碰用户数据以外的逻辑。
"""

from __future__ import annotations

import re

from .. import i18n
from . import localize_convert

_WEEKDAYS = {"一": "Mon", "二": "Tue", "三": "Wed", "四": "Thu",
             "五": "Fri", "六": "Sat", "日": "Sun", "天": "Sun"}

# 旧 i18n 表里的中文 → 英文
_BASE = {pair[0]: pair[1] for pair in i18n._TABLE.values()}

_EN = {
    "今天": "Today", "明天": "Tomorrow", "作业": "Homework", "课程": "Courses",
    "日程": "Schedule", "＋ 新建日程": "+ New event", "新建日程": "New event",
    "标题": "Title", "地点": "Location", "取消": "Cancel", "保存": "Save",
    "删除日程": "Delete event", "还不能保存": "Cannot save yet",
    "本周没有安排": "Nothing this week",
    "统一身份认证": "Single sign-on",
    "导入…": "Import…", "导入": "Import",
    "清空列表": "Clear list", "清空": "Clear", "历史记录": "History",
    "还没有转换记录": "No conversions yet",
    "清空历史记录": "Clear history",
    "删除这条记录（不会删除输出文件）":
        "Delete this record (the output file stays)",
    "从列表移除（不会删除原文件）":
        "Remove from the list (the original file stays)",
    "转换引擎不可用": "Converter unavailable",
    "找不到输出位置": "Cannot find the output folder",
    "这条记录里的目录已经不在了。": "The folder in this record no longer exists.",
    "把 %d 个文件移出转换列表？\n\n原文件和已经转换好的结果都不会被删除。":
        "Remove %d file(s) from the list?\n\n"
        "Neither the originals nor the converted files are deleted.",
    "删除全部 %d 条转换记录？\n\n只删除记录，已经转换好的文件会保留在输出目录里。":
        "Delete all %d conversion records?\n\n"
        "Only the records are deleted; converted files stay in the output folder.",
    "添加文件": "Add files", "开始": "Start", "停止": "Stop",
    "AI 助手": "AI assistant", "新会话": "New chat", "发送": "Send",
    "昨天": "Yesterday", "更早": "Earlier",
    "给 AI 发消息…": "Message the AI…", "重试": "Retry",
    "＋ 新会话": "+ New chat",
    "会话": "Chats", "还没有会话": "No chats yet", "获取": "Get",
    "给 AI 发消息… Enter 发送": "Message the AI… Enter to send",
    "先获取并粘贴学校令牌": "Get and paste the school token first",
    "浏览器已打开发钥页：登录后复制令牌，粘贴到上面。":
        "The key page opened in your browser: copy the token and paste it above.",
    "测试中…": "Testing…",
    "引擎": "Engine", "系统提示": "System prompt", "测试": "Test",
    "删除会话": "Delete chat",
    "（还没有会话）": "(no chats yet)",
    "还没有对话": "No conversations yet",
    "问点什么，Enter 发送": "Ask something; press Enter to send",
    "问点什么…（Enter 发送，Shift+Enter 换行）":
        "Ask something… (Enter to send, Shift+Enter for a new line)",
    "可选。例如：你是西湖大学的学习助手，回答简洁、用中文、给结论前先给理由。":
        "Optional. e.g. You are a Westlake study assistant; answer "
        "concisely in Chinese, reason before conclusions.",
    "删除当前会话及其全部消息": "Delete this chat and all its messages",
    "发一条最小消息验证引擎可用":
        "Send a minimal message to verify the engine",
    "引擎是本机装好并各自登录过的命令行代理；本应用不保存、也不需要任何密钥。":
        "Engines are locally installed command-line agents already logged "
        "in on their own; this app stores and needs no API keys.",
    "（没有找到可用的引擎）": "(no usable engine found)",
    "先选择一个可用的引擎": "Pick a usable engine first",
    "没有可测试的引擎": "No engine to test",
    "测试中…（发一条最小消息）": "Testing… (sending a minimal message)",
    "正在取消…": "Cancelling…",
    "本机没有找到 codex / claude / qwen / opencode 任何一个；请先安装并登录其中一个。":
        "No codex / claude / qwen / opencode found on this machine; "
        "install and log in to one of them first.",
    "学校模型": "School model", "令牌": "Token", "模型": "Model",
    "模型与令牌在「设置 → AI 助手」里配置。":
        "Model and token live in Settings → AI assistant.",
    "学校令牌还没配置——正在打开「设置 → AI 助手」。":
        "School token is not configured yet — opening Settings → AI assistant.",
    "获取令牌": "Get token",
    "打开学校的发钥页面，需校园网/VPN 与校内登录":
        "Open the school key page; campus network/VPN and campus login required",
    "学校模型走 hpc-api.westlake.edu.cn，校园网/VPN 内可达；本应用不保存、也不需要任何商业密钥。CLI 引擎的登录在它们自己的配置里。":
        "School models go through hpc-api.westlake.edu.cn, reachable on "
        "campus network/VPN; this app stores and needs no commercial keys. "
        "CLI engines are logged in via their own configs.",
    "转为": "Convert to", "输出到": "Output", "更改": "Change",
    "选择": "Choose", "选择文件": "Choose files",
    "选择输出目录": "Choose output folder",
    "内置转换引擎没能加载，也没有可用的外部引擎。\n\n"
    "这个插件的转换格式需要外部引擎，点「重新准备」再试一次。":
        "The built-in conversion engine could not be loaded, and no external "
        "engine is available.\n\nThis plugin's formats need an external engine. "
        "Choose Prepare again to retry.",
    "内置转换引擎没能加载，也没有可用的外部引擎。\n\n"
    "当前页面没有声明可自动准备的运行时；可以在插件中心确认转换"
    "插件已经启用，或换一台装好转换程序的机器。":
        "The built-in conversion engine could not be loaded, and no external "
        "engine is available.\n\nThis page does not declare a runtime that "
        "can be prepared automatically. Check that the conversion plugin is "
        "enabled in the plugin center.",
    "获取": "Get", "更换": "Change",
    "打不开浏览器": "Cannot open browser",
    "转换程序还没准备好": "Converter is not ready",
    "转换程序还是用不了": "Converter still does not work",
    "重新准备": "Prepare again",
    "没法自动准备": "Cannot prepare automatically",
    "这个插件没有声明可自动下载的依赖，请到插件中心卸载后重新安装。":
        "This plugin does not declare a downloadable dependency. "
        "Uninstall it from the plugin center and install it again.",
    "正在停下…": "Stopping…",
    "这个系统用不了": "Not available on this system",
    "选择插件包": "Choose plugin package", "导入插件": "Import plugin",
    "导入失败": "Import failed", "不需要额外权限": "No extra permissions",
    "还没有添加文件": "No files yet",
    "等待": "Waiting", "转换中": "Converting", "完成": "Done",
    "失败": "Failed", "已取消": "Cancelled",
    "消息": "Messages", "设置": "Settings", "插件": "Plugins", "插件中心": "Plugins",
    "搜索…": "Search…", "搜索": "Search",
    "刷新": "Refresh", "刷新数据": "Refresh data", "同步": "Sync",
    "登录": "Sign in", "登出": "Sign out", "重新登录": "Sign in again",
    "登录 Canvas": "Sign in to Canvas", "登录 AMS": "Sign in to AMS",
    "正在续期登录…": "Renewing session…", "未登录": "Not signed in",
    "账号设置": "Account settings", "账号、外观、提醒、更新": "Account, appearance, reminders, updates",
    "账号": "Account", "常规": "General", "形象": "Character", "高级": "Advanced",
    "主题": "Theme", "语言": "Language", "外观": "Appearance",
    "界面语言": "Interface language", "大小": "Size", "字号": "Text size",
    "小": "Small", "中": "Medium", "大": "Large",
    "人物背后的柔光": "Glow behind character", "右上角状态点": "Status dot",
    "角标内容": "Badge content", "悬浮球层级": "Ball layer",
    "显示悬浮球": "Show floating ball",
    "刷新间隔": "Refresh interval",
    "开机自动启动": "Start with Windows",
    "语言": "Language", "中文": "Chinese",
    "登录方式": "Sign-in method", "用内置窗口登录": "Use embedded login window",
    "检查更新": "Check for updates", "更新": "Updates", "版本": "Version",
    "打开下载页": "Open download page", "导出诊断日志": "Export diagnostic log",
    "诊断日志": "Diagnostic log", "测试": "Test",
    "关于": "About",
    "数据": "Data", "显示范围": "Range",
    "「更早」阈值": "“Older” threshold", "「更晚」阈值": "“Later” threshold",
    "仅提醒、不用交的作业": "Reminders only (nothing to submit)",
    "逾期超过一周的作业": "Homework overdue by more than a week",
    "导出 .ics": "Export .ics", "导出课表": "Export timetable",
    "提醒": "Reminders", "上课提醒": "Class reminders", "每日早报": "Daily brief",
    "勿扰时段": "Quiet hours",
    "已安装插件": "Installed plugins", "未安装插件": "Available plugins",
    "插件更新": "Plugin updates", "插件已是最新版本": "Plugins are up to date",
    "立即更新": "Update now", "重启后生效": "restart to apply",
    "更新插件": "Update plugin", "更新失败": "Update failed",
    "新版本权限：": "Permissions in the new version:",
    "权限没有变化。": "Permissions are unchanged.",
    "随包": "Bundled", "还没有安装插件": "No plugins installed",
    "没有可安装的插件": "Nothing left to install",
    "启用": "Enable", "停用": "Disable",
    "卸载": "Uninstall", "process 暂不支持": "process mode not supported",
    "process 暂不支持": "process mode not supported",
    "编译 PDF": "Compile PDF",
    "下载仓库里的 LaTeX 源码并在本机编译；需要 TeX Live（xelatex）":
        "Download the repository's LaTeX sources and compile them locally; "
        "requires TeX Live (xelatex)",
    "正在编译上一个 PDF，请稍等":
        "Still compiling the previous PDF; please wait",
    "本机没有 xelatex，无法编译。请先安装 TeX Live 或 MacTeX。":
        "xelatex is not installed, so the PDF cannot be compiled. "
        "Install TeX Live or MacTeX first.",
    "选择保存 PDF 的文件夹": "Choose a folder for the PDF",
    "正在准备…": "Preparing…",
    "编译可能要几分钟，期间可以继续用其它页面。":
        "Compiling may take a few minutes; you can keep using other pages.",
    "编译 PDF · %s": "Compile PDF · %s",
    "已保存 %d 个 PDF 到 %s": "Saved %d PDF(s) to %s",
    "编译失败：%s": "Compilation failed: %s",
    "全部 %s": "All %s", "共 %d 项": "%d items",
    "搜索课程、笔记或作者…": "Search courses, notes or authors…",
    "从左边选一条资料": "Pick an item on the left",
    "点开后显示仓库、作者、Star 和下载入口":
        "Details show the repository, author, stars and download entry.",
    "重新读取列表；作者/Star 会在后台抓取完成后出现":
        "Reload the list; authors/stars appear after the background fetch finishes.",
    "概览": "Overview",
    "作者、README 等仍在后台读取；稍后点「刷新」查看。":
        "Authors and README are still loading; click Refresh in a moment.",
    "这个仓库不是公开仓库，README / Contributing / License 无法读取。":
        "This repository is not public, so README / Contributing / License cannot be read.",
    "没有匹配的资料": "No matching items",
    "换个关键词或分类试试": "Try another keyword or category.",
    "在 GitHub 打开": "Open on GitHub", "在 Drawer 打开": "Open in Drawer",
    "作者": "Author", "Star": "Stars", "仓库": "Repository",
    "学科": "Subject", "学期": "Term", "路径": "Path", "类型": "Type",
    "关键词": "Keywords", "资料": "Resource",
    "笔记": "Notes", "工具": "Tools", "学习路径": "Learning path",
    "论文": "Paper", "讲义": "Slides", "书": "Book",
    "数学": "Mathematics", "物理": "Physics", "化学": "Chemistry",
    "生物": "Biology", "计算机科学": "Computer Science",
    "临床医学": "Clinical Medicine", "材料科学": "Materials Science",
    "电子信息": "Electronic Information", "通识": "General Education",
    "语言": "Languages", "人工智能": "Artificial Intelligence",
    "西湖 Drawer 知识库": "Westlake Drawer Knowledge",
    "Westlake Drawer 的课程、笔记与学习路径：搜索、分类、作者/Star，可本地编译 PDF。":
        "Courses, notes and learning paths from Westlake Drawer: search, categories, "
        "authors/stars and local PDF compilation.",
    "保存附件": "Save attachment", "下载": "Download", "开始下载…": "Downloading…",
    "打开": "Open", "查看": "View", "完成": "Done", "动作": "Action",
    "全部": "All", "通知": "Notices", "公告": "Announcements", "成绩": "Grades",
    "邮件": "Mail", "消息": "Messages",
    "全部标为已读": "Mark all read",
    "打开网页版邮箱": "Open webmail", "邮箱在网页版打开": "Mail opens in the browser",
    "暂无成绩": "No grade yet", "当前 %.1f": "Current %.1f",
    "这门课还没有分项成绩。": "No graded items for this course yet.",
    "这条消息没有正文。": "This message has no body.",
    "点击展开全部已评分作业": "Show all graded assignments",
    "在浏览器打开": "Open in browser", "收起": "Collapse", "收起详情": "Collapse details",
    "查看已归档": "View archived", "在作业页底部": "At the bottom of Homework",
    "归档": "Archive", "归档后可随时恢复": "Archived items can be restored anytime",
    "已归档": "Archived", "已恢复": "Restored", "恢复": "Restore",
    "提交文件": "Submit files", "添加文件": "Add files", "提交": "Submit",
    "重新提交": "Resubmit", "移除这个文件": "Remove this file",
    "也可以把文件拖进来。提交会覆盖旧提交。":
        "You can also drop files here. Submitting replaces the previous submission.",
    "选择要提交的文件": "Choose files to submit",
    "从左边选一条作业": "Pick homework on the left",
    "附件": "Attachments", "课程文件": "Course files", "说明": "Instructions",
    "老师没有写说明。": "No instructions from the teacher.",
    "这个作业只能在 Canvas 网页里提交。": "This assignment can only be submitted on Canvas.",
    "在 Canvas 打开": "Open in Canvas",
    "已交": "Submitted", "已逾期": "Overdue", "进行中": "In progress",
    "正在进行": "In progress", "无截止时间": "No due date", "无标题": "Untitled",
    "本周没有安排": "Nothing this week",
    "本周 %d 项 · 今天 %d 项": "%d items this week · %d today",
    "课表还没同步": "Timetable not synced",
    "还没有课表": "No timetable yet",
    "还没有登录 AMS": "AMS is not connected",
    "AMS 登录已失效，请重新登录": "AMS session expired — please sign in again",
    "网络不通，课表还没同步": "Network unreachable — timetable not synced",
    "显示的是上次同步的课表": "Showing the last synced timetable",
    "课表里没有明天的安排": "No classes tomorrow",
    "今天没有课": "No classes today", "今天没有课了": "No more classes today",
    "今天没课": "No classes today", "今天没有更多课": "No more classes today",
    "下一节": "Next", "现在": "Now", "第 %d 节": "Period %d",
    "第 %d 节 · %s": "Period %d · %s",
    "还没同步": "Not synced yet",
    "这一类还没有内容": "Nothing in this category",
    "没有匹配的条目": "No matches",
    "这个插件没有界面": "This plugin has no UI",
    "插件没加载起来": "Plugin failed to load",
    "没有内容": "No content",
    "没有待交作业": "Nothing to submit",
    "没有待交的作业": "Nothing due",
    "待交 0 项": "Nothing to submit",
    "待交 %d 项 · 暂无截止": "%d to submit · no due date",
    "待交 %d 项 · 最近 %d 天": "%d to submit · soonest in %d days",
    "7 天内": "Within 7 days", "14 天以后 / 无截止时间": "Beyond 14 days / no due date",
    "更晚": "Later", "明天 · ": "Tomorrow · ",
    "截止 %s": "Due %s", "当前停在哪一段；换主题重建窗口后据此回到原位。":
        "Which section is open; used to restore after a theme rebuild.",
    "还有 %d 个文件 · 展开": "%d more files · expand",
    "还有 %d 分钟": "%d min left",
    "未读 %d 条": "%d unread",
    "公告 %d · 通知 %d": "%d announcements · %d notices",
    "0 个": "0", "%d 个": "%d", "%d 个页面": "%d pages",
    "%d 项": "%d items", "%d 项 · 点一下恢复": "%d · click to restore",
    "提交 %d 个文件": "Submit %d files",
    "（%d 个）": "(%d)",
    "卸载 %s": "Uninstall %s", "启用 %s": "Enable %s", "安装 %s": "Install %s",
    "安装": "Install", "卸载": "Uninstall",
    "已卸载插件 %s": "Uninstalled %s", "已安装插件 %s": "Installed %s",
    "%s 已经在插件列表里。": "%s is already installed.",
    "插件 id 不合法。": "Invalid plugin id.",
    "这个目录里没有 manifest.toml。": "No manifest.toml in this folder.",
    "清单有问题：%s": "Bad manifest: %s",
    "不能卸载": "Cannot uninstall", "不能安装": "Cannot install",
    "只允许卸载用户插件目录里的插件。":
        "Only plugins in the user plugin folder can be removed.",
    "会删掉插件代码和它缓存的加密数据，不能撤销。":
        "This deletes the plugin code and its encrypted cache; it cannot be undone.",
    "安装失败": "Install failed", "卸载失败": "Uninstall failed",
    "已经装过": "Already installed",
    "已经装过": "Already installed", "归档失败": "Archive failed",
    "恢复失败": "Restore failed", "导出失败：%s": "Export failed: %s",
    "导入失败：%s": "Import failed: %s", "归档失败：%s": "Archive failed: %s",
    "开机自启动设置失败：%s": "Could not change startup setting: %s",
    "日志已导出到 %s": "Log exported to %s",
    "插件注册表没起来：%s": "Plugin registry failed: %s",
    "插件会在主进程内以当前 Windows 用户的身份运行 Python 代码，权限 API 不等于沙箱。只开启你信任来源的插件。":
        "Plugins run Python in the main process as your Windows user. Permission APIs are not a "
        "sandbox; only enable plugins you trust.",
    "第三方插件默认关闭；开启前必须再确认一次「以你的身份运行」。":
        "Third-party plugins are off by default; enabling requires confirming they run as you.",
    "已安装 = 随包插件 + 用户目录里的插件。":
        "Installed = bundled plugins + plugins in the user folder.",
    "自定义形象": "Custom character", "导入形象…": "Import character…",
    "这个环境缺少 WebEngine，登录窗打不开。":
        "WebEngine is missing; the login window cannot open.",
    "正在上传…": "Uploading…", "正在加载详情…": "Loading details…",
    "加载中": "Loading",
    "加载超时": "Still loading",
    "插件一直没返回数据。可以点上面的刷新再试一次，或者去插件中心看看它的状态。":
        "The plugin never returned any data. Try Refresh above, or check its "
        "status in the plugin center.",
    "插件返回的数据没法显示": "The plugin returned data this window can't display",
    "正在检查…": "Checking…", "没有可用的上传通道": "No upload channel",
    "没有可用的下载通道": "No download channel",
    "点左下角头像：进设置页并停在「账号」段。":
        "Clicking the avatar opens Settings on Account.",
    "在卡片最左侧放 6px 的位置：未读画蓝点，已读留一个透明的同宽占位。":
        "Unread dot at the far left; read items get a transparent placeholder.",
    "右侧那一行：没成绩就直说，别显示成「当前 —」像是没拉到数据。":
        "Right-hand note; say there is no grade instead of showing a dash.",
    "周课表、周次与假期、培养方案": "Weekly timetable, week numbers and holidays",
    "概览、下一节课、要交、顶部搜索": "Overview, next class, due work, search",
    "按照截止时间排": "Sorted by due time",
    "晚星看板": "Vesper Board",
    "AMS 课表": "AMS timetable", "AMS 通知": "AMS notices", "Canvas 公告": "Canvas announcements",
    "Canvas 访问令牌": "Canvas access token",
    "要交": "Due", "时钟": "Clock",
    "日期与今日倒计时。离线可用，不碰网络。":
        "Date and today’s countdown. Works offline; no network.",
    "只影响作业列表，不改 Canvas 数据。":
        "Only affects the homework list; Canvas data is untouched.",
    "周一": "Mon", "周二": "Tue", "周三": "Wed", "周四": "Thu",
    "周五": "Fri", "周六": "Sat", "周日": "Sun",
    "一二三四五六日": "MTWTFSS",
    # 文件处理页（1.2.0 起替代原来的单步转换）
    "文件处理": "File tools",
    "选文件 → 排步骤 → 预览 → 执行，事后可撤销":
        "Pick files → line up steps → preview → run; undo any time",
    "添加文件夹": "Add folder", "预览": "Preview", "执行": "Run",
    "步骤": "Steps", "从模板开始…": "Start from a template…",
    "＋ 添加步骤": "+ Add step",
    "还没有步骤": "No steps yet",
    "从上面的模板挑一个，或者点「添加步骤」。":
        "Pick a template above, or add a step.",
    "还没有文件": "No files yet",
    "用「添加文件」挑几个，或「添加文件夹」整批加入。":
        "Use Add files, or Add folder to bring in a whole tree.",
    "另有 %d 个文件未列出": "%d more files not listed",
    "最近的执行": "Recent runs", "可以整批撤销": "undoable as a batch",
    "点右侧可以整批还原": "Undo from the right to restore the batch",
    "撤销": "Undo", "撤销这次": "Undo this run",
    "把这次的全部改动还原": "Restore every change from this run",
    "导出报告": "Export report", "打开输出目录": "Open output folder",
    "这次的结果": "This run",
    "成功 %d · 失败 %d · 跳过 %d · 产出 %d 个文件（%s）":
        "%d done · %d failed · %d skipped · %d files produced (%s)",
    "选择文件": "Choose files", "选择文件夹": "Choose folder",
    "执行前预览": "Preview", "再看看": "Not yet",
    "预览只是算路径，没有动任何文件。":
        "The preview only computes paths; nothing has been touched.",
    "确认改动原文件": "Confirm changes to originals",
    "确认删除": "Confirm deletion",
    "移除全部 %d 个步骤？\n\n磁盘上的文件不会被改动。":
        "Remove all %d step(s)?\n\nNothing on disk is touched.",
    "这个文件夹读不了": "Cannot read this folder",
    "没有找到文件": "No files found",
    "这个文件夹里没有可处理的文件。": "Nothing to process in this folder.",
    "还差一步": "One step short",
    "先加文件、再排步骤，然后才谈得上预览。":
        "Add files and steps first, then preview.",
    "预览失败": "Preview failed", "没有可做的": "Nothing to do",
    "按当前条件和步骤，没有文件会被处理。":
        "With these filters and steps, no file would be processed.",
    "从模板挑一个，或者点「添加步骤」。": "Pick a template, or add a step.",
    "输出目录不可用": "Output folder is not usable",
    "处理失败": "Run failed", "正在停下…": "Stopping…",
    "输出目录还不存在": "Output folder does not exist yet",
    "还没有产出文件，或者目录被移走了。":
        "Nothing has been produced yet, or the folder was moved.",
    "导出失败": "Export failed", "记录不见了": "Record is gone",
    "这次执行的日志已经清理，没法再撤销。":
        "This run's journal has been cleaned up; it can no longer be undone.",
    "撤销这次执行": "Undo this run",
    "没能全部还原": "Could not restore everything",
    "报告已导出：%s": "Report saved: %s",
    "没有开始": "Nothing ran", "准备中…": "Preparing…",
    "替换现有步骤": "Replace current steps",
    "把文件移出列表（不删磁盘文件）": "Remove from the list (files stay)",
    "从列表移除（不会删除磁盘文件）": "Remove from the list (the file stays)",
    "移除这一步（不影响磁盘文件）": "Remove this step (files are untouched)",
    "上移": "Move up", "下移": "Move down", "编辑这一步": "Edit this step",
    "手工加一步": "Add a step by hand",
    "移除全部步骤（不删文件）": "Remove every step (files stay)",
    "这一步会改动原文件": "This step changes the originals",
    # ---- 对话框/提示（点开才建，QMessageBox 现场翻译） ----
    "打开本周课表": "Open this week's timetable",
    "标题不能为空。": "Title cannot be empty.",
    "结束时间要晚于开始时间。": "End time must be after the start time.",
    "没能保存": "Could not save",
    "没有删除": "Nothing deleted",
    "这条日程已经不在了。": "This event is already gone.",
    # ---- 全 APP 首次引导（shell._app_tour_steps，经 ui/coach.py 渲染） ----
    "使用引导": "User guide",
    "欢迎来到晚星看板": "Welcome to Vesper Board",
    ("作业、课表、消息都收在这块板子里。左边一栏是各个页面的入口，"
     "按 Ctrl K 全局搜索；不用的时候关掉窗口，悬浮球还在。"):
        ("Assignments, timetable and messages all live on this board. The "
         "column on the left leads to every page; Ctrl K searches everything. "
         "Close the window when you are done — the floating ball stays."),
    "作业在这里交": "Hand in assignments here",
    ("点开一条作业能看详情、交作业、存附件。快到期的排在前面，"
     "悬浮球也会提前提醒。"):
        ("Open one to see details, hand it in and save attachments. Due soon "
         "rises to the top, and the floating ball reminds you ahead of time."),
    "通知、公告和成绩": "Notices, posts and grades",
    ("新消息在这里攒着，看过自动记已读；成绩发布也会送进来。"
     "侧栏的角标就是未读数。"):
        ("New messages pile up here and count as read once seen; grades land "
         "here too. The sidebar badge is the unread count."),
    "别的能力在插件中心": "More abilities live in Plugins",
    ("文件处理这类能力以插件提供：到「插件中心」挑选安装，"
     "装好就会出现在侧栏。"):
        ("Abilities like File tools ship as plugins: pick and install them in "
         "Plugins, and they appear in the sidebar once installed."),
    "外观、语言和账号": "Theme, language and account",
    ("深浅色主题、中英文、登录状态都在设置里。"
     "左下角点头像可以直达账号设置。"):
        ("Light and dark themes, Chinese or English, and your login state all "
         "live in Settings. Click the avatar at the bottom left for the "
         "account page."),
}


def _weekday(match: re.Match) -> str:
    day = _WEEKDAYS.get(match.group(3), match.group(3))
    return "%s/%s · %s" % (match.group(1), match.group(2), day)


def _weekday_meta(match: re.Match) -> str:
    """"周一 · E13-207" → "Mon · E13-207"（下一节卡片用）。"""
    day = _WEEKDAYS.get(match.group(1))
    if day is None:
        return match.group(0)
    return "%s · %s" % (day, match.group(2))


def _fmt(template: str):
    return lambda m: template % tuple(m.groups())


def _item_count(match: re.Match) -> str:
    n = match.group(1)
    return "%s item" % n if n == "1" else "%s items" % n


def _page_count(match: re.Match) -> str:
    n = match.group(1)
    return "%s page" % n if n == "1" else "%s pages" % n


def _notice_counts(match: re.Match) -> str:
    a, n = match.group(1), match.group(2)
    return "%s announcement%s · %s notice%s" % (
        a, "" if a == "1" else "s", n, "" if n == "1" else "s")


_PATTERNS = (
    (re.compile(r"^正在思考…（(.+) · 可能要几十秒）$"),
     _fmt("Thinking… (%s — may take a while)")),
    (re.compile(r"^完成 · ([\d.]+) 秒$"), _fmt("Done · %s s")),
    (re.compile(r"^引擎正常 · ([\d.]+) 秒 · 回复：(.+)$"),
     _fmt("Engine OK · %s s · reply: %s")),
    (re.compile(r"^删除「(.+)」和它的全部消息？删除后无法恢复。$"),
     _fmt('Delete "%s" and all its messages? This cannot be undone.')),
    (re.compile(r"^(\d+) 月 (\d+) 日 · 周(.)$"), _weekday),
    (re.compile(r"^(.+) (\d+)月(\d+)日$"), _fmt("%s %s/%s")),
    (re.compile(r"^(\d+)月(\d+)日$"), _fmt("%s/%s")),
    (re.compile(r"^还有 (\d+) 个文件 · 展开$"), _fmt("%s more files · expand")),
    (re.compile(r"^还有 (\d+) 分钟$"), _fmt("%s min left")),
    (re.compile(r"^(.+) · 还有 (\d+) 分钟$"), _fmt("%s · %s min left")),
    (re.compile(r"^(.+) · 正在进行$"), _fmt("%s · in progress")),
    (re.compile(r"^未读 (\d+) 条$"), _fmt("%s unread")),
    (re.compile(r"^公告 (\d+) · 通知 (\d+)$"), _notice_counts),
    (re.compile(r"^第 (\d+) 节$"), _fmt("Period %s")),
    (re.compile(r"^第 (\d+) 节 · (.+)$"), _fmt("Period %s · %s")),
    (re.compile(r"^待交 (\d+) 项 · 暂无截止$"), _fmt("%s to submit · no due date")),
    (re.compile(r"^待交 (\d+) 项 · 最近 (\d+) 天$"), _fmt("%s to submit · soonest in %s days")),
    (re.compile(r"^本周 (\d+) 项 · 今天 (\d+) 项$"), _fmt("%s items this week · %s today")),
    (re.compile(r"^(\d+) 个$"), _item_count),
    (re.compile(r"^(\d+) 个页面$"), _page_count),
    (re.compile(r"^(\d+) 项$"), _item_count),
    (re.compile(r"^(\d+) 项 · 点一下恢复$"), _fmt("%s · click to restore")),
    (re.compile(r"^（(\d+) 个）$"), _fmt("(%s)")),
    (re.compile(r"^全部 (\d+)$"), _fmt("All %s")),
    (re.compile(r"^通知 (\d+)$"), _fmt("Notices %s")),
    (re.compile(r"^公告 (\d+)$"), _fmt("Announcements %s")),
    (re.compile(r"^成绩 (\d+)$"), _fmt("Grades %s")),
    (re.compile(r"^邮件 (\d+)$"), _fmt("Mail %s")),
    (re.compile(r"^晚星看板 · (.+)$"), _fmt("Vesper Board · %s")),
    (re.compile(r"^当前 (.+)$"), _fmt("Current %s")),
    (re.compile(r"^截止 (.+)$"), _fmt("Due %s")),
    (re.compile(r"^开放 (.+)$"), _fmt("Available %s")),
    (re.compile(r"^可提交至 (.+)$"), _fmt("Submit until %s")),
    (re.compile(r"^(.+) · 截止 (.+)$"), _fmt("%s · Due %s")),
    (re.compile(r"^提交 (\d+) 个文件$"), _fmt("Submit %s files")),
    (re.compile(r"^明天 · (.+)$"), _fmt("Tomorrow · %s")),
    (re.compile(r"^周(.) · (.+)$"), _weekday_meta),
    (re.compile(r"^卸载 (.+)$"), _fmt("Uninstall %s")),
    (re.compile(r"^启用 (.+)$"), _fmt("Enable %s")),
    (re.compile(r"^安装 (.+)$"), _fmt("Install %s")),
    (re.compile(r"^正在下载 (.+)…$"), _fmt("Downloading %s…")),
    (re.compile(r"^正在下载 (.+)…\n([\d.]+) / ([\d.]+) MB$"),
     _fmt("Downloading %s…\n%s / %s MB")),
    (re.compile(r"^准备 (.+)$"), _fmt("Preparing %s")),
    (re.compile(r"^没能准备好 (.+)$"), _fmt("Could not prepare %s")),
    (re.compile(r"^(.+) 没有提供当前系统的版本。$"),
     _fmt("%s is not available for this system.")),
    (re.compile(r"^程序已经下载到 (.+)，但启动检测没有通过。"
                r"可能是安全软件拦截，或系统架构不匹配。$"),
     _fmt("Downloaded to %s, but the startup check failed. A security tool "
          "may be blocking it, or the architecture does not match.")),
    (re.compile(r"^来自插件 (.+)$"), _fmt("From plugin %s")),
    (re.compile(r"^导出失败：(.+)$"), _fmt("Export failed: %s")),
    (re.compile(r"^导入失败：(.+)$"), _fmt("Import failed: %s")),
    (re.compile(r"^归档失败：(.+)$"), _fmt("Archive failed: %s")),
    (re.compile(r"^清单有问题：(.+)$"), _fmt("Bad manifest: %s")),
    (re.compile(r"^日志已导出到 (.+)$"), _fmt("Log exported to %s")),
    (re.compile(r"^插件注册表没起来：(.+)$"), _fmt("Plugin registry failed: %s")),
    (re.compile(r"^开机自启动设置失败：(.+)$"), _fmt("Could not change startup setting: %s")),
    (re.compile(r"^(.+) 已经在插件列表里。$"), _fmt("%s is already installed.")),
    (re.compile(r"^发现 (\d+) 个插件可以更新$"), _fmt("Found %s plugin updates")),
    (re.compile(r"^(.+) 已更新到 (.+)，重启程序后生效$"),
     _fmt("%s updated to %s — restart to apply")),
    (re.compile(r"^(.+) 已更新到 (.+)$"), _fmt("%s updated to %s")),
    (re.compile(r"^(.+) · 重启后生效$"), _fmt("%s · restart to apply")),
)


def _lookup(text: str) -> str | None:
    """查一遍所有表，没命中返回 None。

    顺序有讲究：文件处理页自己的表在最前。它那张表里有「删除」「执行」这类
    通用词，和全局表撞车时以页内表为准（那里的英文是按这一页的语境写的）。
    """
    hit = localize_convert.translate(text)
    if hit is not None:
        return hit
    if text in _EN:
        return _EN[text]
    if text in _BASE:
        return _BASE[text]
    for pattern, replacement in _PATTERNS:
        match = pattern.match(text)
        if match:
            result = replacement(match)
            if isinstance(result, str):
                return result
    return None


def translate(text: str) -> str:
    if not text or i18n.LANG != "en":
        return text
    hit = _lookup(text)
    if hit is not None:
        return hit
    # 「· 图片」这种带前导点的短标签：点留在外面，翻后半句
    if text.startswith("· "):
        rest = _lookup(text[2:])
        if rest is not None:
            return "· " + rest
    # 拼出来的句子（「前缀 "a" · 带序号」「按年月分目录，保留原名」）：拆开逐段翻，
    # 有一段翻出来了就按英文的标点拼回去。逐段查表不会误伤用户数据——只有整段
    # 命中词条才会被替换。
    for sep, joiner in ((" · ", " · "), ("，", ", ")):
        if sep not in text:
            continue
        pieces = text.split(sep)
        done = []
        for piece in pieces:
            # 「· 前缀 "a" · 带序号」：拆完第一段还带着句首那个点，先摘掉再查
            lead = "· " if piece.startswith("· ") else ""
            core = piece[len(lead):]
            hit = _lookup(core)
            done.append(lead + (hit if hit is not None else core))
        if done != pieces:
            return joiner.join(done)
    return text


# ---------------------------------------------------------------- widget pass
def _apply_text(widget, attribute: str, getter, setter) -> None:
    current = getter()
    if not current:
        return
    applied = widget.property(attribute + "_applied")
    source = widget.property(attribute + "_zh")
    if current != applied:
        # 首次或文本更新：当前值就是新的原文（可能是用户数据）。
        source = current
        widget.setProperty(attribute + "_zh", source)
    translated = translate(source or current)
    if translated != current:
        setter(translated)
    widget.setProperty(attribute + "_applied", translated)


def localize_widget(root) -> None:
    """对控件树做一次翻译；切回中文时用保存的原文恢复。"""
    from PySide6.QtWidgets import (
        QAbstractButton, QComboBox, QLabel, QLineEdit, QMenu, QWidget,
    )

    english = i18n.LANG == "en"

    def restore(widget) -> None:
        text = widget.property("vb_text_zh")
        if isinstance(text, str) and hasattr(widget, "setText"):
            widget.setText(text)
        placeholder = widget.property("vb_placeholder_zh")
        if isinstance(placeholder, str) and hasattr(widget, "setPlaceholderText"):
            widget.setPlaceholderText(placeholder)
        tooltip = widget.property("vb_tooltip_zh")
        if isinstance(tooltip, str):
            widget.setToolTip(tooltip)
        if isinstance(widget, QComboBox):
            for index in range(widget.count()):
                original = widget.property("vb_item_%d_zh" % index)
                if isinstance(original, str):
                    widget.setItemText(index, original)

    from .widgets import ElidedLabel

    widgets = [root] + list(root.findChildren(QWidget)) if isinstance(root, QWidget) else []
    for widget in widgets:
        if not english:
            restore(widget)
            continue
        if widget.isWindow():
            # 对话框和主窗口的标题栏也是界面文字，别让它留在中文
            _apply_text(widget, "vb_title", widget.windowTitle,
                        widget.setWindowTitle)
        if widget.isWindow():
            # 对话框和主窗口的标题栏也是界面文字，别让它留在中文
            _apply_text(widget, "vb_title", widget.windowTitle,
                        widget.setWindowTitle)
        if isinstance(widget, ElidedLabel):
            # 自绘控件，不继承 QLabel：只有声明过要翻的那几个才进表
            if widget.translatable:
                _apply_text(widget, "vb_text", widget.text, widget.setText)
            if widget.toolTip():
                # 行组件把原文放进 tooltip 兜底（省略后悬停看全文），
                # 不处理的话文字翻了、悬停还是中文。
                _apply_text(widget, "vb_tooltip", widget.toolTip,
                            widget.setToolTip)
            continue
        if isinstance(widget, (QLabel, QAbstractButton)):
            _apply_text(widget, "vb_text", widget.text, widget.setText)
        if isinstance(widget, QLineEdit):
            _apply_text(widget, "vb_placeholder",
                        widget.placeholderText, widget.setPlaceholderText)
        if widget.toolTip():
            _apply_text(widget, "vb_tooltip", widget.toolTip, widget.setToolTip)
        if isinstance(widget, QComboBox):
            for index in range(widget.count()):
                current = widget.itemText(index)
                key = "vb_item_%d" % index
                applied = widget.property(key + "_applied")
                if current != applied:
                    widget.setProperty(key + "_zh", current)
                original = widget.property(key + "_zh") or current
                translated = translate(original)
                if translated != current:
                    widget.setItemText(index, translated)
                widget.setProperty(key + "_applied", translated)
    if isinstance(root, QMenu):
        for action in root.actions():
            current = action.text()
            if not current:
                continue
            applied = action.property("vb_action_applied")
            if current != applied:
                action.setProperty("vb_action_zh", current)
            original = action.property("vb_action_zh") or current
            translated = translate(original)
            if translated != current:
                action.setText(translated)
            action.setProperty("vb_action_applied", translated)

