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

_WEEKDAYS = {"一": "Mon", "二": "Tue", "三": "Wed", "四": "Thu",
             "五": "Fri", "六": "Sat", "日": "Sun", "天": "Sun"}

# 旧 i18n 表里的中文 → 英文
_BASE = {pair[0]: pair[1] for pair in i18n._TABLE.values()}

_EN = {
    "今天": "Today", "明天": "Tomorrow", "作业": "Homework", "课程": "Courses",
    "消息": "Messages", "设置": "Settings", "插件": "Plugins", "插件中心": "Plugins",
    "搜索…": "Search…",
    "搜索课程、作业、消息、设置，或直接输入动作":
        "Search courses, homework, messages, settings, or an action",
    "刷新": "Refresh", "刷新数据": "Refresh data", "同步": "Sync",
    "登录": "Sign in", "登出": "Sign out", "重新登录": "Sign in again",
    "登录 Canvas": "Sign in to Canvas", "登录 AMS": "Sign in to AMS",
    "正在续期登录…": "Renewing session…", "未登录": "Not signed in",
    "账号设置": "Account settings", "账号、外观、提醒、更新": "Account, appearance, reminders, updates",
    "账号": "Account", "常规": "General", "形象": "Character", "高级": "Advanced",
    "主题": "Theme", "语言": "Language", "外观": "Appearance",
    "窗口与外观": "Window & appearance", "大小": "Size",
    "人物背后的柔光": "Glow behind character", "右上角状态点": "Status dot",
    "角标内容": "Badge content", "悬浮球层级": "Ball layer",
    "显示悬浮球": "Show floating ball",
    "只控制悬浮球；主窗口始终是普通应用窗口。":
        "Only affects the floating ball; the main window stays a normal app window.",
    "关掉后主窗口和托盘继续工作，球不再出现。":
        "The main window and tray keep working; the ball stays hidden.",
    "拖动后立即应用到悬浮球。": "Applied to the ball immediately.",
    "默认关闭；打开后球后面会有一圈柔光。":
        "Off by default; adds a soft glow behind the character.",
    "有临期作业时显示红/橙点。": "Shows a red/orange dot when homework is due soon.",
    "刷新间隔": "Refresh interval",
    "后台拉取 Canvas / AMS 的频率。": "How often Canvas / AMS are fetched.",
    "开机自动启动": "Start with Windows",
    "登录 Windows 后在托盘里运行。": "Runs in the tray after you sign in to Windows.",
    "语言": "Language", "中文": "Chinese",
    "部分页面文案需要重启后完全生效。": "Some page text needs a restart to update.",
    "登录方式": "Sign-in method", "用内置窗口登录": "Use embedded login window",
    "推荐。密码只输在学校页面上，程序只保存会话 cookie。":
        "Recommended. The password is typed on the school page; only session cookies are stored.",
    "只有关闭内置登录时才需要手工粘贴。":
        "Only needed when embedded login is off.",
    "从浏览器开发者工具复制；同样只在关闭内置登录时使用。":
        "Copy from the browser devtools; also only used when embedded login is off.",
    "本机设置、归档、提醒和日志都加密保存。":
        "Settings, archive, reminders and logs are encrypted on this machine.",
    "检查更新": "Check for updates", "更新": "Updates", "版本": "Version",
    "打开下载页": "Open download page", "导出诊断日志": "Export diagnostic log",
    "日志默认是密文；只有导出时才解密。":
        "Logs are encrypted by default; only exported copies are decrypted.",
    "诊断日志": "Diagnostic log", "测试": "Test",
    "关于": "About",
    "数据": "Data", "显示范围": "Range",
    "「更早」阈值": "“Older” threshold", "「更晚」阈值": "“Later” threshold",
    "仅提醒、不用交的作业": "Reminders only (nothing to submit)",
    "逾期超过一周的作业": "Homework overdue by more than a week",
    "按截止时间排": "Sorted by due time",
    "待交清单、详情与提交": "Pending list, details and submission",
    "导出 .ics": "Export .ics", "导出课表": "Export timetable",
    "把本周课表和作业导出到下载目录。":
        "Export this week’s timetable and homework to Downloads.",
    "提醒": "Reminders", "上课提醒": "Class reminders", "每日早报": "Daily brief",
    "每天第一条刷新报今天几节课、几个截止。":
        "The first refresh each day reports today’s classes and deadlines.",
    "勿扰时段": "Quiet hours", "这段时间内不弹提醒。": "No reminders during this window.",
    "随包功能": "Bundled features", "已安装插件": "Installed plugins",
    "随包": "Bundled", "安装插件…": "Install plugin…", "浏览插件": "Browse plugins",
    "安装、权限与卸载": "Install, permissions and removal",
    "还没有安装插件": "No plugins installed",
    "图书馆、场地预约这些会做成插件，装完才出现在左栏。":
        "Library and room booking will be plugins; they appear in the sidebar after install.",
    "还没有插件": "No plugins yet", "启用": "Enable", "停用": "Disable",
    "卸载": "Uninstall", "process 暂不支持": "process mode not supported",
    "保存附件": "Save attachment", "下载": "Download", "开始下载…": "Downloading…",
    "打开": "Open", "查看": "View", "完成": "Done", "动作": "Action",
    "全部": "All", "通知": "Notices", "公告": "Announcements", "成绩": "Grades",
    "邮件": "Mail", "消息": "Messages",
    "全部标为已读": "Mark all read",
    "邮件、通知、公告与成绩": "Mail, notices, announcements and grades",
    "邮件、通知、公告与成绩，按时间排在一起":
        "Mail, notices, announcements and grades, ordered by time",
    "打开网页版邮箱": "Open webmail", "邮箱在网页版打开": "Mail opens in the browser",
    "邮件不进应用：未读与摘要等学校接口开放后再进来，回复和附件下载留在浏览器里，凭据不经过这个程序。":
        "Mail stays in the browser: unread counts and previews need a school API. "
        "Replies and attachments stay there; credentials never pass through this app.",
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
    "选择插件目录": "Choose plugin folder",
    "从左边选一条作业": "Pick homework on the left",
    "说明、附件、课程文件和提交都会显示在这里。":
        "Instructions, attachments, course files and submission appear here.",
    "附件": "Attachments", "课程文件": "Course files", "说明": "Instructions",
    "老师没有写说明。": "No instructions from the teacher.",
    "这个作业只能在 Canvas 网页里提交。": "This assignment can only be submitted on Canvas.",
    "在 Canvas 打开": "Open in Canvas",
    "已交": "Submitted", "已逾期": "Overdue", "进行中": "In progress",
    "正在进行": "In progress", "无截止时间": "No due date", "无标题": "Untitled",
    "本周课表": "This week", "本周没有课": "No classes this week",
    "本周 %d 节 · 今天 %d 节": "%d classes this week · %d today",
    "课表还没同步": "Timetable not synced", "连上 AMS 后，这里会按周显示。":
        "Connect AMS to see the week here.",
    "课表里没有明天的安排": "No classes tomorrow",
    "今天没有课": "No classes today", "今天没有课了": "No more classes today",
    "今天没课": "No classes today", "今天没有更多课": "No more classes today",
    "下一节": "Next", "现在": "Now", "第 %d 节": "Period %d",
    "第 %d 节 · %s": "Period %d · %s",
    "还没同步": "Not synced yet", "连上之后这里才有消息。":
        "Messages appear here once connected.",
    "这一类还没有内容": "Nothing in this category",
    "换个标签看看。": "Try another tab.",
    "没有匹配的条目": "No matches", "换个关键词，或清空搜索框。":
        "Try another keyword, or clear the search box.",
    "还没有插件": "No plugins yet",
    "这个插件没有界面": "This plugin has no UI",
    "它可能在后台提供数据，或者还没加载起来。":
        "It may provide data in the background, or it failed to load.",
    "插件没加载起来": "Plugin failed to load",
    "来自插件 %s": "From plugin %s",
    "没有内容": "No content",
    "没有待交作业": "Nothing to submit",
    "Canvas 里要求提交的作业会出现在这里。":
        "Assignments that require submission on Canvas appear here.",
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
    "插件索引还没接上：现在用「安装插件…」从本地目录装，装完会出现在左栏和上面的列表里。":
        "The plugin index is not connected yet. Use “Install plugin…” from a local folder; "
        "it will appear in the sidebar and list.",
    "插件会在主进程内以当前 Windows 用户的身份运行 Python 代码，权限 API 不等于沙箱。只开启你信任来源的插件。":
        "Plugins run Python in the main process as your Windows user. Permission APIs are not a "
        "sandbox; only enable plugins you trust.",
    "第三方插件默认关闭；开启前必须再确认一次「以你的身份运行」。":
        "Third-party plugins are off by default; enabling requires confirming they run as you.",
    "不申请任何权限": "No permissions requested",
    "已安装 = 随包插件 + 用户目录里的插件。":
        "Installed = bundled plugins + plugins in the user folder.",
    "装了才出现在左栏；不装就不占位置，也不碰对应系统":
        "Only appears in the sidebar when installed; nothing else is touched.",
    "把 7 个状态的 PNG 放进一个文件夹后导入。":
        "Put the 7 state PNGs in one folder, then import it.",
    "这个文件夹里没有 idle.png，不能作为形象。":
        "This folder has no idle.png, so it cannot be used as a character.",
    "自定义形象": "Custom character", "导入形象…": "Import character…",
    "这个环境缺少 WebEngine，登录窗打不开。":
        "WebEngine is missing; the login window cannot open.",
    "正在上传…": "Uploading…", "正在加载详情…": "Loading details…",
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
}


def _weekday(match: re.Match) -> str:
    day = _WEEKDAYS.get(match.group(3), match.group(3))
    return "%s/%s · %s" % (match.group(1), match.group(2), day)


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
    (re.compile(r"^本周 (\d+) 节 · 今天 (\d+) 节$"), _fmt("%s classes this week · %s today")),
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
    (re.compile(r"^(.+) · 截止 (.+)$"), _fmt("%s · Due %s")),
    (re.compile(r"^提交 (\d+) 个文件$"), _fmt("Submit %s files")),
    (re.compile(r"^明天 · (.+)$"), _fmt("Tomorrow · %s")),
    (re.compile(r"^卸载 (.+)$"), _fmt("Uninstall %s")),
    (re.compile(r"^启用 (.+)$"), _fmt("Enable %s")),
    (re.compile(r"^安装 (.+)$"), _fmt("Install %s")),
    (re.compile(r"^来自插件 (.+)$"), _fmt("From plugin %s")),
    (re.compile(r"^导出失败：(.+)$"), _fmt("Export failed: %s")),
    (re.compile(r"^导入失败：(.+)$"), _fmt("Import failed: %s")),
    (re.compile(r"^归档失败：(.+)$"), _fmt("Archive failed: %s")),
    (re.compile(r"^清单有问题：(.+)$"), _fmt("Bad manifest: %s")),
    (re.compile(r"^日志已导出到 (.+)$"), _fmt("Log exported to %s")),
    (re.compile(r"^插件注册表没起来：(.+)$"), _fmt("Plugin registry failed: %s")),
    (re.compile(r"^开机自启动设置失败：(.+)$"), _fmt("Could not change startup setting: %s")),
    (re.compile(r"^(.+) 已经在插件列表里。$"), _fmt("%s is already installed.")),
)


def translate(text: str) -> str:
    if not text or i18n.LANG != "en":
        return text
    if text in _EN:
        return _EN[text]
    if text in _BASE:
        return _BASE[text]
    for pattern, replacement in _PATTERNS:
        match = pattern.match(text)
        if match:
            result = replacement(match)
            return result if isinstance(result, str) else text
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

    widgets = [root] + list(root.findChildren(QWidget)) if isinstance(root, QWidget) else []
    for widget in widgets:
        if not english:
            restore(widget)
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

