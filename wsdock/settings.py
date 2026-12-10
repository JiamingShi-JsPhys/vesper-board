"""User settings, persisted as JSON (never contains secrets)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from . import campus, paths, vault

DEFAULT_CANVAS = "https://" + campus.CANVAS_HOST
DEFAULT_AMS = "https://" + campus.AMS_HOST

# settings.json 放在用户目录下，同一用户跑的其它程序都能改它。里面的 base URL
# 会被拿去发请求、带着会话 cookie，所以只认**精确的**校内主机；早先接受
# `*.westlake.edu.cn` 和任意端口，等于把信任范围扩大到整片域名（审计 P2）。
_ALLOWED_HOSTS = campus.SERVICES
_ALLOWED_PORTS = (None, 443)

# 字号挡位。界面层（ui/theme.py）有同名映射表，两边必须一致；
# 这里只负责把磁盘上的值收敛到这三个，别的一律按「小」处理。
FONT_SIZES = ("small", "medium", "large")


def safe_base_url(value: str, default: str) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
    except ValueError:
        return default
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return default
    if host not in _ALLOWED_HOSTS:
        return default
    try:
        port = parsed.port
    except ValueError:
        return default
    if port not in _ALLOWED_PORTS:
        # Cookie 不按端口隔离：8443 可以是完全不同的服务，域名校验证明不了什么。
        return default
    # 用 hostname 重建，丢掉 user:pass@ ——否则 basic 凭据会跟着请求发出去
    return "%s://%s" % (parsed.scheme, host)


def _coerce(value, default):
    """把磁盘上的值收敛到该字段的默认类型；不合法就用默认值。

    settings.json 是同账户下任何程序都能改的普通文件。以前 `cls(**raw)` 直接
    信任类型，一个 `"poll_minutes": "abc"` 就能让定时器在 UI 线程崩掉。
    `bool` 是 `int` 的子类，必须单独判断，否则 `show_badge = 1` 也能混进来。
    """
    if default is None:
        # 只有 int|None 这类可空字段走这里
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            return default
        return value
    if isinstance(default, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        return float(value)
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    if isinstance(default, dict):
        return value if isinstance(value, dict) else {}
    if isinstance(default, list):
        return value if isinstance(value, list) else []
    return default


@dataclass
class Settings:
    canvas_url: str = DEFAULT_CANVAS
    ams_url: str = DEFAULT_AMS
    poll_minutes: int = 5
    ball_x: int | None = None
    panel_w: int = 760
    panel_h: int = 620
    ball_y: int | None = None
    panel_section: str = "homework"       # homework | schedule
    opacity: float = 1.0
    show_badge: bool = False       # 右上角红/黄点：默认关
    show_ball: bool = True         # 悬浮球是主窗口的附件，可单独隐藏
    pet_glow: bool = False         # 小球背后的柔光：默认关
    user_name: str = ""            # Canvas 上的名字，用于问候语
    star_hint: bool = False        # 已点过/关掉「给项目点个 Star」气泡
    start_with_windows: bool = False
    window_level: str = "top"      # top | normal | desktop
    show_older: bool = True        # 逾期超过一周那一组
    show_far: bool = True          # 14 天以后 / 无截止那一组
    show_reminders: bool = False   # 仅提醒（不用交）那一组，默认不显示
    overdue_days: int = 7          # 超过几天算「更早」
    ahead_days: int = 14           # 提前几天算「更晚」
    first_run_done: bool = False
    course_colors: dict = field(default_factory=dict)
    last_seen_notice: str = ""
    read_notices: list = field(default_factory=list)
    language: str = "system"   # system | zh | en
    theme_mode: str = "system"  # system | light | dark
    font_size: str = "small"   # small | medium | large；「小」= 原设计尺寸
    pet_skin: str = "icon"     # icon = APP 图标球；其余是 assets/pet/<name>/
    pet_size: int = 92         # 立绘显示边长（px），有图时生效
    badge_mode: str = "count"  # count = 待交数量，due = 离最近截止还有多久
    class_reminders: bool = True
    class_remind_minutes: int = 10
    daily_brief: bool = True
    quiet_start: int = 23      # 勿扰开始（24 小时制）
    quiet_end: int = 7
    last_brief_day: str = ""   # YYYY-MM-DD，早报每天只发一次
    use_embedded_login: bool = True
    convert_dir: str = ""         # 上次选的文件处理输出目录
    convert_tour_seen: bool = False   # 首次进入文件处理页的讲解看过没有
    app_tour_seen: bool = False       # 首次使用的全 APP 引导看过没有
    plugin_tour_seen: bool = False    # 首次进入插件页的讲解看过没有
    convert_target: str = "pdf"   # 旧版遗留字段，只为兼容已有配置
    fileproc_rule: str = ""       # 旧版：单份步骤（只为兼容已有配置，读到就迁到 doc）
    fileproc_rules: str = ""      # 三个模式各自的步骤（规则 JSON 字符串）
    fileproc_delete_quiet: str = ""   # YYYY-MM-DD，这天不再问「删除记录」
    # 用户自己存下来的队列：每一项是一份规则 JSON（`cvt.dumps` 的产物，自带名字）。
    convert_presets: list = field(default_factory=list)

    @classmethod
    def load(cls) -> "Settings":
        raw = vault.read_json("settings", paths.settings_file(), {})
        if not isinstance(raw, dict) or not raw:
            return cls()
        defaults = cls()
        clean = {name: _coerce(value, getattr(defaults, name))
                 for name, value in raw.items()
                 if name in cls.__dataclass_fields__}
        obj = cls(**clean)
        obj.canvas_url = safe_base_url(obj.canvas_url, DEFAULT_CANVAS)
        obj.ams_url = safe_base_url(obj.ams_url, DEFAULT_AMS)
        if obj.font_size not in FONT_SIZES:
            obj.font_size = "small"
        return obj

    def save(self) -> None:
        try:
            vault.write_json("settings", paths.settings_file(), asdict(self))
        except vault.VaultError as exc:
            # 主密钥坏掉时文件是只读的；把它转成调用方已经在处理的 OSError，
            # 程序按「本次不保存」降级，而不是在每个保存点崩一次。
            raise OSError("设置暂时无法保存：%s" % exc) from exc
