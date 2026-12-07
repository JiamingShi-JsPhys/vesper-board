"""Tiny two-language table. No Qt, no files — just strings.

The UI calls `t("key")` at build time; switching language re-runs the builders
that matter (sidebar, settings page) and re-renders the lists.
"""

from __future__ import annotations

LANG = "zh"

_TABLE: dict[str, tuple[str, str]] = {
    # navigation
    "nav.homework": ("作业", "Homework"),
    "nav.schedule": ("课表", "Timetable"),
    "nav.grades": ("成绩", "Grades"),
    "nav.notices": ("消息", "Inbox"),
    "nav.settings": ("设置", "Settings"),
    # header
    "brand": ("Vesper Board", "Vesper Board"),
    "brand.zh": ("晚星看板", "Vesper Board"),
    "greet.morning": ("早上好", "Good morning"),
    "greet.noon": ("中午好", "Good afternoon"),
    "greet.afternoon": ("下午好", "Good afternoon"),
    "greet.evening": ("晚上好", "Good evening"),
    "greet.night": ("夜深了", "Still up"),
    "greet.line": ("%s，%s，欢迎来到 Vesper Board", "%s, %s — welcome to Vesper Board"),
    "greet.guest": ("同学", "there"),
    "star.hint": ("给项目点个 Star", "Star the project"),
    "say.hello": ("我在这儿～今天有 %d 件要交", "Here — %d things due"),
    "say.refresh": ("让我看看…", "Let me check…"),
    "say.class": ("上课啦，专心一点", "In class — focus"),
    "say.urgent": ("有 %d 件快到期了", "%d due soon"),
    "say.done": ("全都交完啦！", "All done!"),
    "say.error": ("连不上 Canvas…", "Can't reach Canvas…"),
    "hover.in_class": ("上课中 %s–%s%s", "In class %s–%s%s"),
    "hover.next_class": ("下一节 %s %s", "Next %s %s"),
    "header.refresh": ("刷新", "Refresh"),
    "header.settings": ("设置", "Settings"),
    "header.login": ("登录", "Sign in"),
    "header.close": ("关闭", "Close"),
    "header.loading": ("正在加载…", "Loading…"),
    # sections
    "sched.export": ("导出课表 .ics", "Export timetable (.ics)"),
    "sect.overdue": ("已逾期", "Overdue"),
    "sect.today": ("今天", "Today"),
    "sect.tomorrow": ("明天", "Tomorrow"),
    "sect.next7": ("未来 7 天", "Next 7 days"),
    "sect.later": ("更晚", "Later"),
    "sect.older": ("逾期超过一周", "Overdue over a week"),
    "sect.far": ("14 天以后", "Beyond 14 days"),
    "sect.reminders": ("仅提醒 · 不用交", "Reminders · nothing to submit"),
    "sect.submitted": ("已提交", "Submitted"),
    "sect.archived": ("已归档", "Archived"),
    "sect.courses": ("课程", "Courses"),
    "sect.messages": ("消息", "Messages"),
    # rows
    "row.submit": ("提交", "Submit"),
    "row.resubmit": ("新提交", "Resubmit"),
    "row.open": ("打开", "Open"),
    "row.restore": ("恢复", "Restore"),
    "row.reminder": ("仅提醒", "Reminder"),
    "row.submitted": ("已提交", "Submitted"),
    "row.archived": ("已归档", "Archived"),
    "row.remind_30": ("30 分钟后提醒", "Remind in 30 minutes"),
    "row.remind_1h": ("1 小时后提醒", "Remind in 1 hour"),
    "row.remind_tomorrow": ("明天 8:00 提醒", "Remind tomorrow at 8:00"),
    "row.remind_custom": ("自定义日期 / 时间…", "Custom date / time…"),
    "remind.title": ("设定提醒时间", "Set a reminder"),
    "remind.when": ("提醒时间", "Remind at"),
    "remind.hint": ("到点会弹通知。需要开机自启，否则重启后提醒不会生效。",
                    "A notification fires then. Needs startup enabled, or it is lost on restart."),
    "remind.ok": ("设定", "Set"),
    # submit page
    "submit.files": ("提交文件", "Files"),
    "submit.choose": ("选择文件", "Choose File"),
    "submit.add": ("+ 添加另一个文件", "+ Add Another File"),
    "submit.pick_title": ("选择要提交的文件", "Choose a file to submit"),
    "submit.empty": ("还没有选文件", "No file chosen"),
    "submit.hint": ("一次放好全部文件，再点下面的按钮一起提交。",
                    "Add every file you need, then submit them all at once."),
    "submit.need_file": ("先选一个文件", "Pick a file first"),
    "toast.remind_set": ("提醒已设定：%s", "Reminder set: %s"),
    "toast.autostart_on": ("已开启开机自启，否则重启后提醒会失效", "Startup enabled — reminders need it"),
    "toast.relogin_needed": ("登录已过期，自动续期没能完成，请点「登录」重新登录",
                             "Session expired — automatic renewal failed. Please sign in again."),
    "tray.relogin": ("需要重新登录", "Sign-in needed"),
    "row.archived_action": ("归档（这门我不做了）", "Archive (not doing this one)"),
    "row.submitted_on": ("提交于", "Submitted"),
    "row.expect": ("展开", "Expand"),
    "row.recent": ("最近：", "Recent: "),
    "row.ungraded": ("尚未评分", "Not graded yet"),
    "row.graded_count": ("已评 %d 项", "%d graded"),
    "row.collapse": ("收起", "Collapse"),
    # empty states
    "empty.no_homework": ("作业都交完了", "Nothing left to submit"),
    "empty.no_homework_hint": ("新的作业一发布，悬浮球上会出现红点。", "New work will show a dot on the ball."),
    "empty.canvas_off": ("Canvas 还没有连上", "Canvas is not connected"),
    "empty.canvas_off_hint": ("打开设置，用学校账号登录一次即可。", "Open Settings and sign in with your school account."),
    "empty.no_grades": ("还没有成绩", "No grades yet"),
    "empty.no_grades_hint": ("Canvas 会在老师评分后显示课程总分。", "Canvas shows a total once a teacher grades something."),
    "empty.no_notices": ("没有新消息", "No messages"),
    "empty.no_notices_hint": ("Canvas 公告和 AMS 通知会出现在这里。", "Canvas announcements and AMS notices land here."),
    "empty.no_class": ("这周没有课", "No classes this week"),
    "empty.no_class_hint": ("教务系统里没排课，或者还没到学期中。", "The timetable has nothing for these days."),
    "empty.ams_off": ("课表还没有连上", "Timetable is not connected"),
    "empty.ams_off_hint": ("打开设置，用学校账号登录一次即可。", "Open Settings and sign in with your school account."),
    "empty.ams_retry": ("课表暂时连不上，稍后自动重试。", "Timetable temporarily unavailable — retrying shortly."),
    "empty.no_desc": ("（这份作业没有文字说明，点下面的按钮去 Canvas 看）", "(No description on this one — open Canvas for details)"),
    "empty.no_body": ("（这条公告没有正文，点下面的按钮去 Canvas 看）", "(No body text — open Canvas to read it)"),
    # detail / notice
    "detail.back": ("返回", "Back"),
    "detail.focus": ("专注 25 分钟", "Focus 25 min"),
    "detail.archive": ("归档", "Archive"),
    "detail.open_canvas": ("在 Canvas 打开", "Open in Canvas"),
    "detail.open_browser": ("在浏览器打开", "Open in browser"),
    "detail.attachments": ("附件", "Attachments"),
    "detail.course_files": ("课程文件", "Course files"),
    "detail.submitted_at": ("已提交", "Submitted"),
    "detail.web_only": ("需在网页提交", "Submit on the web"),
    # confirm
    "confirm.title": ("确认提交", "Confirm submission"),
    "confirm.note": ("提交后 Canvas 会记录这次提交，旧的提交会被覆盖。",
                     "Canvas records this submission; the previous one is replaced."),
    "confirm.file": ("文件", "File"),
    "confirm.ok": ("确认提交", "Submit"),
    "confirm.cancel": ("取消", "Cancel"),
    # settings
    "set.title": ("设置", "Settings"),
    "set.account": ("账号", "Accounts"),
    "set.canvas": ("Canvas · 作业", "Canvas · Homework"),
    "set.ams": ("AMS · 课表", "AMS · Timetable"),
    "set.login_canvas": ("用学校账号登录 Canvas", "Sign in to Canvas"),
    "set.login_ams": ("用学校账号登录 AMS", "Sign in to AMS"),
    "set.test": ("测试", "Test"),
    "set.login": ("登录", "Sign in"),
    "set.relogin": ("重新登录", "Sign in again"),
    "set.signed_both": ("已登录：Canvas · AMS", "Signed in: Canvas · AMS"),
    "set.signed_canvas_only": ("已登录：Canvas（AMS 未登录）", "Canvas signed in · AMS not"),
    "set.signed_ams_only": ("已登录：AMS（Canvas 未登录）", "AMS signed in · Canvas not"),
    "set.logout": ("登出", "Sign out"),
    "login.next_ams": ("正在用同一个账号连接 AMS…", "Connecting AMS with the same account…"),
    "set.token": ("访问令牌", "Access token"),
    "set.session": ("SESSION", "SESSION"),
    "set.token_hint": ("浏览器登录后，在 Canvas「账户 → 设置 → 新建访问令牌」生成并粘到这里",
                       "After signing in, create a token in Canvas (Account → Settings) and paste it here"),
    "set.session_hint": ("浏览器里 F12 → 应用 → Cookie → ams.westlake.edu.cn，复制 SESSION 的值",
                        "In the browser: F12 → Application → Cookies → ams.westlake.edu.cn, copy SESSION"),
    "set.embedded": ("用内置窗口登录（免复制令牌）", "Sign in inside the app (no copying)"),
    "set.saved": ("已保存", "Saved"),
    "set.signed_in": ("状态：已用账号登录", "Status: signed in"),
    "set.signed_out": ("状态：未登录", "Status: not signed in"),
    "set.display": ("显示哪些分组", "Groups"),
    "set.show_older": ("逾期超过一周的作业", "Overdue by more than a week"),
    "set.show_far": ("14 天以后 / 无截止时间的作业", "Beyond 14 days"),
    "set.show_reminders": ("仅提醒、不用交的作业", "Reminders only"),
    "set.older_days": ("更早阈值", "Overdue cutoff"),
    "set.ahead_days": ("提前窗口", "Look-ahead"),
    "set.days": ("天", "d"),
    "set.general": ("常规", "General"),
    "set.interval": ("刷新间隔", "Refresh every"),
    "set.minutes": ("分钟", "min"),
    "set.level": ("悬浮球层级", "Ball layer"),
    "set.autostart": ("开机自动启动", "Start with Windows"),
    "set.language": ("语言", "Language"),
    "set.theme": ("主题", "Theme"),
    "theme.system": ("跟随系统", "System"),
    "theme.light": ("浅色", "Light"),
    "theme.dark": ("深色", "Dark"),
    "set.skin": ("形象", "Character"),
    "set.skin_default": ("默认圆球", "Default ball"),
    "set.skin_soon": ("暂无", "Coming soon"),
    "set.character": ("形象", "Character"),
    "set.common": ("常规", "General"),
    "set.advanced": ("高级", "Advanced"),
    "set.author": ("作者", "Author"),
    "set.star": ("给项目点 Star", "Star the project"),
    "set.look": ("外观", "Appearance"),
    "set.reminders": ("提醒", "Reminders"),
    "set.class_remind": ("上课提醒", "Class reminder"),
    "set.min_before": ("分钟前", "min before"),
    "set.class_hint": ("开课前弹一次提示；勿扰时段内不弹。",
                       "One popup before class; silent during quiet hours."),
    "set.daily_brief": ("每日早报（今天几节课、几个截止）", "Daily brief"),
    "set.quiet": ("勿扰时段", "Quiet hours"),
    "set.oclock": ("点", "h"),
    "set.badge": ("角标显示", "Badge shows"),
    "set.badge_dots": ("显示右上角红/黄点", "Show the red/amber dot"),
    "set.glow": ("人物背后的柔光", "Soft glow behind the character"),
    "set.glow_hint": ("默认关闭。打开后立绘/圆球后面会有一圈淡光，悬停时更亮。",
                      "Off by default. Adds a soft halo behind the character, brighter on hover."),
    "set.badge_count": ("待交数量", "Pending count"),
    "set.badge_due": ("离最近截止还有多久", "Time to next deadline"),
    "set.size": ("大小", "Size"),
    "set.size_hint": ("拖动滑块调整桌面形象的大小，改完立刻生效。",
                      "Drag to resize the desktop character — applies right away."),
    "set.skin_hint": ("点一张卡片切换桌面形象。", "Pick a card to switch the character."),
    "set.import_skin": ("导入形象…", "Import a character…"),
    "set.import_bad": ("这个文件夹里没有 idle.png（待机图）。请按格式说明准备好七张 PNG 再选文件夹。",
                       "That folder has no idle.png. Prepare the seven PNGs first."),
    "set.import_failed": ("导入失败：%s", "Import failed: %s"),
    "set.import_hint": ("自定义形象会复制到：%s（每个子文件夹是一套形象，至少要有 idle.png）",
                        "Imported characters are copied to: %s (one folder per character, idle.png required)"),
    "set.lang_system": ("跟随系统", "System"),
    "detail.remind": ("30 分钟后提醒", "Remind in 30 min"),
    "tray.reminder": ("提醒", "Reminder"),
    "toast.reminded": ("已设置提醒：%s", "Reminder set: %s"),
    "set.data": ("数据", "Data"),
    "set.export": ("导出课表与截止日期（.ics）", "Export timetable and deadlines (.ics)"),
    "set.export_hint": ("导出的 .ics 可以直接导入系统日历、Outlook 或手机日历订阅。",
                        "The .ics imports straight into your system calendar or phone."),
    "set.export_log": ("导出诊断日志（明文）", "Export diagnostic log (plain)"),
    "set.export_log_hint": ("日志平时是加密的。要排查问题时导出一份明文，内容含课程名与作业标题，别随手发出去。",
                            "The log is encrypted at rest. Export a plain copy only when debugging — it holds course and assignment names."),
    "set.vault_hint": ("设置、归档、提醒与日志都用 AES-256-GCM 加密保存在本机，主密钥由系统凭据（DPAPI / 钥匙串）保护，文件被拷走也解不开。",
                        "Settings, archive, reminders and logs are encrypted with AES-256-GCM; the key is wrapped by the OS credential store."),
    "set.check_update": ("检查更新", "Check for updates"),
    "set.checking": ("检查中…", "Checking…"),
    "set.up_to_date": ("已是最新版本", "You're up to date"),
    "set.update_available": ("发现新版本 %s", "Version %s is available"),
    "set.update_failed": ("检查失败，请稍后重试", "Check failed — try again later"),
    "set.install_update": ("下载并安装", "Download and install"),
    "set.update_title": ("软件更新", "Software update"),
    "set.update_ask": ("发现新版本 %s。是否现在下载并安装？\n\n"
                       "安装会关闭当前程序，完成后自动重新启动；"
                       "登录状态、设置与插件都会保留。",
                       "Version %s is available. Download and install it now?\n\n"
                       "The app will close during installation and restart "
                       "afterwards. Sign-in, settings and plugins are kept."),
    "set.preparing": ("正在准备下载…", "Preparing download…"),
    "set.downloading": ("正在下载更新 %d%%", "Downloading update %d%%"),
    "set.cancelling": ("正在取消…", "Cancelling…"),
    "set.download_failed": ("下载失败：%s", "Download failed: %s"),
    "set.no_installer": ("这个版本没有可自动安装的安装包，已打开发布页。",
                         "This release has no installer for automatic install. "
                         "The release page has been opened."),
    "set.no_checksum": ("发布方没有提供安装包校验值，已拒绝自动安装，请打开发布页手动下载。",
                        "The publisher did not provide a checksum, so automatic "
                        "installation was refused. Download it from the release page."),
    "set.install_confirm": ("安装包已下载，sha256 与发布签名都通过校验。\n\n"
                            "现在关闭程序并安装吗？安装完成后会自动重新启动。",
                            "The installer was downloaded; its sha256 and the release "
                            "signature both check out.\n\n"
                            "Close the app and install now? It will restart afterwards."),
    "set.install_started": ("安装程序已启动，程序即将退出。",
                            "The installer has started; the app will exit now."),
    "set.update_saved": ("安装包已保存到 %s，可稍后手动运行。",
                         "The installer was saved to %s; you can run it later."),
    "set.install_failed": ("安装程序没能启动：%s", "Could not start the installer: %s"),
    "set.install_untrusted": ("安装包的代码签名无效，已拒绝执行。请打开发布页手动下载。",
                              "The installer's code signature is invalid, so it was "
                              "not run. Download it from the release page."),
    "set.update_assets_failed": ("读取安装包信息失败：%s",
                                 "Could not read release assets: %s"),
    "set.open_download": ("打开发布页", "Open releases"),
    "set.privacy": ("登录后会话用 Windows 凭据加密保存在本机，密码不经过程序。",
                    "Sessions are encrypted with Windows credentials on this machine; passwords never touch the app."),
    "set.older_hint": ("「更早阈值」：逾期超过多少天，作业收进折叠组。",
                       "Anything overdue by more than this moves into the folded group."),
    "level.top": ("置顶显示", "Always on top"),
    "level.normal": ("普通窗口层", "Normal window"),
    "level.desktop": ("贴桌面", "On the desktop"),
    # misc
    "common.cancel": ("取消", "Cancel"),
    "common.yes": ("确定", "OK"),
    "notice.sources": ("CANVAS", "CANVAS"),
    "time.now": ("现在", "now"),
    "time.today": ("今天", "Today"),
    "time.tomorrow": ("明天", "Tomorrow"),
    "time.dayafter": ("后天", "In 2 days"),
    "time.nodeadline": ("无截止时间", "No due date"),
    "time.in_min": ("还剩 %d 分钟", "%d min left"),
    "time.in_hour": ("还剩 %d 小时", "%d h left"),
    "time.in_day": ("还剩 %d 天", "%d d left"),
    "time.late_min": ("已逾期 %d 分钟", "%d min overdue"),
    "time.late_hour": ("已逾期 %d 小时", "%d h overdue"),
    "time.late_day": ("已逾期 %d 天", "%d d overdue"),
    "row.items": ("%d 项", "%d"),
    "header.next": ("下一件 %s · %s", "Next %s · %s"),
    "footer.connected": ("已连接", "connected"),
    "footer.offline": ("断开", "offline"),
    "footer.updated": ("更新", "updated"),
}


def resolve(code: str) -> str:
    """'system' -> the OS language, otherwise the code itself."""
    code = (code or "system").lower()
    if code in ("zh", "en"):
        return code
    try:
        from PySide6.QtCore import QLocale
        name = QLocale.system().name()          # e.g. "zh_CN", "en_US"
        return "en" if name.lower().startswith("en") else "zh"
    except Exception:
        return "zh"


def set_language(code: str) -> None:
    global LANG
    LANG = resolve(code)


def zh(key: str) -> str:
    """始终取中文那一列。

    界面按「先摆中文、再由 ui.localize 换字」的规矩写：切语言时 localize 会把
    控件上的中文换成英文，切回来再还原。构建时如果直接用 `t()` 按当前语言取值，
    那些控件就没有中文原文可还原——英文模式下建出来的页面切回中文会一直是英文
    （设置页的下拉框以前就是这样）。
    """
    pair = _TABLE.get(key)
    return pair[0] if pair else key


def zh(key: str, default: str | None = None) -> str:
    """中文原文。

    控件在**构造时**就填好的文字（下拉项、占位符）要用这个，不能用 `t()`：
    `t()` 按当前语言取值，英文模式下建出来的控件里存的就是英文，切回中文时
    英文层没有中文原文可还原，那些字会一直停在英文。
    """
    pair = _TABLE.get(key)
    if pair is None:
        return default if default is not None else key
    return pair[0]


def t(key: str, default: str | None = None) -> str:
    pair = _TABLE.get(key)
    if pair is None:
        return default if default is not None else key
    return pair[1] if LANG == "en" else pair[0]
