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
    "刷新中…": "Refreshing…",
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
    "PDF 下载": "PDF downloads",
    "PDF": "PDF",
    "详情": "Details", "仓库文件": "Repository files", "筛选": "Filters",
    "搜索与筛选": "Search and filters",
    "用法": "How to use", "再放一遍这套讲解": "Show this tour again",
    "重新播放教程": "Replay the tour",
    "按课程、作者或关键词搜索；输入即筛选。":
        "Search by course, author or keyword; results filter as you type.",
    "类型、学科、课程逐级收窄；选了学科，课程只留这一科的。":
        "Narrow down by type, subject and course — picking a subject "
        "leaves only that subject's courses.",
    "左边一条一个资源；右侧写着它带几份 PDF。":
        "One resource per card on the left; the right side shows its PDFs.",
    "点开一条，右边是作者、仓库和 README。":
        "Pick a card to see the author, repository and README on the right.",
    "带 PDF 的资源会在这里列出来。":
        "Resources with PDFs list them here.",
    "点「下载」直接存到本机：站内镜像优先，失败自动换 GitHub。":
        "Download saves to this computer: campus mirror first, GitHub if it fails.",
    "列表": "List", "搜索": "Search", "其他": "Other",
    "上一步": "Back", "下一步": "Next", "知道了": "Got it",
    "不再显示": "Don’t show again",
    "回到上一条": "Go back one step", "以后不再自动出现": "Never show automatically",
    "站内镜像优先，失败自动换 GitHub":
        "Campus mirror first, GitHub if it fails",
    "从 Drawer 下载": "Download from Drawer",
    "下载到本机，不用打开浏览器":
        "Save to this computer without opening a browser",
    "正在下载上一个文件，请稍等":
        "Still downloading the previous file; please wait",
    "保存 PDF": "Save PDF", "下载 PDF": "Download PDF",
    "正在取消…": "Cancelling…",
    "所属课程": "Course", "已取消": "Cancelled",
    "插件已停用": "Plugin is disabled",
    "到插件中心把它启用，再回到这里":
        "Enable it in the plugin center, then come back.",
    "read_view 必须返回 dict": "read_view must return a dict",
    "插件还没初始化": "The plugin is not ready yet",
    "Drawer 暂时不可用；联网后重试":
        "Drawer is temporarily unavailable; try again when online.",
    "Drawer 里还没有可显示的条目": "Drawer has no items to show yet.",
    "（正在使用 search-index 兼容数据）":
        "(using search-index compatibility data)",
    "正在使用 search-index 兼容数据":
        "using search-index compatibility data",
    "（没有概览）": "(No overview)",
    "上游仓库没有提供 README。": "The upstream repository has no README.",
    "上游仓库没有提供 Contributing。":
        "The upstream repository has no Contributing guide.",
    "上游仓库没有提供 License。":
        "The upstream repository has no license file.",
    "链接不可用": "link unavailable",
    "装好了，但插件系统没起来":
        "Installed, but the plugin system did not start",
    "装好了，但没能启用": "Installed, but it could not be enabled",
    "没能装好": "Could not install it properly",
    "没能保存": "Could not save",
    "没能新建日程": "Could not create the event",
    "打开新建日程窗口时出错，请重试。":
        "The new-event window failed to open — please try again.",
    "原因未知": "Unknown reason",
    "process 暂不支持": "process mode is not supported yet",
    "随包": "Bundled",
    "插件状态写不进磁盘（可能是主密钥不可用）。这次改动没有生效。":
        "The plugin state could not be written to disk (the master key may be "
        "unavailable). This change did not take effect.",
    "插件目录删不掉，可能还有程序占着它。":
        "The plugin folder cannot be deleted; another program may be using it.",
    "响应超过上限或中途断开":
        "The response exceeded the limit or was cut off",
    "资源列表里没有可用条目": "The resource list has no usable entries",
    "没有可用的静态数据源": "No static data source is available",
    "不是 JSON": "The response is not JSON",
    "资源列表必须是数组": "The resource list must be an array",
    "只允许 https 地址": "Only https URLs are allowed",
    "只允许标准 https 端口（443）":
        "Only the standard https port (443) is allowed",
    "这个插件没有下载该地址的权限":
        "This plugin is not allowed to download that address",
    "下载地址指向非公网地址，已拒绝":
        "The download address points to a non-public host; rejected",
    "没有可用的下载地址": "No download address is available",
    "下载失败：服务器没有返回内容":
        "Download failed: the server returned no content",
    "服务器返回的是网页，不是文件":
        "The server returned a web page, not a file",
    "重定向缺少目标地址": "The redirect is missing a target address",
    "备用地址：不在权限范围内":
        "Fallback address: outside the allowed hosts",
    "文件超过允许的大小，已中止下载":
        "The file exceeded the allowed size; download stopped",
    "下载到的内容不是 PDF": "The downloaded content is not a PDF",
    "下载不完整：文件尾部缺少结束标记":
        "Incomplete download: the file is missing its end marker",
    "主地址": "Primary address", "备用地址": "Fallback address",
    "下载失败": "Download failed",

    "全部 %s": "All %s",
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
    "生物科学": "Biological Sciences", "电子信息工程": "Electronic Information",
    "材料科学与工程": "Materials Science", "数学与应用数学": "Mathematics",
    "物理学": "Physics",
    "西湖 Drawer 知识库": "Westlake Drawer Knowledge",
    "Westlake Drawer 的课程、笔记与工具：多级筛选、检索、作者/Star，PDF 直接下载。":
        "Courses, notes and tools from Westlake Drawer: multi-level filters, "
        "search, authors/stars and direct PDF download.",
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
    "%d 项 · 点一下恢复": "%d · click to restore",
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

    # ---- AI 助手：接口/引擎报错、聊天状态、AI 设置分区（合并自远端完备性测试） ----
    ' 秒还没有完成，已中止': ' s; aborted',
    '%s 没有返回内容': '%s returned nothing',
    '%s 没有返回内容%s': '%s returned nothing%s',
    '%s 退出码 %s：%s': '%s exited with %s: %s',
    '[此前对话]': '[Earlier conversation]',
    '[系统设定]\n': '[System prompt]\n',
    '仅校园网/VPN 内可用。令牌在学校发钥页登录后自动发放：点「获取令牌」打开页面，复制后粘贴到这里——本应用不保存、也不需要任何商业密钥。': "Only reachable on campus network/VPN. The token is issued automatically after you sign in on the school's key page: click Get token, copy it and paste it here — this app needs no commercial API key and stores none.",
    '余额不足': 'Insufficient balance',
    '作业: %d 门课程未加载': 'Assignments: %d course(s) failed to load',
    '只回复两个字符：OK': 'Reply with just two characters: OK',
    '可选。例如：你是西湖大学的学习助手，回答简洁、用中文。': 'Optional. E.g. You are the study assistant of Westlake University; answer concisely in Chinese.',
    '响应不是有效 JSON：': 'Response is not valid JSON: ',
    '响应中断：': 'Response cut off: ',
    '学校 NewAPI 令牌（粘贴一次，加密保存）': 'School NewAPI token (paste once, stored encrypted)',
    '密钥无效或没有权限': 'Invalid key or insufficient permission',
    '已排队（当前回答完成后发送）': 'Queued (sends after the current answer)',
    '引擎不可用或未安装：%s': 'Engine unavailable or not installed: %s',
    '接口地址必须是 http(s) 开头': 'API address must start with http(s)',
    '接口没有返回内容（检查模型名是否正确）': 'API returned nothing (check the model name)',
    '接口路径不存在（检查接口地址与版本）': 'API path not found (check the address and version)',
    '本机没有安装 %s': '%s is not installed on this machine',
    '没有错误输出': 'no error output',
    '该引擎不支持会话：%s': 'This engine does not support sessions: %s',
    '请求太频繁或额度用尽': 'Rate limited or quota exhausted',
    '还没有填密钥': 'No API key set yet',
    '还没有填模型名': 'No model name set yet',
    '部分课程作业未加载（%d 门）：%s': 'Assignments from %d course(s) failed to load: %s',
    '问题是空的': 'The question is empty',
    '（失败）': ' (failed)',
    '（已取消）': ' (cancelled)',
    '连不上 ': 'Cannot reach ',
    '接口返回 ': 'API returned ',
    '超过 ': 'No completion in ',
    '正在思考…': 'Thinking…',
    '我': 'Me',
    '接口地址返回重定向（不允许跟随，请直接填最终地址）': 'The API address returned a redirect (not followed; enter the final address)',
    '响应单行超长，已断开（接口行为异常）': 'Response line over the limit; disconnected (unexpected API behaviour)',
    '响应超过大小上限，已断开（接口行为异常）': 'Response over the size limit; disconnected (unexpected API behaviour)',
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


def _fmt_t(template: str):
    """Like _fmt, but translate captured fragments (plugin names) first."""
    return lambda m: template % tuple(translate(group) for group in m.groups())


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


def _week_counts(match: re.Match) -> str:
    """「本周 3 项 · 今天 1 项」：两组数各自决定单复数。"""
    a, b = match.group(1), match.group(2)
    return "%s item%s this week · %s today" % (a, "" if a == "1" else "s", b)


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
    (re.compile(r"^本周 (\d+) 项 · 今天 (\d+) 项$"), _week_counts),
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
    (re.compile(r"^资源过多（(\d+)）$"), _fmt("Too many resources (%s)")),
    (re.compile(r"^文件超过 (\d+) MB，已拒绝下载$"),
     _fmt("The file is larger than %s MB; download refused")),
    (re.compile(r"^连接失败：(.+)$"), _fmt("Connection failed: %s")),
    (re.compile(r"^重定向到其他站点，已拒绝：(.+)$"),
     _fmt("Redirected to another site; rejected: %s")),
    (re.compile(r"^下载不完整：收到 (\d+) / (\d+) 字节$"),
     _fmt("Incomplete download: received %s / %s bytes")),
    (re.compile(r"^准备 (.+)$"), _fmt("Preparing %s")),
    (re.compile(r"^没能准备好 (.+)$"), _fmt("Could not prepare %s")),
    (re.compile(r"^(.+) 没有提供当前系统的版本。$"),
     _fmt("%s is not available for this system.")),
    (re.compile(r"^程序已经下载到 (.+)，但启动检测没有通过。"
                r"可能是安全软件拦截，或系统架构不匹配。$"),
     _fmt("Downloaded to %s, but the startup check failed. A security tool "
          "may be blocking it, or the architecture does not match.")),
    (re.compile(r"^来自插件 (.+)$"), _fmt("From plugin %s")),
    (re.compile(r"^已保存到 (.+)$"), _fmt("Saved to %s")),
    (re.compile(r"^下载失败：(.+)$"), _fmt("Download failed: %s")),
    (re.compile(r"^第 (\d+) / (\d+) 步$"), _fmt("Step %s of %s")),
    # 单复数：「1 item」「15 items」。这里必须排掉 `%s items` 的老写法，
    # 不然英文界面会出现「Chemistry 1 items」。
    (re.compile(r"^共 (\d+) 项$"), _item_count),
    (re.compile(r"^刷新失败：(.+)$"), _fmt("Refresh failed: %s")),
    (re.compile(r"^已刷新 (\d+) 条资料$"), _fmt("%s resources refreshed")),
    (re.compile(r"^加载失败：(.+)$"), _fmt("Load failed: %s")),
    (re.compile(r"^读不到插件状态：(.+)$"), _fmt("Cannot read plugin status: %s")),
    (re.compile(r"^(.+) 的文件已经装好，但插件系统这次没能启动，它暂时不会出现。"
                r"请重启本程序再看。$"),
     _fmt_t("%s is installed, but the plugin system did not start this time. "
            "It will not appear until you restart the app.")),
    (re.compile(r"^(.+) 的代码已经装好，但启用状态写不进磁盘（可能是主密钥"
                r"不可用）。它暂时不会出现，请在卡片上点「启用」重试。$"),
     _fmt_t("%s is installed, but the enabled state could not be written to disk "
            "(the master key may be unavailable). It will not appear; choose "
            "Enable on its card to retry.")),
    (re.compile(r"^(.+) 的文件在，但加载不了：(.+)\n\n"
                r"请到插件卡片上卸载后重装。$", re.S),
     _fmt_t("%s is installed but cannot be loaded: %s\n\n"
            "Uninstall it from its card and install it again.")),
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
    # ---- AI 助手（%s 模板在运行时才拼出具体串，用模式匹配） ----
    (re.compile(r"^(.+) 没有返回内容(.*)$"),
     _fmt("%s returned nothing%s")),
    (re.compile(r"^引擎不可用或未安装：(.+)$"),
     _fmt("Engine unavailable or not installed: %s")),
    (re.compile(r"^(.+) 退出码 (.+)：(.+)$"),
     _fmt("%s exited with %s: %s")),
    (re.compile(r"^本机没有安装 (.+)$"),
     _fmt("%s is not installed on this machine")),
    (re.compile(r"^该引擎不支持会话：(.+)$"),
     _fmt("This engine does not support sessions: %s")),
    (re.compile(r"^部分课程作业未加载（(\d+) 门）：(.+)$"),
     _fmt("Assignments from %s course(s) failed to load: %s")),
    (re.compile(r"^作业: (\d+) 门课程未加载$"),
     _fmt("Assignments: %s course(s) failed to load")),
    # 兜底：全角括号换半角。必须排在最后——排在前面会抢走精确词条，
    # 变成「括号换了、正文还是中文」。
    (re.compile(r"^(.+)（(.+)）$"), _fmt("%s (%s)")),
)


# 带参数的句子：中文模板 → 英文模板（两边参数个数一致，英文统一用 %s）。
# 光靠手写正则太容易漏，而且和 `_PATTERNS` 混在一起看不清哪条对应哪句；
# 这里按模板自动生成匹配，填好的句子（「已删除 3 个」）也能命中。
_TEMPLATES: dict[str, str] = {}

_ARGS = re.compile(r"%[-+ #0]*[\d.]*[sdifrxXeEgG]")
_TEMPLATE_CACHE: dict[str, re.Pattern] = {}


def _template_re(template: str) -> re.Pattern:
    hit = _TEMPLATE_CACHE.get(template)
    if hit is not None:
        return hit
    pieces = []
    last = 0
    for match in _ARGS.finditer(template):
        pieces.append(re.escape(template[last:match.start()]).replace("%%", "%"))
        pieces.append("(.*?)")
        last = match.end()
    pieces.append(re.escape(template[last:]).replace("%%", "%"))
    compiled = re.compile("^" + "".join(pieces) + "$")
    _TEMPLATE_CACHE[template] = compiled
    return compiled


_SORTED_TEMPLATES: list[tuple[str, str]] | None = None


def _templates_by_specificity() -> list[tuple[str, str]]:
    """长句先查：`命令 %s 的 keys 必须是字符串数组` 要赢过 `%s 必须是字符串数组`。"""
    global _SORTED_TEMPLATES
    if _SORTED_TEMPLATES is None:
        _SORTED_TEMPLATES = sorted(
            _TEMPLATES.items(),
            key=lambda item: -len(_ARGS.sub("", item[0])))
    return _SORTED_TEMPLATES


def _lookup_template(text: str) -> str | None:
    """按「句子模板」再找一遍：`已删除 3 个` 命中 `已删除 %d 个`。"""
    for template, english in _templates_by_specificity():
        match = _template_re(template).match(text)
        if match is None:
            continue
        # 抓到的片段本身可能也是中文（「…：网络不通」），先翻一遍再拼；
        # 片段和整句相同时停手，免得自己套自己。
        parts = tuple(translate(group) if group and group != text else group
                      for group in match.groups())
        try:
            return english % parts
        except (TypeError, ValueError):
            continue
    return None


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
    if text in _MORE:
        return _MORE[text]
    if text in _BASE:
        return _BASE[text]
    # 先按「句子模板」查，再走手写正则：模板是精确到整句的，正则里有
    # 「（…）」这种兜底，排在前面会把整句截胡。
    hit = _lookup_template(text)
    if hit is not None:
        return hit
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
    for sep, joiner in ((" · ", " · "), ("，", ", "), ("：", ": ")):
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
_REVERSE_CACHE: dict[str, str] | None = None


def _reverse_index() -> dict[str, str]:
    """英文译文 → 中文原文。

    给「切回中文」用：代码里 `setText(translate("队列"))` 这类文本从来没走过
    中文→英文那一步，`vb_text_zh` 里没有原文，只能靠这张表翻回去。一词多译
    （同一个英文对应多个中文）直接丢掉，宁可留英文也不还原成错的。
    """
    global _REVERSE_CACHE
    if _REVERSE_CACHE is not None:
        return _REVERSE_CACHE

    tables = [_EN, _MORE, _BASE, localize_convert.TABLE]
    reverse: dict[str, str] = {}
    ambiguous: set[str] = set()
    for table in tables:
        for zh, en in table.items():
            if not isinstance(zh, str) or not isinstance(en, str):
                continue
            if not en or en == zh or "%" in en or "%" in zh:
                continue          # 模板不做反查：拿掉数字就认不出来
            if en in reverse and reverse[en] != zh:
                ambiguous.add(en)
                continue
            reverse[en] = zh
    for en in ambiguous:
        reverse.pop(en, None)
    _REVERSE_CACHE = reverse
    return reverse


def _apply_text(widget, attribute: str, getter, setter) -> None:
    current = getter()
    if not current:
        return
    translated = translate(current)
    if translated == current:
        # 已经是对的语言（或本来就不用翻译）。这里**不能**把当前值记成
        # 「中文原文」：像文件处理页那一格是代码里 `setText(translate("队列"))`
        # 写进去的，英文模式下它的文本就是 "Queue"；一旦被记成原文，切回中文
        # 时还原出来的还是 "Queue"——中文界面里那块英文就是这么留下的。
        widget.setProperty(attribute + "_applied", current)
        return
    widget.setProperty(attribute + "_zh", current)
    setter(translated)
    widget.setProperty(attribute + "_applied", translated)


def localize_widget(root) -> None:
    """对控件树做一次翻译；切回中文时用保存的原文恢复。"""
    from PySide6.QtWidgets import (
        QAbstractButton, QComboBox, QLabel, QLineEdit, QMenu, QMessageBox,
        QWidget,
    )

    english = i18n.LANG == "en"

    def back(text: str) -> str:
        return _reverse_index().get(text) or text

    def restore(widget) -> None:
        text = widget.property("vb_text_zh")
        if isinstance(text, str) and text and hasattr(widget, "setText"):
            widget.setText(text)
        elif hasattr(widget, "text") and hasattr(widget, "setText"):
            # 没有存过原文：这段文字是代码里 `setText(translate(...))` 直接
            # 写进去的英文，按反查表翻回中文（文件处理页那块 “Queue”）。
            original = _reverse_index().get(widget.text())
            if original:
                widget.setText(original)
        placeholder = widget.property("vb_placeholder_zh")
        if isinstance(placeholder, str) and placeholder and hasattr(
                widget, "setPlaceholderText"):
            widget.setPlaceholderText(placeholder)
        elif hasattr(widget, "placeholderText") and hasattr(
                widget, "setPlaceholderText"):
            widget.setPlaceholderText(back(widget.placeholderText()))
        tooltip = widget.property("vb_tooltip_zh")
        if isinstance(tooltip, str) and tooltip:
            widget.setToolTip(tooltip)
        elif widget.toolTip():
            widget.setToolTip(back(widget.toolTip()))
        if isinstance(widget, QComboBox):
            for index in range(widget.count()):
                original = widget.property("vb_item_%d_zh" % index)
                if isinstance(original, str) and original:
                    widget.setItemText(index, original)
                else:
                    widget.setItemText(index, back(widget.itemText(index)))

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
        if isinstance(widget, QMessageBox):
            # QMessageBox 的正文不在任何子控件上，`_apply_text` 走 QLabel 那条
            # 路翻不到它；确认框的句子还带数字，只有这里能按模板换掉。
            # 走 `_apply_text` 才记得住原文：同一个框显示第二次、或切回中文时
            # 还能还原（1.3.10 之前这里是直接 setText，回不去）。
            _apply_text(widget, "vb_text", widget.text, widget.setText)
            detail = widget.informativeText()
            if detail:
                translated = translate(detail)
                if translated != detail:
                    widget.setInformativeText(translated)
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


# ------------------------------------------------------------ 现场造的弹层
# `localize_widget()` 只在「页面搭好」那一刻扫一遍控件树。右键菜单、点开才
# 出现的对话框都是之后才 new 出来的，扫描永远追不上创建——英文界面里因此
# 冒出过中文的「删除日程」。这里挂在应用上：QMenu / QDialog 每次显示之前过
# 一遍翻译。`localize_widget()` 自己记着「原文 / 已应用」，重复跑不会把英文
# 再翻一次，也不会覆盖用户数据。
_AUTO_FILTER = None          # (app, 过滤器)：换过 QApplication 要重装


def install_auto_localize(app) -> None:
    """让现场造的菜单/对话框在显示前自动过一遍英文层（每个 app 只装一次）。"""
    global _AUTO_FILTER
    if app is None or (_AUTO_FILTER is not None and _AUTO_FILTER[0] is app):
        return

    import logging

    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QDialog, QMenu

    log = logging.getLogger(__name__)

    class _AutoLocalizer(QObject):
        def eventFilter(self, obj, event) -> bool:      # noqa: N802
            # 中文模式下也要过一遍：`localize_widget()` 在非英文时走的是
            # 「恢复原文」，切回中文之后弹层才不会留着英文。
            if event.type() == QEvent.Type.Show and isinstance(obj, (QMenu, QDialog)):
                try:
                    localize_widget(obj)
                    # 过滤器跑在对象自己的 showEvent 之前，此时它已经按中文
                    # 定过尺寸了；换成更长的英文后要重新收一次边。
                    if isinstance(obj, QDialog) and not obj.testAttribute(
                            Qt.WidgetAttribute.WA_Resized):
                        obj.adjustSize()
                except Exception:      # noqa: BLE001 - 翻译坏了不能挡住弹窗
                    log.warning("显示前翻译失败：%r", obj, exc_info=True)
            return False

    # 父对象设成 app：过滤器随应用一起活到进程结束。
    _AUTO_FILTER = (app, _AutoLocalizer(app))
    app.installEventFilter(_AUTO_FILTER[1])


# ---------------------------------------------------------------------------
# 追加词条（1.3.1）：主窗口、托盘、气泡、登录、更新、插件中心
# ---------------------------------------------------------------------------
_MORE = {
    # -- 启动与托盘
    "启动失败：%s": "Startup failed: %s",
    "（写入失败）": "(write failed)",
    "晚星看板没能启动。\n\n%s: %s\n\n诊断文件：%s\n请把诊断文件发给开发者，或稍后重试。":
        "Vesper Board could not start.\n\n%s: %s\n\nDiagnostics: %s\n"
        "Send that file to the developer, or try again later.",
    "晚星看板已经在运行，但没能把窗口叫到前面。\n\n请再等十几秒（第一次启动要准备数据），"
    "然后点一次快捷方式；如果仍然没有反应，在任务管理器里结束 VesperBoard.exe 后重新打开。":
        "Vesper Board is already running but could not bring its window forward.\n\n"
        "Give it another ten seconds (the first launch prepares data) and open the "
        "shortcut again. If nothing happens, end VesperBoard.exe in Task Manager "
        "and start it again.",
    "后台清理完成": "Background cleanup finished",
    "打开看板窗口": "Open Vesper Board",
    "立即刷新": "Refresh now",
    "设置…": "Settings…",
    "退出": "Quit",
    "贴桌面（不挡窗口）": "Pin to desktop (stays out of the way)",
    # -- 气泡
    "新作业": "New assignment",
    "即将截止": "Due soon",
    "快上课了": "Class soon",
    "专注开始 · 25 分钟": "Focus started · 25 min",
    "专注结束": "Focus finished",
    "还没有数据，先刷新一次": "No data yet — refresh first",
    "已导出课表": "Timetable exported",
    "拒绝打开非 http(s) 链接：": "Refused to open a non-http(s) link: ",
    # -- 通用状态（kit）
    "尚未登录": "Not signed in",
    "登录已失效": "Session expired",
    "网络不通": "No network",
    "超时": "Timed out",
    # -- 主窗口
    "操作失败": "Action failed",
    "注意：这个操作不可撤销。": "This cannot be undone.",
    "确认插件操作": "Confirm plugin action",
    "确认执行": "Confirm",
    "打开本周课表": "Open this week's timetable",
    "装好了，但插件系统没起来": "Installed, but the plugin system did not start",
    "没能装好": "Could not install",
    "原因未知": "Reason unknown",
    "没能保存": "Could not save",
    "插件状态写不进磁盘（可能是主密钥不可用）。这次改动没有生效。":
        "The plugin state could not be written to disk (the master key may be "
        "unavailable). This change did not take effect.",
    "插件目录删不掉，可能还有程序占着它。":
        "The plugin folder cannot be deleted — another program may be using it.",
    "到插件中心把它启用，再回到这里": "Enable it in the plugin centre, then come back",
    "插件已停用": "Plugin is disabled",
    "未知原因": "Unknown reason",
    "重新拉一次 Canvas 与 AMS": "Fetch Canvas and AMS again",
    "页面": "Page",
    # -- 登录窗
    "用学校统一身份认证登录": "Sign in with the university SSO",
    "（AMS 课表）": "(AMS timetable)",
    "等待登录…密码不会离开这个窗口；如果登录页有「记住我」，勾选它可以延长免登录时间。":
        "Waiting for sign-in… your password never leaves this window. If the page "
        "offers “Remember me”, ticking it keeps you signed in for longer.",
    "我已完成登录": "I have signed in",
    # -- 课程页
    "\n自建日程（右键可删）": "\nYour own events (right-click to delete)",
    "没有删除": "Not deleted",
    "这条日程已经不在了。": "That event is already gone.",
    # -- 设置页
    "系统没能打开这个地址，可以手动复制：\n%s":
        "The system could not open this link — copy it manually://n%s",
    "未知错误": "Unknown error",
    "找不到安装包": "Installer not found",
    # -- 更新
    "地址不在允许的域里": "Address is outside the allowed domains",
    "跳转响应里没有 Location": "Redirect without a Location header",
    "跳转次数太多": "Too many redirects",
    "响应体超过大小上限": "Response is larger than the limit",
    "发布里没有校验值清单（SHA256SUMS.txt）":
        "The release has no checksum file (SHA256SUMS.txt)",
    "校验值文件的地址不可信": "The checksum file's address is not trusted",
    "校验值文件读取失败：%s": "Could not read the checksum file: %s",
    "更新包的签名校验不通过，已停止自动安装":
        "The update's signature did not verify — automatic install stopped",
    "读取发布信息时出错：%s": "Could not read the release: %s",
    "版本号不合法": "Invalid version number",
    "发布信息读取失败：%s": "Could not read the release: %s",
    "发布信息格式不对": "The release information is malformed",
    "发布信息里的版本标签与请求的不一致":
        "The release tag does not match the one requested",
    "GitHub 与签名清单给出的校验值不一致":
        "GitHub and the signed checksum file disagree",
    "发布方给出的下载地址不可信": "The download address is not trusted",
    "安装包大小异常，已拒绝自动下载":
        "The installer size looks wrong — automatic download refused",
    "发布方没有提供 sha256 校验值，已拒绝自动安装":
        "No sha256 checksum was published — automatic install refused",
    "下载地址不可信": "The download address is not trusted",
    "下载目录不可写：%s": "The download folder is not writable: %s",
    "下载被重定向到不可信的主机": "The download redirected to an untrusted host",
    "安装包超过大小上限，已拒绝下载": "The installer is too large — download refused",
    "安装包超过大小上限，已停止下载": "The installer is too large — download stopped",
    "安装包校验失败（sha256 不一致），已删除":
        "The installer failed its checksum and was deleted",
    "保存安装包失败：%s": "Could not save the installer: %s",
    "Canvas：未登录": "Canvas: not signed in",
    "AMS：未登录": "AMS: not signed in",
    "正常": "OK",
}

_TEMPLATES.update({
    "%s\n\n%s\n\n启动轨迹：\n%s\n":
        "%s\n\n%s\n\nStartup trace://n%s//n",
    "%s · 还剩 %d 分钟": "%s · %s min left",
    "%s · %d 分钟后上课": "%s · class in %s min",
    "今天 %d 节课": "%s classes today",
    "%d 个待交": "%s to submit",
    " · 要交 %d 项": " · %s to submit",
    " · 今天 %d 节课": " · %s classes today",
    "下一件 ": "Next ",
    "，最近一件 ": ", soonest is ",
    "专注 %02d:%02d · %s": "Focus %s:%s · %s",
    "%s · 25 分钟到了": "%s · 25 minutes are up",
    "已导出 %s": "Exported %s",
    "提交结果：%s": "Submission: %s",
    "周%s": "%s",
    "插件：%s": "Plugin: %s",
    # 「共 N 项」不进模板表：模板没法挑单复数，交给 _PATTERNS 里的 _item_count。
    "%s 的文件已经装好，但插件系统这次没能启动，它暂时不会出现。请重启本程序再看。":
        "%s installed, but the plugin system did not start this time, so it will "
        "not appear yet. Restart the app and look again.",
    "%s 的代码已经装好，但启用状态写不进磁盘（可能是主密钥不可用）。它暂时不会出现，"
    "请在卡片上点「启用」重试。":
        "%s is installed, but its enabled state could not be written to disk (the "
        "master key may be unavailable). It will not appear yet — press Enable on "
        "its card to retry.",
    "%s 的文件在，但加载不了：%s\n\n请到插件卡片上卸载后重装。":
        "%s is on disk but could not be loaded: %s\n\nUninstall it from its card "
        "and install it again.",
    "加载失败：%s": "Load failed: %s",
    "读不到插件状态：%s": "Could not read the plugin state: %s",
    "%s\n\n插件代码在本程序内运行，只导入你信任的来源。":
        "%s\n\nPlugin code runs inside this app — only install sources you trust.",
    "已保存 %d 个 PDF 到 %s": "Saved %s PDFs to %s",
    "编译失败：%s": "Build failed: %s",
    "自建日程%s": "Your event%s",
    "校验值文件读取失败（HTTP %d）": "Could not read the checksum file (HTTP %s)",
    "发布信息读取失败（HTTP %d）": "Could not read the release (HTTP %s)",
    "下载失败：%s": "Download failed: %s",
    "下载失败（HTTP %d）": "Download failed (HTTP %s)",
    "下载不完整（%d / %d 字节）": "Incomplete download (%s / %s bytes)",
    "AMS：今天 %d 节": "AMS: %s lessons today",
})


_MORE.update({
    "装好了，但没能启用": "Installed, but it could not be enabled",
    "下载仓库里的 LaTeX 源码并在本机编译；需要 TeX Live（xelatex）":
        "Download the LaTeX sources from the repo and build them locally; "
        "needs TeX Live (xelatex)",
    "发布里没有校验值清单（SHA256SUMS.txt）":
        "The release has no checksum file (SHA256SUMS.txt)",
    # -- 登录窗状态
    "还在等待 Canvas 登录完成…": "Still waiting for Canvas sign-in…",
    "会话已拿到但尚未登录成功，请在这个窗口里完成登录…":
        "The session is here but sign-in is not complete — finish it in this window…",
    "已到 AMS，但会话还没生效，完成登录后会自动继续…":
        "Reached AMS, but the session is not active yet — sign-in continues automatically.",
    "还在等待 AMS 登录完成…": "Still waiting for AMS sign-in…",
    "登录页没能加载出来，请关闭本窗口再试一次。":
        "The sign-in page didn't load. Close this window and try again.",
    "ams 复用登录超时，先只保存 Canvas":
        "AMS reuse timed out — saving the Canvas session only",
    # -- 文件处理结果
    "平均": "Average",
    "已规范化": "Normalised",
    "（无标题）": "(untitled)",
    "视频": "Video",
    "代码": "Code",
    # -- 日程 / 网络 / 凭据
    "日程文件读不出来": "The schedule file could not be read",
    "日程文件内容已损坏": "The schedule file is damaged",
    "日程文件结构不对": "The schedule file has an unexpected shape",
    "标题不能为空": "The title cannot be empty",
    "日期不合法": "Invalid date",
    "时间不合法": "Invalid time",
    "结束时间要晚于开始时间": "The end must be later than the start",
    "无法解析": "cannot be resolved",
    "没有可用 IP": "no usable IP",
    "指向非公网地址，已拒绝": "points to a non-public address — refused",
    "DPAPI 只在 Windows 上可用": "DPAPI is only available on Windows",
})

_TEMPLATES.update({
    # -- 启动 / 托盘
    "启动失败：%s": "Startup failed: %s",
    "晚星看板没能启动。\n\n%s: %s\n\n诊断文件：%s\n请把诊断文件发给开发者，或稍后重试。":
        "Vesper Board could not start.\n\n%s: %s\n\nDiagnostics: %s\n"
        "Send that file to the developer, or try again later.",
    " · 今天 %d 节课": " · %s classes today",
    # -- 更新
    "校验值清单里没有 %s 的 sha256": "The checksum file has no sha256 for %s",
    "读取发布信息时出错：%s": "Error while reading the release: %s",
    "发布信息读取失败：%s": "Could not read the release: %s",
    "发布信息读取失败（HTTP %d）": "Could not read the release (HTTP %s)",
    "校验值文件读取失败：%s": "Could not read the checksum file: %s",
    "校验值文件读取失败（HTTP %d）": "Could not read the checksum file (HTTP %s)",
    "下载目录不可写：%s": "The download folder is not writable: %s",
    "下载失败（HTTP %d）": "Download failed (HTTP %s)",
    "下载不完整（%d / %d 字节）": "Incomplete download (%s / %s bytes)",
    "保存安装包失败：%s": "Could not save the installer: %s",
    # -- 文件处理
    "成功 %d": "%s ok", "失败 %d": "%s failed", "跳过 %d": "%s skipped",
    "执行中断：%s": "Run interrupted: %s",
    "未知的步骤类型：%s": "Unknown step type: %s",
    "缩放 %d%%": "Scale %s%%",
    "不是合法的 JSON：%s": "Not valid JSON: %s",
    "模式 %s 的步骤不是数组": "Steps of mode %s are not a list",
    "%s 等 %d 步": "%s and %s more steps",
    "峰值 → %.1f dB": "Peak → %s dB",
    "--- 第 %d 页%s ---": "--- Page %s%s ---",
    "，目标 ≤ %s": ", target ≤ %s",
    "  等": "  etc.",
    "替换 %d 处": "%s replacements",
    "编码 %s → %s": "Encoding %s → %s",
    # -- 日程
    "%s，为免覆盖原有日程，这次没有写入":
        "%s — nothing was written, to avoid overwriting your existing events",
    "日程数量已达上限（%d 条）": "You have reached the event limit (%s)",
    "日程数量已达上限（%d 条），先删几条再加":
        "You have reached the event limit (%s) — delete a few first",
    # -- 网络 / 凭据 / 设置
    "系统凭据服务写入失败：%s": "The system credential store refused the write: %s",
    "设置暂时无法保存：%s": "Settings could not be saved: %s",
    # -- 时间与提醒
    "%d 分钟后": "in %s min", "%d 小时后": "in %s h", "%d 天后": "in %s d",
})


_MORE.update({
    # -- 文件处理：规则与校验
    "filter 必须是一个对象": "filter must be an object",
    "step.params 必须是对象": "step.params must be an object",
    "步骤必须是对象": "Each step must be an object",
    "规则文件必须是一个对象": "The rule file must be an object",
    "规则里没有任何步骤": "The rule has no steps",
    "规则里有重复的步骤 id": "The rule has duplicate step ids",
    "规则里没有任何模式": "The rule has no modes",
    "整体响度 -16 LUFS": "Loudness -16 LUFS",
    " 等": " etc.",
    # -- 数据层
    "上课": "In class",
    "网络不通：": "No network: ",
    "AMS 登录已失效（请求被重定向到登录页）":
        "AMS session expired (redirected to the sign-in page)",
    "AMS 登录已失效（返回的不是 JSON，可能被重定向到登录页）":
        "AMS session expired (response was not JSON — likely the sign-in page)",
    "AMS 返回错误": "AMS returned an error",
    "AMS 返回 ": "AMS returned ",
    "（已归档）": "(archived)",
    "Canvas 请求地址不合法": "Invalid Canvas request address",
    "拒绝向 Canvas 之外的地址发送登录凭据":
        "Refused to send the Canvas token to another host",
    "Canvas 重定向次数过多": "Too many Canvas redirects",
    "Canvas 对写入请求返回了重定向，已拒绝继续携带登录凭据":
        "Canvas redirected a write request — stopped carrying the token",
    "Canvas 返回了没有目标地址的重定向": "Canvas redirect without a destination",
    "Canvas 返回了不安全的重定向，已拒绝携带登录凭据":
        "Canvas redirected somewhere unsafe — token not sent",
    "登录已失效，请在设置里重新登录 Canvas":
        "Session expired — sign in to Canvas again in Settings",
    "Canvas 返回 ": "Canvas returned ",
    "课程 ": "Course ",
    "(未命名作业)": "(untitled assignment)",
    "(无标题公告)": "(untitled announcement)",
    "文件 ": "File ",
    "下载重定向缺少 Location": "Download redirect without a Location header",
    "下载重定向次数过多": "Too many download redirects",
    "附件地址不是 https，已拒绝": "Attachment address is not https — refused",
    "下载失败：HTTP ": "Download failed: HTTP ",
    "附件大小超过允许的上限，已拒绝下载":
        "The attachment is larger than allowed — download refused",
    "附件超过允许的大小，已中止下载":
        "The attachment exceeded the allowed size — download stopped",
    "上传": "Upload",
    "Canvas 未返回上传地址": "Canvas did not return an upload address",
    "Canvas 返回的上传地址不合法": "Canvas returned an invalid upload address",
    "Canvas 返回的上传地址不是 https，已拒绝":
        "Canvas returned a non-https upload address — refused",
    "对象存储拒绝了上传（签名可能已过期），请重试":
        "Object storage refused the upload (the signature may have expired) — try again",
    "上传成功后 Canvas 返回了外部回调地址，已拒绝携带登录凭据访问":
        "Canvas returned an external callback after the upload — token not sent",
    "没有选择文件": "No file selected",
    "所有课程的作业都没拉到：%s": "Could not load assignments for any course: %s",
    "创建上传失败：%s": "Could not start the upload: %s",
    "上传确认失败：%s": "Could not confirm the upload: %s",
    "文件上传失败：%s": "Upload failed: %s",
    "提交失败：": "Submission failed: ",
    # -- 主进程状态
    "提交时出错，详情见日志": "Something went wrong while submitting — see the log",
    "刷新异常：": "Refresh error: ",
    "意外错误：": "Unexpected error: ",
    "尚未设置 Canvas 访问令牌": "No Canvas token yet",
    "尚未登录 Canvas": "Canvas is not signed in",
    "尚未登录 AMS": "AMS is not signed in",
    "AMS: 会话已自动续期": "AMS: session renewed automatically",
    "AMS: 登录已过期，已自动续期": "AMS: session expired and was renewed",
    "（沿用上次课表）": "(keeping the previous timetable)",
    "AMS: 课表已更新": "AMS: timetable updated",
    "成绩: ": "Grades: ",
    "公告: ": "Announcements: ",
    "AMS 通知: ": "AMS notices: ",
    "AMS 下一节: ": "AMS next lesson: ",
    "已下载到 ": "Downloaded to ",
    "已提交：": "Submitted: ",
    " 个文件）": " files)",
    # -- 加密
    "钥匙串写入失败，拒绝把主密钥降级为明文":
        "The keychain write failed — refusing to fall back to a plaintext key",
    "钥匙串里没有主密钥，本次不重建密钥":
        "No master key in the keychain — not generating a new one this time",
    "钥匙串里的主密钥格式不对": "The keychain key has an unexpected format",
    "钥匙串里的主密钥长度不对": "The keychain key has an unexpected length",
    "主密钥长度不对": "The master key has an unexpected length",
    "主密钥格式与本平台不符，本次不重建密钥":
        "The master key does not match this platform — not regenerating it",
    "明文主密钥格式不对": "The plaintext key has an unexpected format",
    "明文主密钥长度不对": "The plaintext key has an unexpected length",
    "不是本程序的密文": "Not a ciphertext from this app",
    "密文校验失败（被改过，或密钥不是这一把）":
        "The ciphertext failed verification (edited, or a different key)",
    # -- LaTeX 构建
    "GitHub 返回了不安全的下载地址": "GitHub returned an unsafe download address",
    "GitHub 返回了不合法的下载地址": "GitHub returned an invalid download address",
    "GitHub 返回了不合法的端口": "GitHub returned an invalid port",
    "正在下载源码…": "Downloading sources…",
    "仓库不存在，或不是公开仓库（GitHub 返回 404）":
        "The repository does not exist or is private (GitHub 404)",
    "GitHub 拒绝访问（可能触发了限流），稍后再试":
        "GitHub refused the request (rate limit?) — try again later",
    "源码包超过 200 MB，已停止": "The source archive is over 200 MB — stopped",
    "GitHub 返回的不是有效的 zip": "GitHub did not return a valid zip",
    "编译完了，但没有生成 %s.pdf": "The build finished but produced no %s.pdf",
    "仓库名不合法": "Invalid repository name",
    "本机没有 xelatex，无法编译。请先安装 TeX Live（Windows）或 MacTeX（macOS），再回来试。":
        "xelatex is not installed, so nothing can be built. Install TeX Live "
        "(Windows) or MacTeX (macOS) and try again.",
    "正在解压源码…": "Extracting sources…",
    "仓库里没有找到带 \\documentclass 的 .tex 文件":
        "No .tex file with \\documentclass was found in the repository",
})

_TEMPLATES.update({
    "未知的步骤类型：%s": "Unknown step type: %s",
    "日程数量已达上限（%d 条）": "You have reached the event limit (%s)",
    "GitHub 把下载重定向到了未授权的主机：%s":
        "GitHub redirected the download to an unauthorised host: %s",
    "GitHub 返回 HTTP %d": "GitHub returned HTTP %s",
    "下载源码失败：%s": "Could not download the sources: %s",
    "编译 %s 超时（超过 %d 秒）": "Building %s timed out (over %s s)",
    "正在编译 %s（第 %d 遍）…": "Building %s (pass %s)…",
    "编译 %s 失败%s": "Could not build %s%s",
    "读不到生成的 PDF：%s": "Could not read the generated PDF: %s",
    "生成的文件不是 PDF：%s": "The generated file is not a PDF: %s",
    "找到 %d 个文档，开始编译…": "Found %s documents — building…",
    "已生成 %s": "Built %s",
})


_MORE.update({
    "交：": "Due: ",
    "[图片] ": "[image] ",
    # -- 插件：安装与目录
    "审计日志不可写，已拒绝执行本次写操作":
        "The audit log is not writable — this write was refused",
    "写操作必须带一个可执行的 run": "A write must carry an executable run",
    "没有这张待确认的卡片（可能已取消、已过期或已执行）":
        "That confirmation card is gone (cancelled, expired or already run)",
    "这张卡片已过期，请让插件重新提出":
        "That card has expired — ask the plugin to propose it again",
    "插件 id 不合法": "Invalid plugin id",
    "插件源目录不存在": "The plugin source folder does not exist",
    "完整性记录写不进磁盘，插件不会被加载":
        "The integrity record could not be written, so the plugin will not load",
    "插件 id 不一致": "Plugin id does not match",
    "插件源目录不在随包目录里": "The source folder is not inside the bundled catalog",
    "目录里的版本并不比已装的新": "The catalog version is not newer than the installed one",
    "插件目录不在用户插件目录里": "The plugin folder is not inside the user plugin folder",
    "插件还没有安装，不能更新": "The plugin is not installed, so it cannot be updated",
    "插件目录正被占用，关掉正在使用它的程序后再试":
        "The plugin folder is in use — close whatever is using it and try again",
    "完整性记录写不进磁盘，已回滚到旧版本":
        "The integrity record could not be written — rolled back to the old version",
    "完整性记录写不进磁盘，旧版本也没能还原，请卸载后重装":
        "The integrity record could not be written and the old version could not "
        "be restored — uninstall and install again",
    "process 插件由进程宿主加载，不走这条路":
        "Process plugins are loaded by the process host, not this path",
    "插件目录里还有清不掉的字节码缓存，拒绝执行":
        "The plugin folder still has bytecode caches that cannot be removed — refused",
    "插件目录里有清不掉的字节码缓存（可能指向目录之外），已拒绝加载":
        "The plugin folder has bytecode caches that cannot be removed (possibly "
        "pointing outside it) — refused",
    "没有这个插件的完整性记录（不是从安装界面装的，或记录已丢失）":
        "No integrity record for this plugin (not installed from the UI, or lost)",
    "插件文件与安装记录不一致，已拒绝加载":
        "The plugin files do not match the install record — refused",
    "process 插件暂不支持：需要独立进程宿主":
        "Process plugins are not supported yet — they need a separate process host",
    "read_view 必须返回 dict": "read_view must return a dict",
    # -- 运行时
    "API 限流": "API rate limit",
    "连不上 GitHub：%s": "Could not reach GitHub: %s",
    "下载地址不是 https，已停止：%s": "The download address is not https — stopped: %s",
    "下载地址指向了 GitHub 之外的主机（%s），已停止":
        "The download address points outside GitHub (%s) — stopped",
    "下载地址的端口看不懂：%s": "The download address has an unreadable port: %s",
    "下载地址重定向次数太多，已停止": "Too many download redirects — stopped",
    "下载内容超过上限，已停止": "The download exceeded the limit — stopped",
    "下载不完整（%d/%d 字节）": "Incomplete download (%s/%s bytes)",
    "校验清单太大，已停止": "The checksum file is too large — stopped",
    "压缩包条目太多（%d），已停止": "The archive has too many entries (%s) — stopped",
    "压缩包里有空文件名": "The archive contains an empty file name",
    "压缩包里的文件名含 NUL": "An archive entry name contains NUL",
    "压缩包里有 Windows 保留名：%s": "The archive contains a Windows reserved name: %s",
    "压缩包里有不安全的路径：%s": "The archive contains an unsafe path: %s",
    "压缩包里的文件名含冒号：%s": "An archive entry name contains a colon: %s",
    "压缩包里含符号链接：%s": "The archive contains a symlink: %s",
    "解压后体积超过上限，已停止": "The extracted size exceeds the limit — stopped",
    "下载的文件不是有效的 zip：%s": "The download is not a valid zip: %s",
})

_TEMPLATES.update({
    "主密钥文件读不出来（%s），本次不重建密钥":
        "The master key file could not be read (%s) — not regenerating it",
    "主密钥解不开（%s），本次不重建密钥":
        "The master key could not be decrypted (%s) — not regenerating it",
    "明文主密钥读不出来（%s），本次不重建密钥":
        "The plaintext key could not be read (%s) — not regenerating it",
    "%s 本次解不开，拒绝用新内容覆盖":
        "%s could not be decrypted this time — refusing to overwrite it",
    "%s 正在准备中，请等它完成再试。": "%s is still being prepared — wait for it to finish",
    "复制运行时失败：%s": "Could not copy the runtime: %s",
    "%s 没有提供当前系统的版本": "%s has no build for this platform",
    "%s 已被插件 %s 占用（依赖 id 都是 %s）。请先卸载那个插件，或让两个插件改用不同的 id。":
        "%s is already used by plugin %s (both depend on %s). Uninstall that "
        "plugin, or give the two different ids.",
    "建不了运行时目录：%s": "Could not create the runtime folder: %s",
    "清单没有为 %s 提供校验摘要，为安全已停止。":
        "The manifest has no checksum for %s — stopped for safety.",
    "%s 的下载文件校验不通过（SHA256 不一致），已丢弃，请重试。":
        "%s failed its checksum (SHA256 mismatch) and was discarded — try again.",
    "压缩包里没有找到 %s": "%s was not found in the archive",
    "%s 的文件已经解压，但程序没有回应 %s，看起来不能用。":
        "%s was extracted but %s does not respond, so it does not look usable.",
    "准备 %s 失败：%s": "Could not prepare %s: %s",
    "%s 的最新版本里没有匹配 %s 的文件": "The latest %s release has no asset matching %s",
    "发布页里没有校验清单（%s），为安全已停止":
        "The release has no checksum file (%s) — stopped for safety",
    "找不到 %s 的发布页（仓库名可能变了）":
        "Could not find the release page for %s (the repo may have been renamed)",
    "GitHub 返回的内容看不懂：%s": "Could not make sense of GitHub's response: %s",
    "打不开 %s 的发布页：HTTP %d": "Could not open the release page for %s: HTTP %s",
    "认不出 %s 的最新版本号": "Could not work out the latest version of %s",
    "读发布资源失败：%s": "Could not read the release assets: %s",
    "读发布资源失败：HTTP %d": "Could not read the release assets: HTTP %s",
    "%s 的发布页里没有可下载的文件": "The %s release has no downloadable files",
    "校验清单下载失败：%s": "Could not download the checksum file: %s",
    "校验清单下载失败：HTTP %d": "Could not download the checksum file: HTTP %s",
    "校验清单里没有 %s 的摘要": "The checksum file has no digest for %s",
    "文件太大（%.0f MB），已停止": "The file is too large (%s MB) — stopped",
    "插件 id %r 与宿主数据文件冲突，请换一个":
        "Plugin id %r collides with a host data file — pick another",
    "插件没加载：%s": "The plugin is not loaded: %s",
    "插件 %s 没有实现 read_view": "Plugin %s does not implement read_view",
    "插件 %s 没有实现 run_command": "Plugin %s does not implement run_command",
    "找不到入口文件 %s（或 %s）": "Entry file %s (or %s) not found",
    "入口文件无法加载：%s": "Could not load the entry file: %s",
    "%s 已经装过了，先卸载再导入": "%s is already installed — uninstall it first",
    "装不进去：%s": "Could not install: %s",
    "这个插件的完整性记录没能写下来，它不会被加载（详见日志）":
        "The integrity record for this plugin could not be written, so it will "
        "not load (see the log)",
    "包里有空路径": "The package contains an empty path",
    "路径里有 NUL 字符": "A path contains a NUL character",
    "路径里有反斜杠：%s": "A path contains a backslash: %s",
    "路径里有冒号：%s": "A path contains a colon: %s",
    "路径是绝对路径：%s": "A path is absolute: %s",
    "路径里有 .. 或空段：%s": "A path contains .. or an empty segment: %s",
    "路径里有 Windows 保留名：%s": "A path uses a Windows reserved name: %s",
    "路径以空格或点结尾：%s": "A path ends with a space or a dot: %s",
    "目录层数超过 %d：%s": "Too many folder levels: %s",
    "包里找不到 %s（要么平铺在根上，要么放在唯一一层文件夹里）":
        "%s was not found in the package (put it at the root, or inside a single folder)",
    "压缩包有 %d MB，超过上限 %d MB": "The archive is %s MB, over the %s MB limit",
    "这不是一个能读的 zip：%s": "This is not a readable zip: %s",
    "压缩包是空的": "The archive is empty",
    "包里有 %d 个文件，超过上限 %d": "The package has %s files, over the %s limit",
    "包里有加密条目：%s": "The package contains an encrypted entry: %s",
    "包里有符号链接：%s": "The package contains a symlink: %s",
    "解压后超过 %d MB，拒绝导入": "Extracted size is over %s MB — import refused",
    "包里的路径跑出了目录：%s": "A path in the package escapes the folder: %s",
    "解出来的包里没有 %s": "The extracted package has no %s",
    "包里缺少入口文件 %s": "The package is missing its entry file %s",
    "清单不合法：%s": "Invalid manifest: %s",
    "解压失败：%s": "Extraction failed: %s",
    "解压失败：%s%s": "Extraction failed: %s%s",
    "插件 id 不合法：%r": "Invalid plugin id: %r",
})


_MORE.update({
    # -- 清单校验（插件的 manifest.toml）
    "清单必须是一个表": "The manifest must be a table",
    "requires 必须是数组（[[requires]]）": "requires must be an array ([[requires]])",
    "requires 里每一项都必须是表": "Each requires entry must be a table",
    "清单里没有为 %s 提供校验摘要": "The manifest has no checksum for %s",
    "访问网络：%s": "Reach the network: %s",
    "使用统一认证登录：%s": "Sign in with the university SSO: %s",
    "读取该校内域的登录会话：%s": "Read the sign-in session for %s",
    "执行写操作（每次都要你确认）：%s": "Run write actions (you confirm each one): %s",
    "读取你选择的文件": "Read the files you pick",
    # -- 认证
    "认证服务返回重定向，已拒绝跟随": "The auth service redirected — not followed",
    "OIDC issuer 必须是 https": "The OIDC issuer must be https",
    "OIDC issuer 不允许携带用户名/密码": "The OIDC issuer must not carry a username/password",
    "OIDC issuer 只允许标准 https 端口（443）":
        "The OIDC issuer must use the standard https port (443)",
    "OIDC 配置不是对象": "The OIDC configuration is not an object",
    "OIDC endpoint 不在 issuer 同源下": "The OIDC endpoint is not on the issuer's origin",
    "没有可用的刷新令牌，请重新登录": "No refresh token — sign in again",
    "认证服务返回的 expires_in 无法解析": "The auth service returned an unreadable expires_in",
    "认证服务没有返回 access_token": "The auth service returned no access_token",
    "未登录或登录已过期": "Not signed in, or the session expired",
    "OIDC 只允许 GET / POST": "OIDC allows GET / POST only",
    "path 必须是以 / 开头的相对路径": "path must be a relative path starting with /",
    "OIDC 接口返回重定向，已拒绝跟随": "The OIDC endpoint redirected — not followed",
    "登录已过期": "Session expired",
    "OIDC 接口返回的不是 JSON": "The OIDC endpoint did not return JSON",
    "未配置服务账号（IAM_SERVICE_CLIENT_ID / IAM_SERVICE_CLIENT_SECRET）":
        "No service account configured (IAM_SERVICE_CLIENT_ID / IAM_SERVICE_CLIENT_SECRET)",
    "OIDC 配置里缺 platform 代码": "The OIDC configuration has no platform code",
    "没有这个认证后端：%s": "No such auth backend: %s",
    # -- 知识库（Drawer）
    "没有可用的 Drawer 数据源": "No Drawer data source is available",
    "Catalog 必须是对象": "The catalog must be an object",
    "（没有概览）": "(no overview)",
    "上游仓库没有提供 README。": "The upstream repository has no README.",
    "上游仓库没有提供 Contributing。": "The upstream repository has no Contributing guide.",
    "上游仓库没有提供 License。": "The upstream repository has no license.",
    " · 链接不可用": " · link unavailable",
    "知识库": "Knowledge base",
    "插件还没初始化": "The plugin is not initialised yet",
    "Drawer 暂时不可用；联网后重试": "Drawer is unavailable right now — try again when online",
    "Drawer 里还没有可显示的条目": "Drawer has nothing to show yet",
    "（正在使用 search-index 兼容数据）": "(using search-index compatible data)",
    "图片压到 1 MB 以下": "Compress images under 1 MB",
    "系统没能打开这个地址，可以手动复制：\n%s":
        "The system could not open this link — copy it manually://n%s",
})

_TEMPLATES.update({
    "%s: 响应超过上限或中途断开": "%s: the response was too large or was cut off",
    "%s: 不是 JSON": "%s: not JSON",
    "缓存写入失败：%s": "Could not write the cache: %s",
    "Drawer 已同步：%d 条资料，来源 %s": "Drawer synced: %s entries from %s",
    "不支持的 Catalog 版本：%r": "Unsupported catalog version: %r",
    "Catalog 条目过多（%d）": "Too many catalog entries (%s)",
    "重复的资源 ID：%s": "Duplicate resource id: %s",
    "刷新失败：%s": "Refresh failed: %s",
    "已刷新 %d 条资料": "Refreshed %s entries",
    # -- 清单校验
    "%s 不能为空（压缩包内的相对路径）": "%s cannot be empty (a path inside the archive)",
    "%s 必须是压缩包内的相对路径：%s": "%s must be a relative path inside the archive: %s",
    "%s 不能包含冒号：%s": "%s cannot contain a colon: %s",
    "%s 不能包含 ..：%s": "%s cannot contain ..: %s",
    "requires 的 id 不合法：%r": "Invalid requires id: %r",
    "requires 的 id 不能以点或空格结尾：%r": "A requires id cannot end with a dot or space: %r",
    "requires 的 id 重复：%s": "Duplicate requires id: %s",
    "requires.%s 的 provider 只能是 %s": "requires.%s provider must be %s",
    "requires.%s 的 repo 必须是 owner/name：%r": "requires.%s repo must be owner/name: %r",
    "requires.%s 缺少 asset（要下载哪个文件）": "requires.%s has no asset (which file to download)",
    "requires.%s 的 url 必须是 https 地址": "requires.%s url must be https",
    "requires.%s 的 probe 参数不合法": "requires.%s has an invalid probe argument",
    "requires.%s 的平台不受支持：%s": "requires.%s platform is not supported: %s",
    "requires.%s 的 exclude 只能是文件名模式：%r":
        "requires.%s exclude must be a file-name pattern: %r",
    "requires.%s 的 sha256 必须是 64 位十六进制":
        "requires.%s sha256 must be 64 hex characters",
    "%s 必须是字符串数组": "%s must be an array of strings",
    "%s 里的域名不合法：%s": "%s contains an invalid domain: %s",
    "%s 必须是完整域名（至少两段）：%s": "%s must be a full domain (at least two labels): %s",
    "%s 不能授权公共后缀 %s（会覆盖整片域名）；请写具体域名，需要精确匹配时用 =%s":
        "%s cannot grant the public suffix %s (that covers a whole domain); name "
        "a specific domain, or use =%s for an exact match",
    "%s 不接受 IP 地址：%s": "%s does not accept IP addresses: %s",
    "id 不合法：%r（小写字母数字，点/横线/下划线）":
        "Invalid id: %r (lowercase letters and digits, dots/dashes/underscores)",
    "id 不能以点或空格结尾：%r": "An id cannot end with a dot or space: %r",
    "id %r 是宿主保留名，请换一个（建议反向域名）":
        "The id %r is reserved by the host — pick another (a reversed domain works well)",
    "api 版本 %r 不受支持（宿主是 %d）": "API version %r is not supported (host is %s)",
    "kind 只能是 %s": "kind must be %s",
    "process 插件必须写 entry（可执行文件）": "A process plugin must declare entry (an executable)",
    "inproc 的 entry 必须是模块名": "An inproc entry must be a module name",
    "permissions 必须是表": "permissions must be a table",
    "permissions.files 只能是 none / read": "permissions.files must be none / read",
    "写动作码不合法：%s": "Invalid write action code: %s",
    "views 里每一项都必须是表": "Each views entry must be a table",
    "视图 id 重复或为空：%r": "A view id is duplicated or empty: %r",
    "视图 %s 的 kind 不受支持：%s": "View %s has an unsupported kind: %s",
    "视图 %s 的 order 必须是整数": "View %s order must be an integer",
    "commands 里每一项都必须是表": "Each commands entry must be a table",
    "命令 id 重复或为空：%r": "A command id is duplicated or empty: %r",
    "命令 %s 的 keys 必须是字符串数组": "Command %s keys must be an array of strings",
    "读不了清单 %s：%s": "Could not read the manifest %s: %s",
    # -- API / 认证
    "只允许 https：%s": "Only https is allowed: %s",
    "URL 不允许携带用户名/密码：%s": "A URL must not carry a username/password: %s",
    "域名不合法：%s": "Invalid domain: %s",
    "端口不合法：%s": "Invalid port: %s",
    "只允许标准 https 端口（443）：%s": "Only the standard https port (443) is allowed: %s",
    "拒绝访问 %s：%s": "Refused to reach %s: %s",
    "这个插件没有访问 %s 的权限": "This plugin is not allowed to reach %s",
    "重定向到其他来源已拒绝：%s": "Refused a redirect to another origin: %s",
    "重定向次数过多": "Too many redirects",
    "这个插件没有 %s 的认证权限": "This plugin has no auth permission for %s",
    "这个插件没有声明 oidc:%s": "This plugin does not declare oidc:%s",
    "这个插件没有声明写动作 %s": "This plugin does not declare the write action %s",
    "OIDC issuer 端口不合法：%s": "The OIDC issuer has an invalid port: %s",
    "取 OIDC 配置失败：%s": "Could not fetch the OIDC configuration: %s",
    "OIDC 配置里没有 %s": "The OIDC configuration has no %s",
    "认证被拒绝（%s）": "Sign-in was refused (%s)",
    "换取令牌失败：%s": "Could not exchange the token: %s",
    "这个 OIDC 路径不允许 POST：%s": "This OIDC path does not allow POST: %s",
    "OIDC 请求失败：%s": "OIDC request failed: %s",
    "OIDC 接口返回 %s": "The OIDC endpoint returned %s",
    "读取账号信息失败：%s": "Could not read the account: %s",
    "取服务令牌失败：%s": "Could not get a service token: %s",
    "授权检查失败：%s": "Authorisation check failed: %s",
    "没有可用于 %s 的会话": "No session available for %s",
    "压缩包里含符号链接：%s": "The archive contains a symlink: %s",
    "压缩包条目太多（%d），已停止": "The archive has too many entries (%s) — stopped",
    "下载的文件不是有效的 zip：%s": "The download is not a valid zip: %s",
    "下载不完整（%d/%d 字节）": "Incomplete download (%s/%s bytes)",
    "连不上 GitHub：%s": "Could not reach GitHub: %s",
    "下载地址不是 https，已停止：%s": "The download address is not https — stopped: %s",
    "下载地址指向了 GitHub 之外的主机（%s），已停止":
        "The download address points outside GitHub (%s) — stopped",
    "下载地址的端口看不懂：%s": "The download address has an unreadable port: %s",
    "压缩包里有不安全的路径：%s": "The archive contains an unsafe path: %s",
    "压缩包里的文件名含冒号：%s": "An archive entry name contains a colon: %s",
    "压缩包里有 Windows 保留名：%s": "The archive contains a Windows reserved name: %s",
})

# 带参数的词条写进了 `_MORE` 也不要紧：这里统一挪进模板表，
# 免得以后再把 `%s` 句子写错地方（写错了就只有原文，看着像漏翻）。
for _key in [k for k in list(_MORE) if _ARGS.search(k)]:
    _TEMPLATES.setdefault(_key, _MORE.pop(_key))


# 地址校验：`%s地址…` 那种写法会让 `%s` 吃到「不接受 IP 地址」里的“地址”，
# 结果拼出「The 下载 address is 不是 https…」。改成按动作写死两套句子。
_ADDRESS = {
    "下载": "download", "上传": "upload",
}
for _zh, _en in _ADDRESS.items():
    _MORE.update({
        "%s地址不合法" % _zh: "The %s address is invalid" % _en,
        "%s地址非 https，已拒绝" % _zh: "The %s address is not https — refused" % _en,
        "%s地址不允许携带用户名/密码" % _zh:
            "The %s address must not carry a username/password" % _en,
        "%s地址端口不合法" % _zh: "The %s address has an invalid port" % _en,
        "%s地址只允许标准 https 端口" % _zh:
            "The %s address must use the standard https port" % _en,
        "%s地址缺少主机名" % _zh: "The %s address has no host name" % _en,
    })

_TEMPLATES.update({
    "%s地址指向非公网地址，已拒绝：%s": "The address points to a non-public host — refused: %s",
    "%s 已经装过了": "%s is already installed",
    "目录层数超过 %d：%s": "Too many folder levels (%s): %s",
    "%s 不接受 IP 地址：%s": "%s does not accept IP addresses: %s",
})
_MORE.update({
    "Catalog.entries 必须是数组": "Catalog.entries must be an array",
    "PluginSession 在构造后不可修改：%s": "PluginSession is immutable after construction: %s",
})


_MORE.update({
    "HostAPI 的权限范围在构造后就固定了，不能改 %r":
        "HostAPI scopes are fixed at construction and cannot change: %r",
    "HostAPI 的字段不能删除：%r": "HostAPI fields cannot be deleted: %r",
    "插件 API 不暴露宿主内部对象 %r；请使用 get()/session_for()/oidc_request()/propose()":
        "The plugin API does not expose host internals (%r) — use "
        "get()/session_for()/oidc_request()/propose()",
    "oidc_request 只支持无 body 的 GET；写操作请走 propose()":
        "oidc_request only supports bodyless GET — send writes through propose()",
    "propose 需要一个可调用的执行函数": "propose needs a callable to run",
})

_TEMPLATES.update({
    "PluginSession 在构造后不可修改：%s":
        "PluginSession is immutable after construction: %s",
    "插件不能直接发 OIDC %s 请求；写操作请走 propose()":
        "A plugin cannot send OIDC %s requests directly — send writes through propose()",
})


_TEMPLATES.update({
    "%s地址不合法": "The %s address is invalid",
    "%s地址非 https，已拒绝": "The %s address is not https — refused",
    "%s地址不允许携带用户名/密码": "The %s address must not carry a username/password",
    "%s地址端口不合法": "The %s address has an invalid port",
    "%s地址只允许标准 https 端口": "The %s address must use the standard https port",
    "%s地址缺少主机名": "The %s address has no host name",
})


# 再折一次：文件末尾还有几批 `_MORE.update`（HostAPI、地址校验），
# 它们是在上面那次折叠之后才加进来的，含 `%s` 的句子仍然留在精确表里，
# 填好参数的句子就永远查不到。
for _key in [k for k in list(_MORE) if _ARGS.search(k)]:
    _TEMPLATES.setdefault(_key, _MORE.pop(_key))
_SORTED_TEMPLATES = None


_TEMPLATES.update({
    "%s地址%s：%s": "The %s address is %s: %s",
    "%s地址指向非公网地址，已拒绝：%s":
        "The %s address points to a non-public host — refused: %s",
})


_MORE.update({
    "下载地址指向非公网地址，已拒绝：%s":
        "The download address points to a non-public host — refused: %s",
    "上传地址指向非公网地址，已拒绝：%s":
        "The upload address points to a non-public host — refused: %s",
})


_MORE.update({
    # 产品名中英同形：拆段翻译会拼成「Vesper Board · Vesper Board」。
    "晚星看板 · Vesper Board": "Vesper Board",
    "网络不通": "No network",
})

_TEMPLATES.update({
    "--- 第 %d 页%s ---": "--- Page %s%s ---",
    "：%s": ": %s",
})


_MORE.update({
    "所有课程的作业都没拉到": "Could not load assignments for any course",
})

_TEMPLATES.update({
    "--- 第 %d 页：%s ---": "--- Page %s: %s ---",
})
