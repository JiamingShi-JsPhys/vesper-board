"""文件处理页：一批文件 + 一串步骤，先预览再执行，事后可撤销。

界面只负责「选文件、排步骤、看结果」。真正碰文件的是 `wsdock.convert`：预览和
执行在那里共用一条代码路径，所以这里不必自己再算一遍会发生什么——那正是旧版
「预览说一套、执行做一套」的来源。

两条硬规矩落在这一层：

* 会改动原文件的步骤（重命名、移动、删除、解压、就地改写）在执行前必须弹一次
  确认，逐条列出；
* 「撤销」永远排在结果旁边，而不是藏进菜单——删除是这一页唯一不可原谅的动作，
  后悔药离它越近越好。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QDrag, QFont, QFontMetrics,
                           QPainter, QPen)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QMenu, QMessageBox, QProgressBar, QPushButton, QSpinBox, QVBoxLayout,
    QWidget,
)

from ... import convert as cvt, i18n, paths
from ...convert import ops_audio, ops_doc, ops_image, ops_text
from ...convert.model import human_size
from ...settings import Settings
from .. import theme
from ..kit import Card, Page, _drop_layout, _hline, _label, _muted
from ..localize import localize_widget, translate
from ..widgets import DropArea, ElidedLabel

log = logging.getLogger("wsdock.convert")

_ORPHANS: list = []          # 退出前没等到的线程，留给进程回收


def _danger_text() -> QColor:
    """红色小字用的红。系统红在浅色底上只有 3.5:1，浅色模式压暗一档补到 4.9:1。"""
    return theme.DANGER.darker(135) if theme.is_light() else theme.DANGER


def _ask(parent, title: str, text: str, yes: str = "确定") -> bool:
    """是/否确认框。

    自己造按钮而不是用 `StandardButton`：标准按钮的「是 / 否」由 Qt 按系统语言
    给，跟着英文层走不了；自己写再翻一道，中英文都对得上。弹窗是临时控件，
    每次都是新建的，所以在这里按当前语言定稿没有「切语言还原不回来」的问题。
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(translate(title))
    box.setText(translate(text))
    yes_button = box.addButton(translate(yes), QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.exec()
    return box.clickedButton() is yes_button


def _alert(parent, title: str, text: str, *, error: bool = False) -> None:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if error else QMessageBox.Icon.Information)
    box.setWindowTitle(translate(title))
    box.setText(translate(text))
    box.addButton(translate("确定"), QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def _ghost(text: str, tip: str = "") -> QPushButton:
    """行内小按钮：默认灰，悬停变浅底。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(24)
    button.setMinimumWidth(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent;"
        " border: 1px solid transparent; border-radius: 12px; padding: 0 8px; }"
        "QPushButton:hover { color: __TEXT__; background: __INK10__; }"
        "QPushButton:focus { border-color: __ACCENT__; }"
        "QPushButton:disabled { color: __INK34__; background: transparent; }")
    return button


def _tiny(text: str, tip: str = "") -> QPushButton:
    """比 `_ghost` 再小一号的纯文字按钮：只用在「更改」这类附带动作上。"""
    button = QPushButton(text)
    button.setFont(theme.font(8))
    button.setFixedHeight(22)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent; border: none;"
        " padding: 0 6px; }"
        "QPushButton:hover { color: __TEXT__; }"
        "QPushButton:focus { border: 1px solid __ACCENT__; border-radius: 6px; }"
        "QPushButton:disabled { color: __INK34__; }")
    return button


class _FilePicker(QFileDialog):
    """一个对话框里既能挑文件，也能挑文件夹。

    系统原生的「打开」只能二选一，所以这里强制用 Qt 自绘的那个：选中文件点
    「加入」就是文件；想加整个文件夹，点左下角「加入当前文件夹」，或者进到
    那个文件夹里直接点「加入」。
    """

    def __init__(self, parent, start: str) -> None:
        super().__init__(parent, translate("添加文件或文件夹"), start)
        self.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        self.setFileMode(QFileDialog.FileMode.ExistingFiles)
        self.setLabelText(QFileDialog.DialogLabel.Accept, translate("加入"))
        self.setLabelText(QFileDialog.DialogLabel.Reject, translate("取消"))
        self._folder = ""

        # 放进对话框自己的按钮条，别往网格里塞：塞网格会把它排到可视区之外。
        box = self.findChild(QDialogButtonBox)
        if box is not None:
            button = box.addButton(translate("加入当前文件夹"),
                                   QDialogButtonBox.ButtonRole.ActionRole)
            button.setToolTip(translate(
                "把现在打开的文件夹整个加进来（自动跳过 .git 等噪声目录）"))
            button.clicked.connect(lambda: self._take_folder())

    @property
    def folder(self) -> str:
        return self._folder

    def _take_folder(self) -> None:
        self._folder = self.directory().absolutePath()
        self.done(QDialog.DialogCode.Accepted)

    def accept(self) -> None:              # noqa: D401 - Qt 入口
        # 进到某个文件夹里直接点「加入」：没有选中的文件，就把它当成文件夹。
        if not self.selectedFiles():
            self._take_folder()
            return
        super().accept()


# ---------------------------------------------------------------------------
# 步骤编辑
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Field:
    """一个参数字段的描述。界面按 kind 造控件，取值时按 kind 收回来。"""

    key: str
    label: str
    kind: str = "text"                 # text / int / float / check / choice / mb
    hint: str = ""
    choices: tuple = ()                # ((值, 显示文字), ...)
    default: object = None


_STRATEGY = (("ext", "按扩展名"), ("date", "按年月"), ("size", "按大小"),
             ("flat", "同一层"))
_CASE = (("none", "不改"), ("lower", "小写"), ("upper", "大写"),
         ("title", "首字母大写"))
_LINE_END = (("lf", "LF"), ("crlf", "CRLF"), ("cr", "CR"))
_ENCODINGS = (("utf-8", "UTF-8"), ("gb18030", "GB18030"), ("big5", "Big5"),
              ("utf-16-le", "UTF-16 LE"))
_IMAGE_FORMATS = (("jpg", "JPG"), ("png", "PNG"), ("webp", "WEBP"), ("bmp", "BMP"))
_AUDIO_FORMATS = (("wav", "WAV"), ("flac", "FLAC"), ("mp3", "MP3"),
                  ("ogg", "OGG"), ("m4a", "M4A"))

_SPEC: dict[str, tuple] = {
    "rename": (
        _Field("prefix", "前缀", hint="可用 {date} {time} {seq}"),
        _Field("suffix", "后缀", hint="可用 {seq} {name}"),
        _Field("use_seq", "追加序号", "check"),
        _Field("seq_digits", "序号位数", "int", default=3),
        _Field("case", "大小写", "choice", choices=_CASE),
        _Field("regex", "正则替换", hint="只作用于文件名（不含扩展名）"),
        _Field("regex_result", "替换为"),
    ),
    "move": (
        _Field("strategy", "分组方式", "choice", choices=_STRATEGY,
               default="ext"),
        _Field("dest", "或指定目录", hint="留空就放进上面的「输出到」"),
    ),
    "copy": (
        _Field("strategy", "分组方式", "choice", choices=_STRATEGY,
               default="ext"),
        _Field("dest", "或指定目录", hint="留空就放进上面的「输出到」"),
    ),
    "delete": (),
    "dedup": (),
    "zip": (_Field("name", "压缩包名", default="bundle"),),
    "tar": (_Field("name", "压缩包名", default="bundle"),),
    "extract": (),
    "image": (
        _Field("target_format", "输出格式", "choice", choices=_IMAGE_FORMATS,
               default="jpg"),
        _Field("target_size", "压到不超过", "mb", hint="留空表示不限体积"),
        _Field("resize_max", "最长边", "int", hint="像素；0 表示不缩放"),
        _Field("watermark", "水印文字"),
        _Field("rotation", "旋转", "choice",
               choices=(("0", "不旋转"), ("90", "90°"), ("180", "180°"),
                        ("270", "270°")), default="0"),
        _Field("grayscale", "转灰度", "check"),
        _Field("brightness", "亮度", "int", hint="-100 ~ 100"),
        _Field("contrast", "对比度", "float", hint="1.0 为原样"),
    ),
    "convert": (_Field("target", "转为", "choice"),),
    "doc_to_text": (),
    "doc_to_md": (),
    "text_replace": (
        _Field("find", "查找"),
        _Field("replace", "替换为"),
        _Field("use_regex", "按正则匹配", "check"),
        _Field("ignore_case", "忽略大小写", "check"),
        _Field("in_place", "直接改原文件", "check", hint="默认另存到输出目录"),
    ),
    "text_normalize": (
        _Field("strip_trailing", "去行尾空白", "check", default=True),
        _Field("collapse_blank", "折叠连续空行", "check", default=True),
        _Field("line_ending", "换行符", "choice", choices=_LINE_END,
               default="lf"),
        _Field("in_place", "直接改原文件", "check"),
    ),
    "text_encoding": (
        _Field("encoding", "转为编码", "choice", choices=_ENCODINGS,
               default="utf-8"),
        _Field("bom", "带 BOM", "check"),
        _Field("in_place", "直接改原文件", "check"),
    ),
    "audio_convert": (
        _Field("target_format", "输出格式", "choice", choices=_AUDIO_FORMATS,
               default="wav"),
    ),
    "audio_normalize": (
        _Field("mode", "口径", "choice",
               choices=(("peak", "峰值"), ("loudnorm", "整体响度")),
               default="peak"),
        _Field("target_dbfs", "目标峰值", "float", hint="dB，通常 -1"),
    ),
    "tex": (
        _Field("target", "输出", "choice",
               choices=(("pdf", "PDF"), ("png", "PNG"), ("jpg", "JPG")),
               default="pdf"),
    ),
}

# 列在「选择操作」里的默认参数：和对话框里什么都不改点确定等价。
_EMPTY_DEFAULTS = (None, "", False, 0, 0.0)


_STRATEGY_TAIL = {
    "ext": "<扩展名>", "date": "<年>/<月>", "size": "<大小>", "flat": "",
}


def change_note(step: cvt.Step, out_dir=None, total: int = 0, name: str = "") -> str:
    """这一步会带来什么变化——一行小字，跟着参数走。

    没编辑过就用默认值：看懂它不需要先打开对话框。
    `total` / `name` 是这批文件的数量与（只有一个时的）文件名：单个文件不分
    子目录，落点就直接写它的完整路径。
    """
    params = step.params or {}
    kind = step.type

    if kind == "rename":
        bits = []
        if params.get("prefix"):
            bits.append('前缀 "%s"' % params["prefix"])
        if params.get("suffix"):
            bits.append('后缀 "%s"' % params["suffix"])
        if params.get("regex"):
            bits.append("%s → %s" % (params["regex"],
                                    params.get("regex_result") or "（空）"))
        if params.get("use_seq"):
            bits.append("带序号")
        if params.get("case"):
            bits.append({"lower": "全小写", "upper": "全大写",
                         "title": "首字母大写"}.get(str(params["case"]),
                                                    str(params["case"])))
        return " · ".join(bits) or "名字不变"
    if kind in ("move", "copy"):
        dest = str(params.get("dest") or "").strip()
        base = Path(dest) if dest else Path(str(out_dir or "输出到"))
        if total == 1:
            # 单个文件：落点就是文件本身，把那层没必要的分组目录省掉。
            return "→ %s" % (base / (name or "<文件名>"))
        strategy = str(params.get("strategy") or "ext")
        # 分目录的名字要等跑起来才知道（每个文件的扩展名/日期都不同），
        # 用尖括号占位，前面照样是完整路径。
        tail = _STRATEGY_TAIL.get(strategy, "")
        target = base / tail if tail else base
        return "→ %s" % target
    if kind == "text_replace":
        find = params.get("find") or "查找内容"
        replace = params.get("replace")
        return "%s → %s" % (find, replace if replace else "删掉")
    if kind == "text_normalize":
        bits = []
        if params.get("strip_trailing", True):
            bits.append("去行尾空白")
        if params.get("collapse_blank", True):
            bits.append("折叠空行")
        bits.append({"lf": "LF 换行", "crlf": "CRLF 换行",
                     "cr": "CR 换行"}.get(str(params.get("line_ending") or "lf"),
                                          "LF 换行"))
        return " · ".join(bits)
    if kind == "text_encoding":
        return "→ %s%s" % (params.get("encoding") or "utf-8",
                           "（带 BOM）" if params.get("bom") else "")
    if kind == "image":
        bits = ["→ %s" % str(params.get("target_format") or "jpg").upper()]
        if params.get("target_size"):
            bits.append("≤ %s" % human_size(int(params["target_size"])))
        if params.get("resize_max"):
            bits.append("长边 ≤ %d" % int(params["resize_max"]))
        if params.get("watermark"):
            bits.append('水印 "%s"' % params["watermark"])
        if str(params.get("rotation") or "0") != "0":
            bits.append("旋转 %s°" % params["rotation"])
        if params.get("grayscale"):
            bits.append("灰度")
        if params.get("brightness"):
            bits.append("亮度 %+d" % int(params["brightness"]))
        if params.get("contrast"):
            bits.append("对比度 %+.1f" % float(params["contrast"]))
        return " · ".join(bits)
    if kind == "convert":
        return "→ %s" % str(params.get("target") or "pdf").upper()
    if kind == "doc_to_text":
        return "→ .txt"
    if kind == "doc_to_md":
        return "→ .md"
    if kind in ("zip", "tar"):
        suffix = "zip" if kind == "zip" else "tar.gz"
        return "→ %s.%s（放输出到）" % (params.get("name") or "bundle", suffix)
    if kind == "extract":
        return "→ 输出到"
    if kind == "delete":
        return "删到备份区"
    if kind == "dedup":
        return "同内容留一份"
    if kind == "audio_convert":
        return "→ %s" % str(params.get("target_format") or "wav").upper()
    if kind == "audio_normalize":
        target = params.get("target_dbfs")
        return "→ %s dB" % (target if target is not None else -1.0)
    if kind == "tex":
        return "→ %s" % str(params.get("target") or "pdf").upper()
    return ""


def default_params(kind: str) -> dict:
    out: dict = {}
    for field in _SPEC.get(kind, ()):
        if field.default in _EMPTY_DEFAULTS:
            continue
        out[field.key] = field.default
    if kind == "convert" and "target" not in out:
        out["target"] = "pdf"
    return out


_HINTS = {
    "rename": "新名字 = 前缀 + 原名 + 后缀（+ 序号）。正则只改名字部分，扩展名保留。",
    "move": "按扩展名/年月/大小分到「输出到」里的子目录；也可以另指定一个绝对目录。",
    "copy": "原文件不动，副本按上面的方式放进「输出到」。",
    "delete": "删除前会把文件复制到备份区，撤销时从备份还原。",
    "dedup": "按内容判重（超过 256 MB 的文件按大小+文件名）：留路径最短的一份。",
    "zip": "把这一步命中的文件打成一个 zip，保留相对目录结构。",
    "tar": "同上，格式是 tar.gz。",
    "extract": "只解压 zip / tar.gz；成员路径会校验，解不到目标目录以外。",
    "image": "先缩放，再加滤镜与水印，最后按目标体积二分质量。",
    "convert": "在本机完成，不需要装别的程序；转不了的格式会跳过并说明。",
    "doc_to_text": "取 Word / PPT / Excel 里的文字，存成同名 .txt。",
    "doc_to_md": "取文字并保留标题层级、列表和表格，存成同名 .md。",
    "text_replace": "不改编码：用什么编码读进来，就用什么编码写回去。",
    "text_normalize": "统一换行符、去行尾空白、折叠空行。",
    "text_encoding": "整篇按目标编码重写；有字符表示不了时这一步失败，不写乱码。",
    "audio_convert": "需要系统里有 ffmpeg；没有就跳过并说明。",
    "audio_normalize": "峰值口径跑两遍（先量再提），整体响度一遍完成。",
    "tex": "用 xelatex 编译成 PDF；本机没装 TeX 时这一步会跳过并说明。",
}


# ---------------------------------------------------------------------------
# 文件种类与可用操作
# ---------------------------------------------------------------------------
# 种类由**添加进来的文件**决定，不由用户先声明。`other` 兜底：判不出来的文件
# 仍然能改名、打包、删除，只是没有内容类操作。
KIND_NAMES = {
    "image": "图片", "doc": "文档", "text": "文本", "audio": "音频",
    "tex": "TeX", "archive": "压缩包", "other": "其他",
}
_KIND_SETS = (
    ("image", ops_image.IMAGE_EXTS),
    ("audio", ops_audio.AUDIO_EXTS),
    ("tex", frozenset({"tex", "bib", "cls", "sty"})),
    ("archive", frozenset({"zip", "tar", "gz", "bz2", "xz", "rar", "7z"})),
    ("doc", ops_doc.DOC_EXTS | ops_doc.LEGACY_EXTS | {"pdf"}),
    ("text", ops_text.TEXT_EXTS),
)

# 每种文件能用哪些「内容类」步骤；顺序就是菜单里的分组顺序。
KIND_STEPS: dict[str, tuple[str, ...]] = {
    "image": ("image", "convert"),
    "doc": ("convert", "doc_to_text", "doc_to_md"),
    "text": ("text_replace", "text_normalize", "text_encoding", "convert"),
    "audio": ("audio_convert", "audio_normalize"),
    "tex": ("tex",),
    "archive": ("extract",),
}

# 整理类：对任何文件都成立，永远排在菜单末尾。
GENERIC_STEPS = ("rename", "move", "copy", "dedup", "zip", "tar", "delete")


def kind_of(path) -> str:
    ext = Path(path).suffix.lower().lstrip(".")
    for name, exts in _KIND_SETS:
        if ext in exts:
            return name
    return "other"


def kinds_of(files) -> dict[str, int]:
    """数一下这批文件里有哪几类、各几个；顺序固定，别让摘要随添加顺序跳。"""
    counts: dict[str, int] = {}
    for path in files:
        name = kind_of(path)
        counts[name] = counts.get(name, 0) + 1
    return {name: counts[name] for name in KIND_NAMES if name in counts}


# 日志里的 action 换成中文，详情里按这个分组数数。
_ACTION_NAMES = {
    "rename": "改名", "move": "移动", "copy": "复制", "delete": "删除",
    "write": "写入", "replace": "改写", "mkdir": "建目录",
}

# 一个文件做这些没有意义：没什么可打包，也没什么可去重。
_NEEDS_SEVERAL = frozenset({"zip", "tar", "dedup"})

# 每条预设自己的门槛：(最少文件数, 必须出现的文件种类)。
# 「照片归档」只对图片有意义；「打包所有文件」「按类型整理」至少要有两个文件，
# 否则点下去只是把唯一那个文件换个位置。
_TEMPLATE_RULES: dict[str, tuple[int, frozenset[str]]] = {
    "image-1mb": (1, frozenset({"image"})),
    "watermark": (1, frozenset({"image"})),
    "archive-by-date": (1, frozenset({"image"})),
    "doc-text": (1, frozenset({"doc"})),
    "code-tidy": (1, frozenset({"text"})),
    "audio": (1, frozenset({"audio"})),
    "sort-by-ext": (2, frozenset()),
    "bundle": (2, frozenset()),
    "dedup": (2, frozenset()),
}


def available_steps(kinds, count: int = 1) -> list[tuple[str, list[str]]]:
    """按种类分组给出可用的步骤。

    空输入只给整理类——不预先摆一屏用不上的选项；只有一个文件时把打包、判重
    去掉，这两件事至少得有两个对象。
    """
    groups: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for name in KIND_NAMES:
        if name not in kinds:
            continue
        steps = [kind for kind in KIND_STEPS.get(name, ()) if kind not in seen]
        if steps:
            seen.update(steps)
            groups.append((KIND_NAMES[name], steps))
    generic = [kind for kind in GENERIC_STEPS
               if kind not in seen
               and (count > 1 or kind not in _NEEDS_SEVERAL)]
    if generic:
        groups.append(("整理", generic))
    return groups


def templates_for(kinds, count: int = 1) -> list:
    """只留这批文件能整条跑通、而且真的用得上的预设。

    类型不对、文件数不够的预设直接不出现——列着一个点了没效果的按钮，比少列
    一个更让人费解。
    """
    kinds = dict(kinds or {})
    present = {name for name, amount in kinds.items() if amount}
    allowed = {kind for _name, steps in available_steps(present, count)
               for kind in steps}
    out = []
    for item in cvt.TEMPLATES:
        need, requires = _TEMPLATE_RULES.get(item.id, (1, frozenset()))
        if count < need or not requires <= present:
            continue
        if all(step.type in allowed for step in item.steps):
            out.append(item)
    return out


@dataclass
class _Plan:
    """一次预览的结果，连同「为什么没算」的原因。"""

    rows: list = field(default_factory=list)
    note: str = ""


def _mb_box() -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(0.0, 1024 * 32)
    spin.setDecimals(1)
    spin.setSuffix(" MB")
    spin.setFont(theme.font(8.5))
    spin.setFixedHeight(30)
    return spin


class _StepDialog(QDialog):
    """新增/编辑一个步骤。字段按 `_SPEC` 现搭，加参数不用再改这里。

    步骤类型不从对话框里选：新增时由「添加步骤」菜单按文件种类定好，编辑时
    沿用原类型。少一个下拉，也少一条「选了用不上的操作」的路径。
    """

    def __init__(self, parent=None, *, step: cvt.Step | None = None,
                 kind: str = "rename", targets=()) -> None:
        super().__init__(parent)
        self._kind = str(kind or (step.type if step else "rename"))
        title = cvt.model.STEP_LABELS.get(self._kind, self._kind)
        self.setWindowTitle(("编辑步骤 · %s" if step else "添加步骤 · %s") % title)
        self.setModal(True)
        self.setMinimumWidth(430)
        self._targets = list(targets) or [("PDF", "pdf")]
        self._step = step
        self._inputs: dict[str, tuple[_Field, QWidget]] = {}
        self._filters: dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        root.addWidget(_label(title, 11, weight=QFont.Weight.DemiBold))

        self._hint = _muted("", 8.5)
        self._hint.setWordWrap(True)
        root.addWidget(self._hint)

        self._form_box = QVBoxLayout()
        self._form_box.setSpacing(8)
        root.addLayout(self._form_box)

        root.addWidget(_hline())
        root.addWidget(_label("只处理满足这些条件的文件（留空 = 全部）", 8.5,
                              theme.TEXT_MUTED))
        filter_form = QFormLayout()
        filter_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        filter_form.setHorizontalSpacing(12)
        filter_form.setVerticalSpacing(8)
        for key, text, kind in (("exts", "扩展名", "line"),
                                ("name_contains", "文件名包含", "line"),
                                ("min_size", "不小于", "mb"),
                                ("max_size", "不大于", "mb")):
            if kind == "line":
                widget: QWidget = QLineEdit()
                widget.setFont(theme.font(8.5))
                widget.setFixedHeight(30)
                if key == "exts":
                    widget.setPlaceholderText("jpg, png")
            else:
                widget = _mb_box()
            self._filters[key] = widget
            filter_form.addRow(_muted(text, 8), widget)
        root.addLayout(filter_form)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setFont(theme.font(8.5))
        cancel.setFixedHeight(28)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        confirm = QPushButton("确定")
        confirm.setFont(theme.font(8.5))
        confirm.setFixedHeight(28)
        confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 14px; padding: 0 16px; }" % theme.ACCENT.name())
        confirm.clicked.connect(self._confirm)
        buttons.addWidget(confirm)
        root.addLayout(buttons)

        if step is not None:
            self._load_filter(step.filter)
        self._rebuild_form()
        localize_widget(self)

    # ------------------------------------------------------------------
    def _rebuild_form(self) -> None:
        kind = self._kind
        _drop_layout(self._form_box)
        self._inputs.clear()
        host = QWidget()
        form = QFormLayout(host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        editing = bool(self._step and self._step.type == kind)
        params = dict(self._step.params) if editing else {}
        for field in _SPEC.get(kind, ()):
            widget = self._make(field)
            self._fill(field, widget, params.get(field.key, field.default))
            self._inputs[field.key] = (field, widget)
            form.addRow(_muted(field.label, 8.5), widget)
        if not _SPEC.get(kind):
            form.addRow(_muted("这一步没有额外参数。", 8.5))
        self._form_box.addWidget(host)
        self._hint.setText(_HINTS.get(kind, ""))

    def _make(self, field: _Field) -> QWidget:
        if field.kind == "check":
            return QCheckBox()
        if field.kind == "choice":
            box = QComboBox()
            box.setFont(theme.font(8.5))
            box.setFixedHeight(30)
            box.setCursor(Qt.CursorShape.PointingHandCursor)
            pairs = (list(self._targets) if field.key == "target"
                     else list(field.choices))
            for value, label in pairs:
                box.addItem(label, value)
            return box
        if field.kind == "int":
            spin = QSpinBox()
            spin.setRange(-100000, 100000)
            spin.setFont(theme.font(8.5))
            spin.setFixedHeight(30)
            return spin
        if field.kind == "float":
            spin = QDoubleSpinBox()
            spin.setRange(-1000.0, 1000.0)
            spin.setDecimals(2)
            spin.setFont(theme.font(8.5))
            spin.setFixedHeight(30)
            return spin
        if field.kind == "mb":
            return _mb_box()
        line = QLineEdit()
        line.setFont(theme.font(8.5))
        line.setFixedHeight(30)
        if field.hint:
            line.setPlaceholderText(field.hint)
        return line

    def _fill(self, field: _Field, widget: QWidget, value) -> None:
        if field.kind == "check":
            widget.setChecked(bool(value))
        elif field.kind == "choice":
            index = widget.findData("" if value is None else str(value))
            if index < 0:
                index = widget.findData("" if field.default is None
                                        else str(field.default))
            widget.setCurrentIndex(max(0, index))
        elif field.kind == "int":
            widget.setValue(int(value or 0))
        elif field.kind == "float":
            widget.setValue(float(value or 0.0))
        elif field.kind == "mb":
            widget.setValue(int(value or 0) / (1024 * 1024))
        else:
            widget.setText("" if value is None else str(value))

    def _load_filter(self, flt: cvt.Filter) -> None:
        if flt.exts:
            self._filters["exts"].setText(", ".join(flt.exts))
        if flt.name_contains:
            self._filters["name_contains"].setText(flt.name_contains)
        if flt.min_size:
            self._filters["min_size"].setValue(flt.min_size / (1024 * 1024))
        if flt.max_size:
            self._filters["max_size"].setValue(flt.max_size / (1024 * 1024))

    # ------------------------------------------------------------------
    def _params(self) -> dict:
        out: dict = {}
        for key, (field, widget) in self._inputs.items():
            if field.kind == "check":
                if widget.isChecked():
                    out[key] = True
            elif field.kind == "choice":
                value = widget.currentData()
                if value not in (None, ""):
                    out[key] = str(value)
            elif field.kind == "int":
                if widget.value():
                    out[key] = int(widget.value())
            elif field.kind == "float":
                if abs(widget.value()) > 1e-9:
                    out[key] = float(widget.value())
            elif field.kind == "mb":
                if widget.value():
                    out[key] = int(round(widget.value() * 1024 * 1024))
            else:
                text = widget.text().strip()
                if text:
                    out[key] = text
        return out

    def _filter(self) -> cvt.Filter:
        raw = self._filters["exts"].text().replace("，", ",").split(",")
        min_size = int(self._filters["min_size"].value() * 1024 * 1024)
        max_size = int(self._filters["max_size"].value() * 1024 * 1024)
        return cvt.Filter(
            exts=[item.strip() for item in raw if item.strip()],
            name_contains=self._filters["name_contains"].text().strip(),
            min_size=min_size, max_size=max_size or None)

    def _confirm(self) -> None:
        kind = self._kind
        if kind in ("delete", "dedup"):
            if not _ask(self, "确认删除",
                        "这一步会删除文件。执行前会先备份，事后可以在结果区整批撤销。"
                        "\n\n继续吗？", yes="删除"):
                return
        self.accept()

    def result_step(self) -> cvt.Step:
        return cvt.Step(self._kind, self._params(), self._filter(),
                        id=(self._step.id if self._step else ""))


# ---------------------------------------------------------------------------
# 小控件
# ---------------------------------------------------------------------------
def _pill(text: str, tip: str = "") -> QPushButton:
    """次级动作：灰底胶囊。和虚线的「添加」形成主次，别抢主按钮的注意力。"""
    button = QPushButton(text)
    button.setFont(theme.font(8.5))
    button.setFixedHeight(30)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __TEXT__; background: __INK10__;"
        " border: 1px solid __INK18__; border-radius: 15px; padding: 0 14px; }"
        "QPushButton:hover { background: __INK20__; }"
        "QPushButton:focus { border-color: __ACCENT__; }"
        "QPushButton:disabled { color: __MUTED__; background: __INK6__;"
        " border-color: __INK12__; }")
    return button


def _dashed(text: str, accent: bool = False, tip: str = "") -> QPushButton:
    """虚线按钮：页面里所有「往里加东西」的动作都用它。

    主入口（加文件）用强调色描边，次要入口（加文件夹、加步骤）用灰描边——
    两者同形不同重，扫一眼就知道该点哪个。
    """
    button = QPushButton(text)
    button.setFont(theme.font(8.5))
    button.setFixedHeight(32)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    if accent:
        style = ("QPushButton { color: __ACCENT__; background: transparent;"
                 " border: 1px dashed __INK30__; border-radius: 8px; padding: 0 14px; }"
                 "QPushButton:hover { background: %s; border-color: %s; }"
                 % (theme.accent_rgba(24 / 255), theme.accent_rgba(120 / 255)))
    else:
        style = ("QPushButton { color: __TEXT__; background: transparent;"
                 " border: 1px dashed __INK18__; border-radius: 8px; padding: 0 14px; }"
                 "QPushButton:hover { background: __INK8__; border-color: __INK30__; }")
    button.setStyleSheet(
        style + "QPushButton:focus { border: 1px solid __ACCENT__; }"
        "QPushButton:disabled { color: __MUTED__;"
        " background: transparent; border-color: __INK12__; }")
    return button


def _primary(text: str, tip: str = "") -> QPushButton:
    """本页唯一的主按钮。其余动作都是描边、虚线或纯文字，只有它上实色。"""
    button = QPushButton(text)
    button.setFont(theme.font(8.5, QFont.Weight.DemiBold))
    button.setFixedHeight(28)
    button.setMinimumWidth(72)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    _paint_primary(button, False)
    return button


def _paint_primary(button: QPushButton, running: bool) -> None:
    """执行中同一个按钮换成「停止」，样式也跟着从实色转成危险描边。"""
    if running:
        button.setStyleSheet(
            "QPushButton { color: %s; background: transparent;"
            " border: 1px solid rgba(255,69,58,0.45); border-radius: 14px;"
            " padding: 0 16px; }"
            "QPushButton:hover { background: rgba(255,69,58,0.14); }"
            "QPushButton:focus { border-color: __ACCENT__; }"
            % theme.DANGER.name())
    else:
        button.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 14px; padding: 0 16px; }"
            "QPushButton:hover { background: %s; }"
            "QPushButton:focus { border: 1px solid __TEXT__; }"
            "QPushButton:disabled { color: __MUTED__; background: __INK12__; }"
            % (theme.ACCENT.name(), theme.accent_hover()))


def _write_chip() -> QLabel:
    """「会改动原文件」的行内标记：一个字的小方牌。

    不用整句：这句话原来每行重复一遍，三步就三遍。改成标记之后，「是哪几步」
    看方牌，「有几步」看步骤抬头的那一句——同一件事只说一次。
    牌面文字用正文色而不是红色：8pt 的红字在浅色底上只有 3.5:1，读不清；
    红只留在底色的淡染上，语义由抬头那句和悬停说明补足。
    """
    chip = QLabel("改")
    # 只锁高度：英文是「Mod」，固定 18px 会把字切掉，宽度跟着字走
    chip.setFixedHeight(18)
    chip.setMinimumWidth(18)
    chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
    chip.setFont(theme.font(7.5, QFont.Weight.DemiBold))
    chip.setStyleSheet(
        "QLabel { color: __TEXT__; background: %s; border-radius: 5px; }"
        % theme.rgba(theme.DANGER, 51))
    chip.setToolTip("这一步会改动或删除原文件。执行前会再确认一次，事后可以撤销。")
    chip.setAccessibleName("会改动原文件")
    return chip


class _QueueRow(QFrame):
    """队列里的一行：名称 + 大小 + 圆形×。

    右侧的 × 只把文件移出列表，**不删磁盘文件**。26px 是桌面端 20 pt 下限
    对应的像素尺寸，再小就不好点了。
    """

    removed = Signal(object)

    def __init__(self, path: Path, meta: str, note: str = "",
                 note_color=None) -> None:
        super().__init__()
        self.path = Path(path)
        self.setObjectName("queueRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(34)
        self.setStyleSheet(
            "QFrame#queueRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 2, 4, 2)
        row.setSpacing(8)
        name = ElidedLabel(self.path.name, theme.font(8.5), theme.TEXT)
        name.setToolTip(str(self.path))
        row.addWidget(name, 1)
        row.addWidget(_muted(meta, 8.5))
        if note:
            row.addWidget(_label(note, 8.5, note_color or theme.TEXT_MUTED))
        remove = QPushButton("×")
        remove.setFixedSize(26, 26)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip("从列表移除（不会删除原文件）")
        remove.setStyleSheet(
            "QPushButton { color: __MUTED__; background: transparent; border: none;"
            " font-size: 15px; }"
            "QPushButton:hover { color: __TEXT__; background: __INK20__;"
            " border-radius: 13px; }"
            "QPushButton:disabled { color: __INK34__; }")
        remove.clicked.connect(lambda: self.removed.emit(self.path))
        row.addWidget(remove)


class _StepList(QWidget):
    """装步骤行的容器：接住拖放，按落点算插到第几位。

    拖的时候只在行与行之间画一条强调色横线，松手才改顺序——中途重排布局的话，
    行会在指针下面跳来跳去，反而看不清要插到哪儿。
    """

    reordered = Signal(int, int)          # (原位置, 插入位置)
    MIME = "application/x-vesper-step"

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(5)
        self._indicator = -1

    # ---------------------------------------------------------------- 拖放
    def dragEnterEvent(self, event) -> None:       # noqa: N802 - Qt 入口
        if event.mimeData().hasFormat(self.MIME):
            self._indicator = self._indicator_y(event.position().toPoint().y())
            self.update()
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:        # noqa: N802
        if not event.mimeData().hasFormat(self.MIME):
            return
        self._indicator = self._indicator_y(event.position().toPoint().y())
        self.update()
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:       # noqa: N802
        self._indicator = -1
        self.update()

    def dropEvent(self, event) -> None:            # noqa: N802
        if not event.mimeData().hasFormat(self.MIME):
            return
        self._indicator = -1
        self.update()
        try:
            source = int(bytes(event.mimeData().data(self.MIME)).decode("ascii"))
        except (TypeError, ValueError):
            return
        self.reordered.emit(source, self._insert_index(event.position().toPoint().y()))
        event.acceptProposedAction()

    def paintEvent(self, event) -> None:           # noqa: N802
        super().paintEvent(event)
        if self._indicator < 0:
            return
        painter = QPainter(self)
        pen = QPen(theme.ACCENT)
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawLine(2, self._indicator, self.width() - 2, self._indicator)

    # ---------------------------------------------------------------- 几何
    def _rows(self) -> list[QWidget]:
        out = []
        for index in range(self.box.count()):
            widget = self.box.itemAt(index).widget()
            if isinstance(widget, (_StepRow, _DraftRow)) and widget.isVisible():
                out.append(widget)
        return out

    def _insert_index(self, y: int) -> int:
        rows = self._rows()
        for index, row in enumerate(rows):
            if y < row.geometry().center().y():
                return index
        return len(rows)

    def _indicator_y(self, y: int) -> int:
        rows = self._rows()
        if not rows:
            return 0
        index = self._insert_index(y)
        if index <= 0:
            return rows[0].geometry().top()
        if index >= len(rows):
            return rows[-1].geometry().bottom()
        return rows[index].geometry().top() - self.box.spacing() // 2


class _StepRow(QFrame):
    """一步：序号徽章 + 名称（参数摘要跟在后面）+ 改动标记 +「编辑」+「×」。

    会动原文件的步骤只标一个「改」字小牌，不写整句「改动原文件」：一句话在
    三步里重复三遍，读起来比不看还累。整句只在两处出现——步骤抬头（几句
    合一句）和执行前的确认框（真要动手的那一刻）。
    """

    edited = Signal(int)
    removed = Signal(int)
    moved = Signal(int, int)               # (混合序列位置, -1 上移 / +1 下移)

    def __init__(self, pos: int, index: int, step: cvt.Step,
                 out_dir: Path | None = None, total: int = 0,
                 name: str = "") -> None:
        super().__init__()
        self.pos = pos
        self.index = index
        self.step = step
        self._press = QPoint()
        self.setObjectName("stepRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # 键盘也要能调序：拖放是唯一的鼠标路径，不给替代方案等于把只用键盘
        # 的人挡在门外。选中一行后按 Ctrl+↑/↓。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("按住拖动可以调整先后顺序；选中后 Ctrl+↑/↓ 也能移动")
        self.setStyleSheet(
            "QFrame#stepRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 8, 4)
        row.setSpacing(8)

        badge = QLabel(str(pos + 1))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(22, 22)
        badge.setFont(theme.font(8.5, QFont.Weight.DemiBold))
        badge.setStyleSheet(
            "QLabel { color: __TEXT__; background: __INK14__; border-radius: 11px; }")
        row.addWidget(badge)

        row.addWidget(_label(step.label, 9, weight=QFont.Weight.DemiBold))
        extra = change_note(step, out_dir, total, name)
        if extra and extra != step.label:
            summary = ElidedLabel("· " + extra, theme.font(8.5),
                                  theme.TEXT_MUTED, translatable=True)
            summary.setToolTip(extra)
            row.addWidget(summary, 1)
        else:
            row.addStretch(1)

        if cvt.writes_of([step]):
            row.addWidget(_write_chip())

        edit = QPushButton("编辑")
        edit.setFont(theme.font(8))
        edit.setFixedHeight(24)
        edit.setMinimumWidth(46)
        edit.setCursor(Qt.CursorShape.PointingHandCursor)
        edit.setToolTip("改这一步的参数")
        edit.setStyleSheet(
            "QPushButton { color: __TEXT__; background: __INK12__;"
            " border: 1px solid __INK18__; border-radius: 12px; padding: 0 10px; }"
            "QPushButton:hover { background: __INK20__; border-color: __INK28__; }"
            "QPushButton:disabled { color: __INK34__; background: transparent;"
            " border-color: __INK12__; }")
        edit.clicked.connect(lambda: self.edited.emit(index))
        row.addWidget(edit)

        remove = QPushButton("×")
        remove.setFixedSize(26, 26)
        remove.setCursor(Qt.CursorShape.PointingHandCursor)
        remove.setToolTip("移除这一步（磁盘上的文件不动）")
        remove.setStyleSheet(
            "QPushButton { color: __MUTED__; background: transparent; border: none;"
            " font-size: 15px; }"
            "QPushButton:hover { color: %s; background: rgba(255,69,58,0.14);"
            " border-radius: 13px; }"
            "QPushButton:disabled { color: __INK34__; }" % theme.DANGER.name())
        remove.clicked.connect(lambda: self.removed.emit(index))
        row.addWidget(remove)

    # ---------------------------------------------------------------- 键盘
    def keyPressEvent(self, event) -> None:        # noqa: N802
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)):
            self.moved.emit(self.pos, -1 if event.key() == Qt.Key.Key_Up else 1)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:           # noqa: N802
        super().paintEvent(event)
        if not self.hasFocus():
            return
        # 焦点环：没有它，键盘用户看不出「现在动的是哪一行」。
        painter = QPainter(self)
        pen = QPen(theme.ACCENT)
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)

    # ---------------------------------------------------------------- 拖动
    def mousePressEvent(self, event) -> None:      # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:       # noqa: N802
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        moved = event.position().toPoint() - self._press
        if moved.manhattanLength() < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_StepList.MIME, str(self.pos).encode("ascii"))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(self._press)
        drag.exec(Qt.DropAction.MoveAction)


class _DraftRow(QFrame):
    """刚点「添加步骤」时出现的那一行：先占位，操作在行内选。

    它也能拖：想插到中间就先放一个空行，拖到位再选操作。
    """

    pick_requested = Signal()
    cancelled = Signal()

    def __init__(self, pos: int) -> None:
        super().__init__()
        self.pos = pos
        self._press = QPoint()
        self.setObjectName("draftRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("先选一个操作；也可以按住拖到别的位置")
        self.setStyleSheet(
            "QFrame#draftRow { background: transparent;"
            " border: 1px dashed __INK24__; border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 8, 4)
        row.setSpacing(10)

        badge = QLabel(str(pos + 1))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(22, 22)
        badge.setFont(theme.font(8, QFont.Weight.DemiBold))
        badge.setStyleSheet(
            "QLabel { color: __MUTED__; background: transparent;"
            " border: 1px dashed __INK24__; border-radius: 11px; }")
        row.addWidget(badge)

        self.pick_btn = _dashed("选择操作…", True, "按当前文件的类型列出可用操作")
        self.pick_btn.setFixedHeight(26)
        self.pick_btn.clicked.connect(lambda: self.pick_requested.emit())
        row.addWidget(self.pick_btn)
        row.addStretch(1)

        cancel = QPushButton("×")
        cancel.setFixedSize(26, 26)
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setToolTip("不要这一步")
        cancel.setStyleSheet(
            "QPushButton { color: __MUTED__; background: transparent; border: none;"
            " font-size: 15px; }"
            "QPushButton:hover { color: __TEXT__; background: __INK20__;"
            " border-radius: 13px; }")
        cancel.clicked.connect(lambda: self.cancelled.emit())
        row.addWidget(cancel)

    # ---------------------------------------------------------------- 拖动
    def mousePressEvent(self, event) -> None:      # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:       # noqa: N802
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        moved = event.position().toPoint() - self._press
        if moved.manhattanLength() < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_StepList.MIME, str(self.pos).encode("ascii"))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(self._press)
        drag.exec(Qt.DropAction.MoveAction)


class _RunRow(QFrame):
    """一条执行记录：勾选框 + 时间 + 目录 + 改动数；点行本身展开详情。"""

    opened = Signal(str)
    picked = Signal(str, bool)

    def __init__(self, info: cvt.RunInfo, checked: bool = False) -> None:
        super().__init__()
        self.run_id = info.run_id
        self.setObjectName("runRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QFrame#runRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }"
            "QFrame#runRow:hover { background: __INK10__; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 2, 8, 2)
        row.setSpacing(8)

        self._box = QCheckBox()
        self._box.setChecked(bool(checked))
        self._box.setCursor(Qt.CursorShape.PointingHandCursor)
        self._box.setToolTip("勾选后可以在上方批量撤销或删除")
        self._box.setStyleSheet(
            "QCheckBox::indicator { width: 14px; height: 14px; border-radius: 4px;"
            " border: 1px solid __INK30__; background: transparent; }"
            "QCheckBox::indicator:hover { border-color: %s; }"
            "QCheckBox::indicator:checked { background: %s; border-color: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.name(), theme.ACCENT.name()))
        self._box.toggled.connect(self._on_toggle)
        row.addWidget(self._box)
        self._paint(checked)

        row.addWidget(_label(info.when, 8, weight=QFont.Weight.DemiBold))
        row.addWidget(ElidedLabel(info.root or "?", theme.font(8),
                                  theme.TEXT_MUTED), 1)
        row.addWidget(_muted("%d 项改动" % info.changes, 8))

    def _on_toggle(self, on: bool) -> None:
        self._paint(on)          # 只是重画自己，不重建行，避免拖动勾选时闪
        self.picked.emit(self.run_id, on)

    def _paint(self, checked: bool) -> None:
        """勾中的整行换成强调色底：14px 的小方框不够一眼看出来。"""
        if checked:
            sheet = ("QFrame#runRow { background: %s; border: 1px solid %s;"
                     " border-radius: 8px; }"
                     "QFrame#runRow:hover { background: %s; }"
                     % (theme.accent_rgba(0.16), theme.accent_rgba(0.55),
                        theme.accent_rgba(0.24)))
        else:
            sheet = ("QFrame#runRow { background: __INK8__;"
                     " border: 1px solid __INK14__; border-radius: 8px; }"
                     "QFrame#runRow:hover { background: __INK10__; }")
        self.setStyleSheet(sheet)

    def mouseReleaseEvent(self, event) -> None:   # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.opened.emit(self.run_id)
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# 后台执行
# ---------------------------------------------------------------------------
class _Worker(QThread):
    """一个线程跑完整条流水线；进度按文件逐个发回界面。"""

    tick = Signal(object)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, files, steps, out_dir, root, cancel, parent=None) -> None:
        super().__init__(parent)
        self._files = files
        self._steps = steps
        self._out_dir = out_dir
        self._root = root
        self._cancel = cancel

    def run(self) -> None:                       # noqa: D401 - Qt 入口
        try:
            result = cvt.execute(self._files, self._steps, root=self._root,
                                 out_dir=self._out_dir, cancel=self._cancel,
                                 on_progress=self.tick.emit)
            self.done.emit(result)
        except Exception as exc:                 # noqa: BLE001 - 线程里必须兜住
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
class ConvertPage(Page, DropArea):
    """文件处理：一批文件 + 一串步骤，先预览再执行，事后可撤销。

    **操作跟着文件走**：页面上没有「模式」。加进来什么类型的文件，就只把这
    几类能用的操作摆进「添加步骤」菜单——图片给缩放压缩，文档给转格式/取字，
    文本给查找替换，音频给转码。类型判不出来时只剩整理类（改名/打包/删除），
    照样能用完，不会出现「这个操作对我的文件没意义」。
    """

    def __init__(self, registry=None, settings: Settings | None = None,
                 parent=None) -> None:
        # MRO：ConvertPage → Page → DropArea → QWidget。Page 的 super().__init__
        # 会顺路跑 DropArea.__init__，拖放因此直接生效。
        super().__init__("文件处理", "", parent)
        self.subtitle.setVisible(False)
        self.registry = registry
        self._settings = settings or Settings.load()
        self._plugin_id = ""
        self._view_id = ""
        self._files: list[Path] = []
        self._steps: list[cvt.Step] = []
        self._drafts: list[int] = []   # 空白步骤所在的位置（混合序列下标）
        self._last: cvt.RunResult | None = None
        self._open_run: str | None = None      # 展开了详情的那条记录
        self._picked: set[str] = set()         # 勾选待批量处理的记录
        self._worker: _Worker | None = None
        self._cancel = threading.Event()
        self._closed = False
        self._targets: list[tuple[str, str]] = [("PDF", "pdf")]

        self._build()
        self._load_rule()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(lambda pg=self: pg.shutdown())

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        self.files_dropped.connect(lambda items, pg=self: pg._add_paths(items))

        # 页面的滚动区只把内容撑到 minimumSizeHint：这个页面一屏放不下（文件 +
        # 步骤 + 预览 + 历史），不把布局的最小高度算进去，多出来的部分会被压成
        # 一条线，行与行直接叠在一起。
        self.body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        # 首屏内容较少时上下留白，别让整块贴在标题下面。上下按 1:2 分多余空间，
        # 卡片就落在偏上三分之一处——正中间会显得整页在「浮」，贴顶又太紧。
        self.body.addStretch(1)

        # 文件、步骤、输出到同在一张卡里：三段读下来就是「选什么 → 做什么 →
        # 放哪儿」，最后一行是执行按钮。
        card = Card()
        card.body.setSpacing(8)

        # ---- 文件：抬头右侧就是唯一的入口，文件和文件夹都从这一个按钮进
        files_head = QHBoxLayout()
        files_head.setSpacing(8)
        files_head.addWidget(_label("文件", 9, weight=QFont.Weight.DemiBold))
        self._file_count = _muted("0 个", 8.5)
        files_head.addWidget(self._file_count)
        self._kinds_label = _muted("", 8.5)
        files_head.addWidget(self._kinds_label)
        files_head.addStretch(1)
        self._clear_files_btn = _ghost("清空", "把文件移出列表（不删磁盘文件）")
        self._clear_files_btn.clicked.connect(lambda: self._clear_files())
        files_head.addWidget(self._clear_files_btn)
        self._add_btn = _dashed("＋ 添加…", True, "添加文件，或者整个文件夹")
        self._add_btn.clicked.connect(lambda: self._pick_any())
        files_head.addWidget(self._add_btn)
        card.body.addLayout(files_head)

        self._file_box = QVBoxLayout()
        self._file_box.setSpacing(5)
        card.body.addLayout(self._file_box)

        card.body.addWidget(_hline())

        # ---- 步骤
        step_head = QHBoxLayout()
        step_head.setSpacing(8)
        step_head.addWidget(_label("步骤", 9, weight=QFont.Weight.DemiBold))
        self._step_count = _muted("", 8.5)
        step_head.addWidget(self._step_count)
        # 会动原文件这件事，在这一行说一次；每行只留一个「改」字小牌。
        self._write_hint = _label("", 8.5, _danger_text())
        self._write_hint.setVisible(False)
        step_head.addWidget(self._write_hint)
        step_head.addStretch(1)
        self._add_step_btn = _dashed("＋ 添加步骤", False,
                                     "按当前文件的类型列出可用操作")
        self._add_step_btn.clicked.connect(lambda: self._begin_step())
        step_head.addWidget(self._add_step_btn)
        card.body.addLayout(step_head)

        self._step_list = _StepList()
        self._step_list.reordered.connect(lambda a, b, pg=self: pg._drop_step(a, b))
        self._step_box = self._step_list.box       # 渲染代码沿用这个名字
        card.body.addWidget(self._step_list)

        card.body.addWidget(_hline())

        # ---- 输出到：路径后面紧跟一个小小的「更改」，不跟执行抢位置
        out_row = QHBoxLayout()
        out_row.setContentsMargins(0, 1, 0, 1)
        out_row.setSpacing(6)
        out_label = _label("输出到", 9, weight=QFont.Weight.DemiBold)
        out_label.setFixedWidth(52)
        out_row.addWidget(out_label)
        self._out_label = _muted("", 8.5)
        out_row.addWidget(self._out_label)
        self._out_btn = _tiny("更改…", "换个输出文件夹")
        self._out_btn.clicked.connect(lambda: self._pick_out())
        out_row.addWidget(self._out_btn)
        out_row.addStretch(1)
        card.body.addLayout(out_row)

        # ---- 最后一行只有执行按钮：它跑起来原地变「停止」，进度在上方抬头里
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 2, 0, 0)
        foot.setSpacing(12)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda pg=self: pg._status_line(""))

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(6)
        self._bar.setStyleSheet(
            "QProgressBar { background: __INK8__; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background: %s; border-radius: 3px; }"
            % theme.ACCENT.name())
        foot.addWidget(self._bar, 1)
        self._start_btn = _primary("执行", "按上面的步骤处理这些文件")
        self._start_btn.clicked.connect(lambda: self._on_start())
        foot.addWidget(self._start_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(foot)
        self.body.addWidget(card)

        self._status = _muted("", 8.5)
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        self.body.addWidget(self._status)

        # ---- 最近执行：这一页唯一的折叠控件
        self._history_toggle = QPushButton("▸ 最近执行")
        self._history_toggle.setCheckable(True)
        self._history_toggle.setChecked(False)
        self._history_toggle.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._history_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._history_toggle.setStyleSheet(
            "QPushButton { color: __TEXT__; background: transparent; border: none;"
            " text-align: left; padding: 4px 0; }"
            "QPushButton:hover { color: __SOFT__; }")
        self._history_toggle.toggled.connect(
            lambda on, pg=self: pg._toggle_history(on))
        hist_head = QHBoxLayout()
        hist_head.setSpacing(8)
        hist_head.addWidget(self._history_toggle)
        hist_head.addStretch(1)
        self._all_box = QCheckBox("全选")
        self._all_box.setFont(theme.font(8))
        self._all_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self._all_box.toggled.connect(lambda on, pg=self: pg._toggle_all(on))
        hist_head.addWidget(self._all_box)
        self._undo_many = _ghost("撤销选中", "把这几次执行全部还原")
        self._undo_many.clicked.connect(lambda: self._undo_selected())
        hist_head.addWidget(self._undo_many)
        self._forget_many = _ghost("删除选中", "只删记录与备份，已经处理好的文件不动")
        self._forget_many.clicked.connect(lambda: self._forget_selected())
        hist_head.addWidget(self._forget_many)
        self.body.addLayout(hist_head)

        self._history_body = QWidget()
        history = QVBoxLayout(self._history_body)
        history.setContentsMargins(0, 0, 0, 0)
        history.setSpacing(6)
        self._history_box = QVBoxLayout()
        self._history_box.setSpacing(6)
        history.addLayout(self._history_box)
        self._history_body.setVisible(False)
        self.body.addWidget(self._history_body)
        self.body.addStretch(2)      # 下边留两倍：卡片因此略高于正中

        self._render_files()
        self._render_history()
        self._refresh_header()

    # ---------------------------------------------------------------- 设置
    def _say(self, text: str) -> None:
        """页头的临时状态行：结果、导出、撤销这些一次性消息走这里；空了就收起。"""
        # 状态行是跑起来之后才出现的，切语言时它不重建，所以就地翻。
        # 用 translate 而不是 localize_widget：后者在中文模式下会把文字「还原」
        # 成上一次记下的原文，刚写进去的这条提示会被冲掉。
        self.subtitle.setText(translate(text))
        self.subtitle.setVisible(bool(text))

    def _progress(self, text: str) -> None:
        """抬头下方的实时进度；跑完清空，把那一行还回空白。"""
        self._say(text)

    def _status_line(self, text: str, warn: bool = False) -> None:
        self._status.setText(translate(text))
        self._status.setStyleSheet(
            "color: %s;" % (theme.DANGER if warn else theme.TEXT_MUTED).name())
        self._status.setVisible(bool(text))
        # 提醒类的自己消失；警告留着，等下一次操作再清。
        self._status_timer.stop()
        if text and not warn:
            self._status_timer.start(4000)

    def _out_dir(self) -> Path:
        raw = (self._settings.convert_dir or "").strip()
        return Path(raw) if raw else paths.data_dir() / "Processed"

    def _save(self) -> None:
        try:
            self._settings.save()
        except OSError as exc:
            log.warning("文件处理页的设置没能保存：%s", exc)

    def _load_rule(self) -> None:
        """读回步骤。旧版按模式存的那份（`fileproc_rules`）取第一个非空的迁过来。"""
        steps: list[cvt.Step] = []
        legacy_modes = str(getattr(self._settings, "fileproc_rules", "") or "")
        if legacy_modes:
            try:
                pipelines = cvt.loads_modes(legacy_modes)
                for key in ("doc", "proc", "tex"):
                    if pipelines.get(key):
                        steps = list(pipelines[key])
                        break
            except (ValueError, TypeError) as exc:
                log.warning("旧的多模式步骤读不出来：%s", exc)

        if not steps:
            raw = str(getattr(self._settings, "fileproc_rule", "") or "")
            if raw:
                try:
                    _name, steps = cvt.loads(raw)
                except (ValueError, KeyError, TypeError) as exc:
                    log.warning("上次的步骤读不出来，改用默认：%s", exc)
        self._steps = steps
        self._render_steps()

    def _persist_rule(self) -> None:
        try:
            self._settings.fileproc_rule = cvt.dumps(self._steps)
        except (TypeError, ValueError) as exc:
            log.warning("步骤存不下来：%s", exc)
            return
        self._save()

    # ---------------------------------------------------------------- 渲染
    def _keys(self) -> list[tuple[str, int]]:
        """按显示顺序把「真步骤」和「空行」排成一列。

        空行只在 `_drafts` 里记位置；这里把它还原成序列，序号、拖动、插入都
        以这个序列为准，所以空行也能参与调序。
        """
        total = len(self._steps) + len(self._drafts)
        keys: list = [None] * total
        for slot in sorted(set(self._drafts)):
            # 位置可能因为删掉一个步骤而越界：跳过，绝不在这里抛异常——
            # 抛出去的结果是「步骤数还写着 2 步，行却全没了」。
            if 0 <= slot < total and keys[slot] is None:
                keys[slot] = ("draft", 0)
        steps = iter(range(len(self._steps)))
        for index in range(total):
            if keys[index] is None:
                keys[index] = ("step", next(steps))
        draft_no = 0
        for index, key in enumerate(keys):
            if key[0] == "draft":
                keys[index] = ("draft", draft_no)
                draft_no += 1
        return keys

    def _render_steps(self) -> None:
        _drop_layout(self._step_box)
        total = len(self._files)
        only = self._files[0].name if total == 1 else ""
        for pos, (kind, index) in enumerate(self._keys()):
            if kind == "step":
                row = _StepRow(pos, index, self._steps[index], self._out_dir(),
                               total, only)
                row.edited.connect(lambda i, pg=self: pg._edit_step(i))
                row.removed.connect(lambda i, pg=self: pg._remove_step(i))
                row.moved.connect(lambda p, d, pg=self: pg._nudge_step(p, d))
                self._step_box.addWidget(row)
            else:
                draft = _DraftRow(pos)
                draft.pick_requested.connect(
                    lambda d=draft, pg=self: pg._open_step_menu(d.pick_btn, d))
                draft.cancelled.connect(lambda pg=self: pg._cancel_draft())
                self._step_box.addWidget(draft)
        self._step_count.setText(str(len(self._steps)) if self._steps else "")
        self._sync_write_hint()
        self._refresh_header()

    def _sync_write_hint(self) -> None:
        """抬头那一句：有几步会动原文件。为零时整句收起来。"""
        writes = cvt.writes_of(self._steps)
        self._write_hint.setText("· %d 步会改动原文件" % len(writes) if writes else "")
        self._write_hint.setVisible(bool(writes))

    def _render_files(self) -> None:
        _drop_layout(self._file_box)
        # 空着的时候不写「0 个」：没有东西可数，抬头留住就行，动作在右边。
        self._file_count.setText(str(len(self._files)) if self._files else "")
        self._clear_files_btn.setVisible(bool(self._files))
        kinds = kinds_of(self._files)
        total = len(self._files)
        # 计数只写数字（英文不用另写单位），种类跟在后面，中间隔一个点；
        # 只有一类时不再报数：「3 · 图片 3」等于把同一个数字说两遍。
        kinds_text = " · ".join(KIND_NAMES[name] if count == total
                                else "%s %d" % (KIND_NAMES[name], count)
                                for name, count in kinds.items())
        self._kinds_label.setText("· " + kinds_text if kinds_text else "")
        for path in self._files[:8]:
            try:
                size = human_size(path.stat().st_size)
            except OSError:
                size = "找不到"
            row = _QueueRow(path, size)
            row.removed.connect(lambda p, pg=self: pg._remove_file(p))
            self._file_box.addWidget(row)
        if len(self._files) > 8:
            self._file_box.addWidget(
                _muted("另有 %d 个文件未列出" % (len(self._files) - 8), 8.5))
        self._refresh_header()

    def _render_history(self) -> None:
        _drop_layout(self._history_box)
        try:
            runs = cvt.listing(5)
        except OSError:
            return
        visible = bool(runs)
        self._history_toggle.setVisible(visible)
        self._sync_history_head(visible)
        if not visible:
            self._picked.clear()
            self._open_run = None
            self._history_toggle.setChecked(False)
            self._history_body.setVisible(False)
            self._sync_pick()
            return
        # 记录删掉后，勾选和展开状态跟着清掉，别留着指向不存在的行。
        alive = {info.run_id for info in runs}
        self._picked &= alive
        if self._open_run and self._open_run not in alive:
            self._open_run = None
        for info in runs:
            row = _RunRow(info, info.run_id in self._picked)
            row.opened.connect(lambda rid, pg=self: pg._open_detail(rid))
            row.picked.connect(lambda rid, on, pg=self: pg._pick(rid, on))
            self._history_box.addWidget(row)
            if info.run_id == self._open_run:
                self._history_box.addWidget(self._detail_card(info))
        self._sync_pick()
        self._relocalize()

    def _detail_card(self, info: cvt.RunInfo) -> QWidget:
        """点开某条记录后才出现的详情：改动构成 + 三个动作。"""
        card = Card(padding=14)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(_label(info.when, 9, weight=QFont.Weight.DemiBold))
        head.addWidget(ElidedLabel(info.root or "?", theme.font(8.5),
                                   theme.TEXT_MUTED), 1)
        head.addWidget(_muted("%d 项改动" % info.changes, 8.5))
        card.body.addLayout(head)

        journal = cvt.load_journal(info.run_id)
        if journal is None:
            card.body.addWidget(_muted(
                "日志已经清理，这一条看不到细节，也不能再撤销。", 8.5))
        else:
            counts: dict[str, int] = {}
            for entry in journal.entries:
                name = _ACTION_NAMES.get(entry["action"], entry["action"])
                counts[name] = counts.get(name, 0) + 1
            detail = " · ".join("%s %d" % pair for pair in counts.items())
            card.body.addWidget(_muted(
                "共 %d 项：%s" % (len(journal.entries), detail or "无"), 8.5))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        target = (journal.out_dir if journal is not None else None) or Path(info.root or "")
        open_btn = _pill("打开目录")
        open_btn.clicked.connect(lambda: self._open_path(Path(target)))
        buttons.addWidget(open_btn)
        undo_btn = _pill("撤销这次", "还原这次执行的全部改动")
        undo_btn.clicked.connect(lambda: self._undo_run(info.run_id))
        undo_btn.setEnabled(journal is not None)
        buttons.addWidget(undo_btn)
        forget_btn = _pill("删除记录", "只删记录与备份，已经处理好的文件不动")
        forget_btn.clicked.connect(lambda: self._forget_run(info.run_id))
        buttons.addWidget(forget_btn)
        if self._last is not None and self._last.run_id == info.run_id:
            export_btn = _pill("导出报告")
            export_btn.clicked.connect(lambda: self._export())
            buttons.addWidget(export_btn)
        buttons.addStretch(1)
        card.body.addLayout(buttons)

        # 缩进 + 强调色描边：让它看得出是「上面那条的详情」，不是又一条记录。
        card.setStyleSheet(
            "QFrame#card { background: __INK6__; border: 1px solid %s;"
            " border-radius: 12px; }" % theme.accent_rgba(0.35))
        holder = QWidget()
        wrap = QHBoxLayout(holder)
        wrap.setContentsMargins(26, 0, 0, 2)
        wrap.addWidget(card)
        return holder

    def _open_detail(self, run_id: str) -> None:
        self._open_run = None if self._open_run == run_id else run_id
        self._render_history()

    def _pick(self, run_id: str, on: bool) -> None:
        if on:
            self._picked.add(run_id)
        else:
            self._picked.discard(run_id)
        self._sync_pick()

    def _toggle_all(self, on: bool) -> None:
        runs = cvt.listing(5)
        self._picked = {info.run_id for info in runs} if on else set()
        self._render_history()

    def _sync_pick(self) -> None:
        count = len(self._picked)
        for button, text in ((self._undo_many, "撤销选中"),
                             (self._forget_many, "删除选中")):
            button.setEnabled(bool(count))
            button.setText(translate(text + (" (%d)" % count if count else "")))
        runs = cvt.listing(5)
        self._all_box.blockSignals(True)
        self._all_box.setChecked(bool(runs) and count >= len(runs))
        self._all_box.blockSignals(False)

    def _undo_selected(self) -> None:
        runs = [info for info in cvt.listing(5) if info.run_id in self._picked]
        if not runs:
            return
        if not _ask(self, "撤销选中的执行",
                    "会按相反顺序还原这 %d 次执行的改动。\n\n继续吗？" % len(runs), yes="撤销"):
            return
        ok = fail = 0
        problems: list[str] = []
        for info in runs:
            journal = cvt.load_journal(info.run_id)
            if journal is None:
                fail += 1
                problems.append("有一条日志已经清理，没法撤销")
                continue
            try:
                good, bad, notes = cvt.undo(journal)
            except OSError as exc:
                fail += 1
                problems.append(str(exc))
                continue
            ok += good
            fail += bad
            problems.extend(notes[:2])
        self._picked.clear()
        self._open_run = None
        self._render_history()
        if fail:
            _alert(self, "没能全部还原",
                   "成功 %d 项，失败 %d 项。\n\n%s"
                   % (ok, fail, "\n".join(problems[:6])), error=True)
        else:
            self._status_line("已撤销 %d 次执行（%d 项改动）" % (len(runs), ok))

    def _forget_selected(self) -> None:
        runs = [info for info in cvt.listing(5) if info.run_id in self._picked]
        if not runs or not self._confirm_forget(len(runs)):
            return
        removed = 0
        for info in runs:
            try:
                cvt.remove(info.run_id)
            except OSError as exc:
                log.warning("删不掉记录 %s：%s", info.run_id, exc)
                continue
            removed += 1
        self._picked.clear()
        self._open_run = None
        self._render_history()
        self._status_line("已删除 %d 条记录" % removed)

    def _confirm_forget(self, count: int) -> bool:
        """删记录前的确认；勾了「今日不再弹出」就当天不再问。"""
        today = date.today().isoformat()
        if str(getattr(self._settings, "fileproc_delete_quiet", "") or "") == today:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(translate("删除执行记录"))
        box.setText(
            "删除 %d 条记录（含备份）。\n\n只删记录与备份，已经处理好的文件"
            "不会被改动；删掉之后就不能再撤销对应的执行了。" % count)
        localize_widget(box)
        yes = box.addButton(translate("删除"), QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        quiet = QCheckBox(translate("今日不再弹出"))
        box.setCheckBox(quiet)
        box.exec()
        if box.clickedButton() is not yes:
            return False
        if quiet.isChecked():
            self._settings.fileproc_delete_quiet = today
            self._save()
        return True

    def refresh_language(self) -> None:
        """切了界面语言：把按数据拼出来的那几块重建一遍，再整体翻一次。

        行里的文字是渲染时拼的（步骤名 + 变更说明 + 计数），只靠控件树翻译的话，
        切语言当下能对，但下一次重绘又会按新语言之外的那份原文拼回去。
        """
        self._render_files()
        self._render_steps()
        self._render_history()
        self._refresh_header()
        self._relocalize()

    def _relocalize(self) -> None:
        """重建过控件树就补翻一次。

        英文层是「先摆中文再换字」，只跑在打开页面/切语言这两个时刻。运行中
        新增的文件行、步骤行、记录行都是之后才生出来的，不补这一下就会一直
        停在中文。
        """
        if i18n.LANG == "en":
            localize_widget(self)

    def _refresh_header(self) -> None:
        out_dir = self._out_dir()
        # 路径按像素截断：窗口再窄也不会把「更改」挤到下一行去。
        metrics = QFontMetrics(theme.font(8.5))
        self._out_label.setText(
            metrics.elidedText(str(out_dir), Qt.TextElideMode.ElideMiddle, 420))
        self._out_label.setToolTip(str(out_dir))

        busy = self._worker is not None
        for button in (self._add_btn, self._clear_files_btn, self._out_btn):
            button.setEnabled(not busy)
        # 跑起来之后，这一轮用的文件和步骤就已经定死了：允许继续改，界面显示的
        # 就不是正在跑的那条流水线了。整体禁用比「改了没反应」诚实。
        self._step_list.setEnabled(not busy)
        for index in range(self._file_box.count()):
            widget = self._file_box.itemAt(index).widget()
            if widget is not None:
                widget.setEnabled(not busy)
        # 没有文件就没什么可加的：菜单里只会剩整理类，不如先让按钮点不动。
        self._add_step_btn.setEnabled(not busy and bool(self._files))
        # 一个按钮两种状态：执行 / 停止。文字、样式和槽一起换，不留两个按钮。
        try:
            self._start_btn.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        if busy:
            self._start_btn.setText("停止")
            self._start_btn.setToolTip("停下当前这一轮（已处理的文件不回退）")
            self._start_btn.clicked.connect(lambda: self._on_stop())
        else:
            self._start_btn.setText("执行")
            self._start_btn.setToolTip("按上面的步骤处理这些文件")
            self._start_btn.clicked.connect(lambda: self._on_start())
        _paint_primary(self._start_btn, busy)
        self._start_btn.setEnabled(bool(self._files and self._steps))
        self._relocalize()

    # ---------------------------------------------------------------- 步骤
    def _begin_step(self) -> None:
        """点「添加步骤」只放一个空步骤；可以连着放好几个，再逐个选。"""
        self._drafts.append(len(self._steps) + len(self._drafts))
        self._render_steps()

    def _cancel_draft(self) -> None:
        if not self._drafts:
            return
        self._drafts.pop()
        self._render_steps()

    def _open_step_menu(self, anchor=None, draft=None) -> None:
        """按当前文件的类型与数量列出可用操作；分组之间用分隔线，预设排在最前。"""
        kinds = kinds_of(self._files)
        count = len(self._files)
        menu = QMenu(self)
        templates = templates_for(kinds, count)
        if templates:
            menu.addSection("预设")
            for item in templates:
                action = menu.addAction(item.name)
                action.triggered.connect(
                    lambda _checked=False, tid=item.id: self._apply_template(tid))
        for title, steps in available_steps(kinds, count):
            menu.addSection(title)
            for kind in steps:
                action = menu.addAction(cvt.model.STEP_LABELS.get(kind, kind))
                action.triggered.connect(
                    lambda _checked=False, k=kind, d=draft: self._add_step(k, d))
        target = anchor or self._add_step_btn
        localize_widget(menu)          # 分组名、步骤名、预设名都在这一层换
        menu.exec(target.mapToGlobal(QPoint(0, target.height() + 2)))

    def _apply_template(self, template_id: str) -> None:
        item = next((info for info in cvt.TEMPLATES if info.id == template_id), None)
        if item is None:
            return
        if self._steps:
            if not _ask(self, "替换现有步骤",
                        "「%s」会替换当前的 %d 个步骤。\n\n继续吗？"
                        % (item.name, len(self._steps)), yes="替换"):
                return
        self._steps = list(item.steps)
        self._drafts = []
        self._render_steps()
        self._persist_rule()

    def _add_step(self, kind: str, draft=None) -> None:
        """把空步骤落成一个具体动作，就落在它原来的位置。"""
        step = cvt.Step(kind, default_params(kind))
        slot = None
        if draft is None and self._drafts:
            slot = self._drafts[-1]
            self._drafts.pop()
        elif draft is not None and draft.pos in self._drafts:
            slot = draft.pos
            self._drafts.remove(slot)
        if slot is None:
            self._steps.append(step)
        else:
            # 这个位置之前还有几个空行，插到真步骤里的下标就要往前挪
            before = sum(1 for item in self._drafts if item < slot)
            self._steps.insert(slot - before, step)
            self._drafts = [item - 1 if item > slot else item
                            for item in self._drafts]
        self._render_steps()
        self._persist_rule()

    def _edit_step(self, index: int) -> None:
        if not 0 <= index < len(self._steps):
            return
        step = self._steps[index]
        dialog = _StepDialog(self, step=step, kind=step.type, targets=self._targets)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._steps[index] = dialog.result_step()
        self._render_steps()
        self._persist_rule()

    def _drop_step(self, source: int, insert: int) -> None:
        """拖放：两个下标都是混合序列（真步骤 + 空行）里的位置。"""
        keys = self._keys()
        if not (0 <= source < len(keys)) or not (0 <= insert <= len(keys)):
            return
        if insert > source:
            insert -= 1
        if insert == source:
            return
        keys.insert(insert, keys.pop(source))
        self._steps = [self._steps[index] for kind, index in keys if kind == "step"]
        self._drafts = [pos for pos, (kind, _index) in enumerate(keys)
                        if kind == "draft"]
        self._render_steps()
        self._persist_rule()

    def _nudge_step(self, pos: int, delta: int) -> None:
        """Ctrl+↑/↓：把选中的那行上移/下移一位，移完把焦点还给它。

        行是重建出来的，不还焦点的话按第二下就没反应了。
        """
        keys = self._keys()
        target = pos + delta
        if not (0 <= pos < len(keys)) or not (0 <= target < len(keys)):
            return
        self._drop_step(pos, target + 1 if delta > 0 else target)
        for index in range(self._step_box.count()):
            widget = self._step_box.itemAt(index).widget()
            if isinstance(widget, (_StepRow, _DraftRow)) and widget.pos == target:
                widget.setFocus(Qt.FocusReason.OtherFocusReason)
                break

    def _move_step(self, index: int, target: int) -> None:
        if not (0 <= index < len(self._steps) and 0 <= target < len(self._steps)):
            return
        if index == target:
            return
        step = self._steps.pop(index)
        self._steps.insert(target, step)
        self._render_steps()
        self._persist_rule()

    def _remove_step(self, index: int) -> None:
        if not 0 <= index < len(self._steps):
            return
        # 从混合序列里去掉这一项，空行的位置跟着重算，否则会指向不存在的下标。
        keys = self._keys()
        drop = next(pos for pos, (kind, number) in enumerate(keys)
                    if kind == "step" and number == index)
        keys.pop(drop)
        self._steps = [self._steps[number] for kind, number in keys if kind == "step"]
        self._drafts = [pos for pos, (kind, _number) in enumerate(keys)
                        if kind == "draft"]
        self._render_steps()
        self._persist_rule()

    def _clear_steps(self) -> None:
        if not self._steps:
            return
        if not _ask(self, "清空步骤",
                    "移除全部 %d 个步骤？\n\n磁盘上的文件不会被改动。"
                    % len(self._steps), yes="清空"):
            return
        self._steps = []
        self._drafts = []
        self._render_steps()
        self._persist_rule()

    # ---------------------------------------------------------------- 文件
    def _add_paths(self, items) -> None:
        known = {str(path).lower() for path in self._files}
        added = 0
        for raw in items:
            path = Path(raw)
            key = str(path).lower()
            if key in known:
                continue
            known.add(key)
            self._files.append(path)
            added += 1
        if added:
            self._status_line("")
            self._render_files()

    def _pick_any(self) -> None:
        """一个对话框同时接受文件和文件夹——Windows 原生对话框做不到，用 Qt 的。"""
        dialog = _FilePicker(self, str(Path.home()))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.folder:
            self._add_folder(dialog.folder)
        elif dialog.selectedFiles():
            self._add_paths(dialog.selectedFiles())

    def _add_folder(self, folder: str) -> None:
        try:
            records = cvt.scan.scan(folder, recursive=True)
        except (OSError, ValueError) as exc:
            self._status_line("这个文件夹读不了：%s" % exc, warn=True)
            return
        if not records:
            self._status_line("这个文件夹里没有可处理的文件。", warn=True)
            return
        self._add_paths([record.path for record in records])

    def _remove_file(self, path: Path) -> None:
        self._files = [item for item in self._files
                       if str(item).lower() != str(path).lower()]
        self._render_files()

    def _clear_files(self) -> None:
        if not self._files:
            return
        self._files = []
        self._status_line("")
        self._render_files()

    def _pick_out(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, translate("选择输出目录"),
                                                  str(self._out_dir()))
        if not folder:
            return
        self._settings.convert_dir = folder
        self._save()
        self._render_steps()
        self._refresh_header()

    # ---------------------------------------------------------------- 执行
    def _on_start(self) -> None:
        if self._worker is not None:
            return
        if not self._files:
            self._status_line("先用「添加文件」挑几个要处理的文件。", warn=True)
            return
        if not self._steps:
            self._status_line("点「添加步骤」，按当前文件的类型挑一个操作。", warn=True)
            return
        writes = cvt.writes_of(self._steps)
        if writes:
            lines = ["· %s — %s" % (translate(step.label), translate(step.summary()))
                     for step in writes]
            if not _ask(self, "确认改动原文件",
                        translate("以下步骤会改动或删除原文件：") + "\n\n"
                        + "\n".join(lines) + "\n\n"
                        + translate("删除的文件会先备份；执行完可以在「最近执行」里整批撤销。")
                        + "\n\n" + translate("开始执行吗？"), yes="开始"):
                return

        out_dir = self._out_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _alert(self, "输出目录不可用", str(exc), error=True)
            return

        self._cancel.clear()
        self._last = None
        worker = _Worker(list(self._files), list(self._steps), out_dir, None,
                         self._cancel, self)
        # 必须「lambda + 显式排队」：本页是多继承（Page + DropArea），把绑定方法
        # 直接连到跨线程信号，PySide 找不到接收方——连接看着成功，槽永远不执行，
        # 于是文件都复制好了，界面还停在「准备中…」、按钮还写着「停止」。
        # 裸 lambda 也不行：它没有 QObject 接收方，会退化成在发信号的线程里直接跑。
        queued = Qt.ConnectionType.QueuedConnection
        worker.tick.connect(lambda value, pg=self: pg._on_tick(value), queued)
        worker.done.connect(lambda value, pg=self: pg._on_done(value), queued)
        worker.failed.connect(lambda value, pg=self: pg._on_failed(value), queued)
        worker.finished.connect(lambda pg=self: pg._on_finished(), queued)
        self._worker = worker
        self._bar.setValue(0)
        self._progress("准备中…")
        worker.start()
        self._refresh_header()

    def _on_tick(self, progress) -> None:
        if self._closed or not isinstance(progress, cvt.Progress):
            return
        self._progress("第 %d/%d 步 · %d/%d · %s"
                       % (progress.step_index + 1, progress.step_count,
                          progress.done, progress.total,
                          Path(progress.result.source).name))
        self._bar.setValue(max(0, min(100, int(progress.fraction * 100))))

    def _on_done(self, run) -> None:
        if self._closed or not isinstance(run, cvt.RunResult):
            return
        self._last = run
        # 刚跑完，把这一条展开成详情；其它时候记录只是几行清单。
        self._open_run = run.run_id
        self._render_history()

    def _on_failed(self, message: str) -> None:
        if self._closed:
            return
        log.warning("文件处理失败：%s", message)
        # message 是「异常类名: 说明」，类名保持原样，说明翻一道
        head, sep, tail = message.partition(": ")
        _alert(self, "处理失败",
               head + sep + translate(tail) if sep else message, error=True)

    def _on_finished(self) -> None:
        worker = self._worker
        if worker is None:
            return
        self._worker = None
        if not self._closed:
            # 结果由「最近执行」里展开的那条详情说明，页头只负责进度。
            self._progress("")
            self._bar.setValue(100)
            QTimer.singleShot(2500, lambda pg=self: pg._reset_bar())
            if self._last is not None:
                self._history_toggle.setChecked(True)
                self._reset_inputs()
        self._refresh_header()
        worker.deleteLater()

    def _reset_inputs(self) -> None:
        """一轮跑完就回到初始状态：文件与步骤都不留，下一批从空白开始。"""
        self._files = []
        self._steps = []
        self._drafts = []
        self._render_files()
        self._render_steps()
        self._persist_rule()

    def _reset_bar(self) -> None:
        """满格停一会儿再归零：立刻消失会让人以为没跑完。"""
        if self._closed or self._worker is not None:
            return
        self._bar.setValue(0)

    def _on_stop(self) -> None:
        if self._worker is None:
            return
        self._cancel.set()
        self._progress("正在停下…")

    def _toggle_history(self, expanded: bool) -> None:
        # 就地翻：这里换文案之后不会再走一遍控件树翻译，写中文就等于把英文顶掉
        self._history_toggle.setText(
            translate("▾ 最近执行" if expanded else "▸ 最近执行"))
        self._history_body.setVisible(expanded)
        self._sync_history_head(self._history_box.count() > 0)
        if expanded:
            self._render_history()

    def _sync_history_head(self, has_runs: bool) -> None:
        """全选和批量按钮只在「展开了且有记录」时出现。"""
        expanded = has_runs and self._history_toggle.isChecked()
        for widget in (self._all_box, self._undo_many, self._forget_many):
            widget.setVisible(expanded)

    # ---------------------------------------------------------------- 结果
    def _open_path(self, folder: Path) -> None:
        if not folder or not Path(folder).is_dir():
            self._status_line("这个目录还不存在：还没有产出文件，或者它被移走了。",
                              warn=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _open_out(self) -> None:
        self._open_path(self._out_dir())

    def _export(self) -> None:
        run = self._last
        if run is None or not run.results:
            self._status_line("还没有可导出的结果。", warn=True)
            return
        default = str(self._out_dir() / translate("处理报告.csv"))
        path, _filter = QFileDialog.getSaveFileName(
            self, translate("导出报告"), default, "CSV (*.csv);;JSON (*.json)")
        if not path:
            return
        try:
            # 表头与逐行文字跟着界面语言走；JSON 的字段名固定，不随语言变
            cvt.export(run.results, path,
                       meta={"run": run.run_id, "root": str(run.root)},
                       translate=translate)
        except OSError as exc:
            _alert(self, "导出失败", str(exc), error=True)
            return
        self._status_line("报告已导出：%s" % Path(path).name)

    def _undo_run(self, run_id: str) -> None:
        if not run_id or self._worker is not None:
            return
        journal = cvt.load_journal(run_id)
        if journal is None:
            _alert(self, "记录不见了",
                   "这次执行的日志已经清理，没法再撤销。")
            return
        if not _ask(self, "撤销这次执行",
                    "会按相反顺序还原 %d 项改动：改名改回去、"
                    "移动的移回去、删除的从备份恢复。\n\n继续吗？"
                    % len(journal.entries), yes="撤销"):
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, fail, problems = cvt.undo(journal)
        finally:
            QApplication.restoreOverrideCursor()
        self._render_history()
        if fail:
            _alert(self, "没能全部还原",
                   "成功 %d 项，失败 %d 项。\n\n%s"
                   % (ok, fail, "\n".join(problems[:6])), error=True)
        else:
            self._status_line("已撤销这次执行（%d 项）" % ok)

    def _forget_run(self, run_id: str) -> None:
        """删掉一条执行记录：日志与备份一起清掉，已经处理好的文件不动。"""
        if not self._confirm_forget(1):
            return
        try:
            cvt.remove(run_id)
        except OSError as exc:
            _alert(self, "没能删除",
                   translate("记录文件正被占用或没有权限：\n%s") % exc, error=True)
            return
        self._open_run = None
        self._render_history()

    # ---------------------------------------------------------------- 插件
    def set_plugin(self, plugin_id: str, view_id: str = "") -> None:
        """切到某个插件的处理页：可选目标格式由插件声明，没声明就用内置的。"""
        self._plugin_id = plugin_id
        self._view_id = view_id or "convert"
        targets = [("PDF", "pdf")]
        if self.registry is not None:
            try:
                payload = self.registry.read_view(plugin_id, self._view_id)
            except Exception as exc:       # noqa: BLE001 - 插件坏了不能白屏
                log.warning("插件 %s 的处理视图读不出来，改用内置格式表：%s",
                            plugin_id, exc)
                payload = {}
            raw = payload.get("targets") if isinstance(payload, dict) else None
            if isinstance(raw, list) and raw:
                items = [(str(item.get("label") or item.get("id")).upper(),
                          str(item["id"]))
                         for item in raw
                         if isinstance(item, dict) and item.get("id")]
                if items:
                    targets = items
        self._targets = targets

    # ---------------------------------------------------------------- 收尾
    def shutdown(self) -> None:
        self._closed = True
        worker = self._worker
        if worker is None:
            return
        self._cancel.set()
        try:
            worker.tick.disconnect()
            worker.done.disconnect()
        except (RuntimeError, TypeError):
            pass
        if not worker.wait(8000):
            _ORPHANS.append(worker)
            log.warning("文件处理线程没能在 8 秒内结束，留给进程回收")
