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
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QMimeData,
                            QParallelAnimationGroup, QPoint, QPointF,
                            QPropertyAnimation, QRect, QRectF,
                            QSequentialAnimationGroup, QSize, Qt, QThread,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import (QColor, QDesktopServices, QDrag, QFont, QFontMetrics,
                           QImage, QKeySequence, QPainter, QPainterPath, QPen,
                           QShortcut)
from PySide6.QtWidgets import (QSizePolicy, QSpacerItem, 
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QMenu, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout,
    QWidget,
)

from ... import convert as cvt, i18n, paths
from ...convert import ops_audio, ops_doc, ops_image, ops_text
from ...convert.model import human_size
from ...settings import Settings
from .. import glyphs, theme
from ..kit import Card, Page, _drop_layout, _hline, _label, _muted
from ..localize import localize_widget, translate
from ..widgets import DropArea, ElidedLabel

log = logging.getLogger("wsdock.convert")

_ORPHANS: list = []          # 退出前没等到的线程，留给进程回收


def _danger_text() -> QColor:
    """红色小字用的红。系统红在浅色底上只有 3.5:1，浅色模式压暗一档补到 4.9:1。"""
    return theme.DANGER.darker(135) if theme.is_light() else theme.DANGER


def _ask(parent, title: str, text: str, yes: str = "确定",
         danger: bool = False) -> bool:
    """是/否确认框。

    自己造按钮而不是用 `StandardButton`：标准按钮的「是 / 否」由 Qt 按系统语言
    给，跟着英文层走不了；自己写再翻一道，中英文都对得上。弹窗是临时控件，
    每次都是新建的，所以在这里按当前语言定稿没有「切语言还原不回来」的问题。
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if danger
                else QMessageBox.Icon.Question)
    box.setWindowTitle(translate(title))
    box.setText(translate(text))
    yes_button = box.addButton(translate(yes), QMessageBox.ButtonRole.AcceptRole)
    if danger:
        # 破坏性确认用红色实底；浅色模式换成压暗的那支红，白字才够对比。
        yes_button.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 8px; padding: 4px 14px; }"
            % _danger_text().name())
    no = box.addButton(translate("取消"), QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.exec()
    return box.clickedButton() is yes_button


def _ask_name(parent, title: str, text: str, default: str = "") -> str:
    """要一个名字：一个输入框、两个按钮，和页面里其它弹窗同一套画法。"""
    box = QDialog(parent)
    box.setWindowTitle(translate(title))
    box.setModal(True)
    col = QVBoxLayout(box)
    col.setContentsMargins(24, 16, 24, 16)
    col.setSpacing(12)
    head = _label(text, 9, weight=QFont.Weight.DemiBold)
    head.setWordWrap(True)
    col.addWidget(head)
    edit = QLineEdit(default)
    edit.setFixedHeight(28)
    edit.setStyleSheet(_FIELD_QSS)
    edit.selectAll()
    col.addWidget(edit)
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addStretch(1)
    cancel = _ghost("取消", "什么都不做")
    cancel.clicked.connect(box.reject)
    row.addWidget(cancel)
    ok = QPushButton("保存")
    ok.setFont(theme.font(9, QFont.Weight.DemiBold))
    ok.setFixedHeight(28)
    ok.setMinimumWidth(88)
    ok.setCursor(Qt.CursorShape.PointingHandCursor)
    ok.setStyleSheet(
        "QPushButton { color: white; background: %s; border: none;"
        " border-radius: 12px; padding: 0 14px; }"
        "QPushButton:hover { background: %s; }"
        % (theme.ACCENT.name(), theme.accent_rgba(0.85)))
    ok.clicked.connect(box.accept)
    row.addWidget(ok)
    col.addLayout(row)
    edit.returnPressed.connect(box.accept)
    if box.exec() == QDialog.DialogCode.Accepted:
        return edit.text().strip()
    return ""


def _alert(parent, title: str, text: str, *, error: bool = False) -> None:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if error else QMessageBox.Icon.Information)
    box.setWindowTitle(translate(title))
    box.setText(translate(text))
    box.addButton(translate("确定"), QMessageBox.ButtonRole.AcceptRole)
    box.exec()


# 同一行里的按钮必须同高：28 是动作按钮，24 只给纯图标/行内小件。
_H_ACTION = 28
_H_INLINE = 24


def _ghost(text: str, tip: str = "") -> QPushButton:
    """行内文字按钮：默认灰，悬停变浅底。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(_H_ACTION)
    # 不设 setMinimumWidth：那会把「最小宽度」从「文字宽度」改成 24，
    # 布局于是有理由把按钮压到比字还窄（英文的长按钮就被切了）。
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


def _icon_btn(glyph: str, tip: str, size: int = 24,
              color=None) -> QPushButton:
    """纯图标按钮：问号、信息、关闭都走这一支，别再用文字符号顶替。"""
    button = QPushButton()
    button.setFixedSize(size, size)
    button.setIcon(glyphs.icon(glyph, int(round(size * 0.6)),
                               color or theme.TEXT_MUTED))
    button.setIconSize(QSize(size, size))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    button.setStyleSheet(
        "QPushButton { background: transparent; border: none; border-radius: 12px; }"
        "QPushButton:hover { background: __INK12__; }"
        "QPushButton:focus { border: 1px solid __ACCENT__; }")
    return button


def _tiny(text: str, tip: str = "") -> QPushButton:
    """比 `_ghost` 再小一号的纯文字按钮：只用在「更改」这类附带动作上。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(22)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __MUTED__; background: transparent; border: none;"
        " padding: 0 4px; }"
        "QPushButton:hover { color: __TEXT__; }"
        "QPushButton:focus { border: 1px solid __ACCENT__; border-radius: 4px; }"
        "QPushButton:disabled { color: __INK34__; }")
    return button


@dataclass(frozen=True)
class _Field:
    """一个参数字段的描述。界面按 kind 造控件，取值时按 kind 收回来。"""

    key: str
    label: str
    kind: str = "text"                 # text / int / float / check / choice / mb
    hint: str = ""                     # 输入框里的占位提示，一句话说完
    choices: tuple = ()                # ((值, 显示文字), ...)
    default: object = None
    tip: str = ""                      # 悬停才说的细节（占位符、口径），别占版面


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
        # 默认就一个问题：「叫什么」。前后缀那套是给批量流水线用的，收进高级。
        _Field("name", "新文件名",
               hint="留空就保持原名",
               tip="可写 {name}（原文件名）、{seq}（序号）、{date}（日期）"),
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
    "package": (
        _Field("format", "压缩格式", "choice",
               choices=(("zip", "zip"), ("tar", "tar.gz")), default="zip"),
        _Field("name", "压缩包名", default="bundle"),
    ),
    # 旧规则里可能还留着这两种类型：界面不再单独提供，但读得出来、改得了。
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
    "doc_text": (
        _Field("as", "输出格式", "choice",
               choices=(("txt", "纯文本 .txt"), ("md", "Markdown .md")),
               default="txt"),
    ),
    # 旧规则里还是这两种类型：读得出来、改得了，界面不再单列。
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

_FIELD_QSS = (
    "QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {"
    " background: __INK8__; border: 1px solid __INK18__; border-radius: 8px;"
    " padding: 0 8px; color: __TEXT__; }"
    "QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {"
    " border-color: __INK30__; }"
    "QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {"
    " border-color: __ACCENT__; }"
)


def _make_field(field: _Field, targets=()) -> QWidget:
    """按字段描述造控件。`targets` 只对「转为」生效（插件可以声明自己的格式表）。"""
    if field.kind == "check":
        return QCheckBox()
    if field.kind == "choice":
        box = QComboBox()
        box.setFont(theme.font(9))
        box.setFixedHeight(28)
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        pairs = list(targets) if field.key == "target" else list(field.choices)
        for value, label in pairs:
            box.addItem(translate(label), value)
        box.setStyleSheet(_FIELD_QSS)
        return box
    if field.kind == "int":
        spin = QSpinBox()
        spin.setRange(-100000, 100000)
        spin.setFont(theme.font(9))
        spin.setFixedHeight(28)
        spin.setStyleSheet(_FIELD_QSS)
        return spin
    if field.kind == "float":
        spin = QDoubleSpinBox()
        spin.setRange(-1000.0, 1000.0)
        spin.setDecimals(2)
        spin.setFont(theme.font(9))
        spin.setFixedHeight(28)
        spin.setStyleSheet(_FIELD_QSS)
        return spin
    if field.kind == "mb":
        return _mb_box()
    line = QLineEdit()
    line.setFont(theme.font(9))
    line.setFixedHeight(28)
    line.setPlaceholderText(translate(field.hint) if field.hint else "")
    line.setStyleSheet(_FIELD_QSS)
    return line


def _fill_field(field: _Field, widget: QWidget, value) -> None:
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
        widget.setValue(float(value or 0) / 1024 / 1024)
    else:
        widget.setText("" if value is None else str(value))


def _read_field(field: _Field, widget: QWidget):
    """读回一个字段；空值返回 None（不写进 params，让默认值继续生效）。"""
    if field.kind == "check":
        return True if widget.isChecked() else None
    if field.kind == "choice":
        value = widget.currentData()
        return str(value) if value not in (None, "") else None
    if field.kind == "int":
        return int(widget.value()) if widget.value() else None
    if field.kind == "float":
        return float(widget.value()) if abs(widget.value()) > 1e-9 else None
    if field.kind == "mb":
        return int(round(widget.value() * 1024 * 1024)) if widget.value() else None
    text = widget.text().strip()
    return text or None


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
        named = str(params.get("name") or "").strip()
        if named:
            bits.append('改成 "%s"' % named)
        else:
            # 填了新文件名就不走前后缀拼装了，这一行也别再说前缀后缀。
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
        return " · ".join(bits) or "还没填新名字"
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
    "package": "把这一步命中的文件打成一个压缩包，保留相对目录结构。",
    "extract": "只解压 zip / tar.gz；成员路径会校验，解不到目标目录以外。",
    "image": "先缩放，再加滤镜与水印，最后按目标体积二分质量。",
    "convert": "在本机完成，不需要装别的程序；转不了的格式会跳过并说明。",
    "doc_text": "取 Word / PPT / Excel 里的文字。.md 会保留标题层级、列表与表格。",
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
    "doc": ("convert", "doc_text"),
    "text": ("text_replace", "text_normalize", "text_encoding", "convert"),
    "audio": ("audio_convert", "audio_normalize"),
    "tex": ("tex",),
    "archive": ("extract",),
}

# 整理类：对任何文件都成立，永远排在菜单末尾。
# 移动 / 复制 / 删除 交给资源管理器：Windows 原生就能做，而且做得比一个
# 处理工具更稳妥（回收站、冲突对话框、权限提升都是系统在管）。这里不再提供。
GENERIC_STEPS = ("rename", "dedup", "zip", "tar")


# ---------------------------------------------------------------------------
# 操作目录：一个步骤 = 一张卡片
# ---------------------------------------------------------------------------
# 这里只写三件事：画什么图标、一行说明它带来什么变化、以及它属于哪一类。
# 「能用在哪些文件上」不在这里写第二遍——由 `KIND_STEPS` 反推，避免两处打架。
_OP_LOOK: dict[str, tuple[str, str]] = {
    "image": ("image", "压缩、缩放、水印"),
    "convert": ("convert", "转成 PDF 或图片"),
    "doc_text": ("doc_text", "转成 .txt 或 .md"),
    "text_replace": ("replace", "按原文或正则替换"),
    "text_normalize": ("normalize", "换行、空白、空行"),
    "text_encoding": ("encoding", "UTF-8 / GB18030"),
    "audio_convert": ("audio", "换容器与编码"),
    "audio_normalize": ("levels", "归一峰值或响度"),
    "tex": ("tex", "本机 xelatex 编译"),
    "extract": ("extract", "解压到输出目录"),
    "rename": ("rename", "改成想要的名字"),
    "dedup": ("dedup", "同内容只留一份"),
    "package": ("zip", "zip 或 tar.gz"),
}

# 分类的强调色：同一类永远是同一个颜色，卡片和步骤行都对得上。
GROUP_TINT = {
    "image": QColor(90, 200, 250),
    "doc": QColor(10, 132, 255),
    "text": QColor(191, 90, 242),
    "audio": QColor(255, 159, 10),
    "tex": QColor(100, 210, 255),
    "archive": QColor(255, 214, 10),
    "tidy": QColor(142, 142, 147),
}


def glyph_ink(tint: QColor) -> QColor:
    """图标的实色：浅色模式要往文字色压一点。

    13% 的分类色底在深色下够用，到了白底上只有约 1.6:1——图标会「化掉」。
    混 40% 的近黑之后约 4:1，过得了图标 3:1 这条线，色相还认得出。
    """
    if not theme.is_light():
        return tint
    base = theme.TEXT
    return QColor(int(tint.red() * 0.6 + base.red() * 0.4),
                  int(tint.green() * 0.6 + base.green() * 0.4),
                  int(tint.blue() * 0.6 + base.blue() * 0.4))


def _step_kinds(kind: str) -> tuple[str, ...]:
    return tuple(name for name in KIND_NAMES if kind in KIND_STEPS.get(name, ()))


def _step_exts(kind: str) -> tuple[str, ...]:
    """这一步天然只作用于哪些扩展名——混合类型时用它自动划定范围。"""
    out: list[str] = []
    for name, exts in _KIND_SETS:
        if kind not in KIND_STEPS.get(name, ()):
            continue
        for ext in sorted(exts):
            if ext not in out:
                out.append(ext)
    return tuple(out)


@dataclass(frozen=True)
class Op:
    """操作卡片的数据：名称仍从 `STEP_LABELS` 取，不另起一套叫法。"""

    kind: str
    glyph: str
    desc: str
    kinds: tuple[str, ...]
    exts: tuple[str, ...]

    @property
    def label(self) -> str:
        return cvt.model.STEP_LABELS.get(self.kind, self.kind)

    @property
    def tidy(self) -> bool:
        return not self.exts

    @property
    def tint(self) -> QColor:
        return GROUP_TINT.get(self.kinds[0] if self.kinds else "tidy",
                              GROUP_TINT["tidy"])


OPS: tuple[Op, ...] = tuple(
    Op(kind=kind, glyph=look[0], desc=look[1],
       kinds=_step_kinds(kind), exts=_step_exts(kind))
    for kind, look in _OP_LOOK.items())

OP_BY_KIND: dict[str, Op] = {op.kind: op for op in OPS}


# 「打包」在底层仍分成 zip / tar 两种步骤类型（旧规则、历史记录都靠它），
# 目录里只有一条；这两个别名把步骤类型映射回那一条。
_OP_ALIAS = {"zip": "package", "tar": "package",
             "doc_to_text": "doc_text", "doc_to_md": "doc_text"}


def op_kind_of(kind: str) -> str:
    return _OP_ALIAS.get(kind, kind)


def step_of(kind: str, params: dict) -> tuple[str, dict]:
    """把合并后的操作折成具体步骤：打包选格式、提取正文选输出类型。"""
    data = dict(params)
    if kind == "package":
        fmt = str(data.pop("format", "zip"))
        return ("tar" if fmt == "tar" else "zip"), data
    if kind == "doc_text":
        fmt = str(data.pop("as", "txt"))
        return ("doc_to_md" if fmt == "md" else "doc_to_text"), data
    return kind, data


def glyph_of(kind: str) -> str:
    op = OP_BY_KIND.get(op_kind_of(kind))
    return op.glyph if op else "grid"


def tint_of(kind: str) -> QColor:
    op = OP_BY_KIND.get(op_kind_of(kind))
    return op.tint if op else GROUP_TINT["tidy"]


def _kind_counts(kinds) -> dict[str, int]:
    """种类既可能带计数（界面用），也可能只是一组名字（规则层用）。"""
    if isinstance(kinds, dict):
        return {str(name): int(amount or 0) for name, amount in kinds.items()}
    return {str(name): 1 for name in (kinds or ())}


def ops_catalog(kinds, count: int = 1) -> list[Op]:
    """这批文件能用的操作，按「内容类在前、整理在后」排。

    这批文件里没有音频，就不出现音频那两张卡；只有一个文件时，打包与判重无意义。
    """
    present = {name for name, amount in _kind_counts(kinds).items() if amount}
    out: list[Op] = []
    for op in OPS:
        if op.exts:
            if not (set(op.kinds) & present):
                continue
        elif op.kind in _NEEDS_SEVERAL and 0 < count < 2:
            # 一个文件时打包/判重没有意义；但「还没加文件」时先摆出来，
            # 让人知道有这些通用操作，教程也有东西可指。
            continue
        out.append(op)
    return out


def op_coverage(op: Op, kinds, count: int) -> int:
    """这张卡会作用到几个文件。整理类对所有文件成立，内容类只数它认得的那几类。"""
    if op.exts:
        return sum(amount for name, amount in _kind_counts(kinds).items()
                   if name in op.kinds)
    return count


def tab_keys(kinds) -> list[tuple[str, str]]:
    """分类页签：这批文件里真有东西的类型 + 整理。没有的类型不摆空页签。"""
    counts = _kind_counts(kinds)
    keys: list[tuple[str, str]] = [("all", "全部")]
    for name in KIND_NAMES:
        if name == "other" or not counts.get(name):
            continue
        if KIND_STEPS.get(name):
            keys.append((name, KIND_NAMES[name]))
    keys.append(("tidy", "整理"))
    return keys


def ops_in_tab(ops: list[Op], key: str) -> list[Op]:
    if key == "all":
        return list(ops)
    if key == "tidy":
        return [op for op in ops if op.tidy]
    return [op for op in ops if not op.tidy and key in op.kinds]


# 每一步「摆在明面上」的参数——C 端日常只会动这几个。没列到的一律进
# 「高级选项」，默认值已经能用，不逼人先做功课。
# 空元组 = 不需要用户做任何决定：点了直接进队列（打包、判重、提取、解压）。
_BASIC: dict[str, tuple[str, ...]] = {
    "convert": ("target",),
    "image": ("target_format", "target_size"),
    "audio_convert": ("target_format",),
    "text_encoding": ("encoding",),
    "text_replace": ("find", "replace"),
    "rename": ("name",),
    "tex": ("target",),
    "doc_text": ("as",),
    "text_normalize": (),
    "audio_normalize": (),
    "package": ("format",),
    "dedup": (),
    "extract": (),
}


def basic_fields(kind: str) -> list[_Field]:
    keys = _BASIC.get(kind, ())
    return [field for field in _SPEC.get(kind, ()) if field.key in keys]


def advanced_fields(kind: str) -> list[_Field]:
    keys = _BASIC.get(kind, ())
    return [field for field in _SPEC.get(kind, ()) if field.key not in keys]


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
_NEEDS_SEVERAL = frozenset({"package", "zip", "tar", "dedup"})

# 每条预设自己的门槛：(最少文件数, 必须出现的文件种类)。
# 「照片归档」只对图片有意义；剩下的多是单步组合，门槛由 ops_catalog 决定。
_TEMPLATE_RULES: dict[str, tuple[int, frozenset[str]]] = {
    "image-1mb": (1, frozenset({"image"})),
    "watermark": (1, frozenset({"image"})),
    "archive-by-date": (1, frozenset({"image"})),
    "code-tidy": (1, frozenset({"text"})),
    "audio": (1, frozenset({"audio"})),
}


def _op_step_types(kind: str) -> tuple[str, ...]:
    """合并过的操作，在旧接口里仍按具体步骤类型展开。"""
    if kind == "package":
        return ("zip", "tar")
    if kind == "doc_text":
        return ("doc_to_text", "doc_to_md")
    return (kind,)


def available_steps(kinds, count: int = 1) -> list[tuple[str, list[str]]]:
    """按种类分组给出可用的步骤——`ops_catalog` 的旧写法，留给规则与测试用。

    界面已经换成左边常驻的操作目录，这个函数保留是因为规则文件、预设
    门槛和英文层都还在按「种类 → 步骤名」查表。
    """
    ops = ops_catalog(kinds, count)
    groups: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for name in KIND_NAMES:
        if name not in (kinds or {}):
            continue
        steps = [step for op in ops if not op.tidy and name in op.kinds
                 and op.kind not in seen for step in _op_step_types(op.kind)]
        if steps:
            seen.update(steps)
            groups.append((KIND_NAMES[name], steps))
    tidy = [step for op in ops if op.tidy and op.kind not in seen
            for step in _op_step_types(op.kind)]
    if tidy:
        groups.append(("整理", tidy))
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
    spin.setSpecialValueText("不限")
    spin.setFont(theme.font(9))
    spin.setFixedHeight(30)
    return spin


class _DetailPage(QWidget):
    """功能区里的设置页：点哪个操作就配哪个，所有操作都走同一条路。

    上面一行是「参数摘要」——说清这一步会对几个文件做什么；下面是基本参数，
    其余收进「更多选项」。点「完成」收工，返回操作列表接着挑下一个。
    """

    submitted = Signal(str, dict)          # (kind, params)
    cancelled = Signal()
    removed = Signal(int)                  # 只带队列下标

    def __init__(self, op: Op, step: cvt.Step | None = None, targets=(),
                 index: int | None = None, total: int = 0,
                 matched: int = -1, scope=()) -> None:
        super().__init__()
        self._op = op
        self._kind = op.kind
        self._step = step
        self._index = index
        self._inputs: dict[str, tuple[_Field, QWidget]] = {}
        self._advanced: dict[str, tuple[_Field, QWidget]] = {}
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 有「影响范围」时两栏并排；但只有一个输入项（比如重命名只问名字）时
        # 铺满 980 会剩一大片空地，收窄到 620 刚好。
        two_cols = total and len(basic_fields(op.kind)) > 1
        self.setMaximumWidth(980 if two_cols else 620)

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(12)
        mark = QLabel()
        mark.setFixedSize(44, 44)
        mark.setPixmap(glyphs.app_icon(op.glyph, 44, op.tint))
        head.addWidget(mark)

        titles = QVBoxLayout()
        titles.setSpacing(4)
        titles.setContentsMargins(0, 0, 0, 0)
        title_row = QHBoxLayout()
        title_row.setSpacing(4)
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(_label(translate(op.label), 12,
                                   weight=QFont.Weight.DemiBold))
        tip = _HINTS.get(self._kind, "")
        if tip:
            title_row.addWidget(_icon_btn("info", translate(tip), 22))
        title_row.addStretch(1)
        titles.addLayout(title_row)
        titles.addWidget(_muted(self._summary(total, matched), 9))
        head.addLayout(titles, 1)

        col.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(24)

        # 左栏：要改的东西。右栏：这一步会动到哪些文件——原来堆在下面的空白，
        # 现在变成并排的一块信息。
        left = QVBoxLayout()
        left.setSpacing(12)
        params = dict(step.params) if step is not None else {}
        if self._kind == "package" and step is not None:
            # 旧步骤只有 zip / tar 两种类型，格式从这个类型回填。
            params["format"] = step.type if step.type in ("zip", "tar") else "zip"
        if self._kind == "doc_text" and step is not None:
            params["as"] = "md" if step.type == "doc_to_md" else "txt"
        basic = basic_fields(self._kind)
        if basic:
            left.addWidget(self._grid(basic, params, self._inputs, targets))
        else:
            left.addWidget(_muted("这一步不需要设置——按默认值直接执行。", 9))

        extra = advanced_fields(self._kind)
        if extra:
            self._toggle = QPushButton("▸ 更多选项")
            self._toggle.setCheckable(True)
            self._toggle.setFont(theme.font(9, QFont.Weight.DemiBold))
            self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
            self._toggle.setStyleSheet(
                "QPushButton { color: __MUTED__; background: transparent;"
                " border: none; text-align: left; padding: 4px 0; }"
                "QPushButton:hover { color: __TEXT__; }"
                "QPushButton:checked { color: __TEXT__; }")
            self._toggle.toggled.connect(self._show_advanced)
            left.addWidget(self._toggle)

            self._adv_box = self._grid(extra, params, self._advanced, targets)
            self._adv_box.setVisible(False)
            left.addWidget(self._adv_box)
        left.addStretch(1)
        body.addLayout(left, 1)

        if total:
            pane = QFrame()
            pane.setObjectName("scopePane")
            pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            pane.setStyleSheet(
                "QFrame#scopePane { background: __INK4__; border: 1px solid __INK8__;"
                " border-radius: 12px; }")
            inside = QVBoxLayout(pane)
            inside.setContentsMargins(12, 12, 12, 12)
            inside.setSpacing(8)
            head_row = QHBoxLayout()
            head_row.setSpacing(8)
            head_row.addWidget(_label("影响范围", 9, weight=QFont.Weight.DemiBold))
            head_row.addWidget(_muted("%d/%d" % (max(matched, 0), total), 9))
            head_row.addStretch(1)
            inside.addLayout(head_row)
            if scope:
                for name in scope[:8]:
                    label = ElidedLabel(name, theme.font(9), theme.TEXT_MUTED)
                    label.setToolTip(name)
                    inside.addWidget(label)
                if len(scope) > 8:
                    inside.addWidget(_muted("另有 %d 个" % (len(scope) - 8), 9))
            else:
                note = _muted("这一步用不上这批文件。", 9)
                note.setWordWrap(True)
                inside.addWidget(note)
            inside.addStretch(1)
            body.addWidget(pane, 1)

        col.addLayout(body)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        if step is not None:
            drop = _danger("删除步骤", "从队列里拿掉这一步（磁盘上的文件不动）")
            drop.clicked.connect(self._drop)
            foot.addWidget(drop)
        confirm = QPushButton("完成")
        confirm.setFont(theme.font(9, QFont.Weight.DemiBold))
        confirm.setFixedHeight(_H_ACTION)
        confirm.setMinimumWidth(88)
        confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        confirm.setToolTip("保存这一步的设置，回到操作列表")
        confirm.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 12px; padding: 0 16px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.lighter(112).name()))
        confirm.clicked.connect(lambda: self.submitted.emit(self._kind,
                                                            self._collect()))
        foot.addWidget(confirm)
        col.addLayout(foot)
        col.addStretch(1)
        # 设置页是后生的，页面级 _relocalize 扫不到，这里自己翻一次。
        localize_widget(self)

    # ------------------------------------------------------------------
    def _summary(self, total: int, matched: int) -> str:
        parts = ["第 %d 步" % (self._index + 1) if self._index is not None
                 else "新步骤"]
        if total and 0 <= matched < total:
            parts.append("作用于 %d/%d 个文件" % (matched, total))
        elif total:
            parts.append("%d 个文件" % total)
        if self._step is not None:
            note = change_note(self._step, None, total, "")
            if note and note != self._step.label:
                parts.append(note)
        return translate(" · ").join(translate(part) for part in parts)

    def _grid(self, fields, params, store, targets) -> QWidget:
        """两列排布：宽的地方放得下，就不必一条条往下拉。

        只有一项时就别占两列——空着的那半会白白把输入框挤窄。
        """
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        cols = 2 if len(fields) > 1 else 1
        for index, field in enumerate(fields):
            cell = QWidget()
            box = QVBoxLayout(cell)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(4)
            box.addWidget(_muted(field.label, 9))
            widget = _make_field(field, targets)
            # 只有一项时放宽：长文件名要看全。两项以上统一 220，才对得齐。
            alone = len(fields) == 1 and field.kind == "text"
            widget.setMaximumWidth(360 if alone else 220)
            # 占位符只放一句话；模板语法这种「要做功课」的说明挂在悬停上。
            if field.tip:
                widget.setToolTip(translate(field.tip))
            _fill_field(field, widget, params.get(field.key, field.default))
            box.addWidget(widget)
            store[field.key] = (field, widget)
            grid.addWidget(cell, index // cols, index % cols)
        for col_index in range(cols):
            grid.setColumnStretch(col_index, 1)
        return host

    def _show_advanced(self, on: bool) -> None:
        self._toggle.setText(translate("▾ 更多选项" if on else "▸ 更多选项"))
        self._adv_box.setVisible(on)

    def _drop(self) -> None:
        if self._index is not None:
            self.removed.emit(self._index)

    def _collect(self) -> dict:
        out = dict(self._step.params) if self._step is not None else {}
        for key, (field, widget) in {**self._inputs, **self._advanced}.items():
            value = _read_field(field, widget)
            if value is None:
                out.pop(key, None)
            else:
                out[key] = value
        return out

    def keyPressEvent(self, event) -> None:        # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def _pill(text: str, tip: str = "") -> QPushButton:
    """次级动作：灰底胶囊。和虚线的「添加」形成主次，别抢主按钮的注意力。"""
    button = QPushButton(text)
    button.setFont(theme.font(9))
    button.setFixedHeight(_H_ACTION)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    button.setStyleSheet(
        "QPushButton { color: __TEXT__; background: __INK10__;"
        " border: 1px solid __INK18__; border-radius: 12px; padding: 0 12px; }"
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
    button.setFont(theme.font(9))
    button.setFixedHeight(_H_ACTION)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    if accent:
        style = ("QPushButton { color: __ACCENT__; background: transparent;"
                 " border: 1px dashed __INK30__; border-radius: 12px; padding: 0 12px; }"
                 "QPushButton:hover { background: %s; border-color: %s; }"
                 % (theme.accent_rgba(24 / 255), theme.accent_rgba(120 / 255)))
    else:
        style = ("QPushButton { color: __TEXT__; background: transparent;"
                 " border: 1px dashed __INK18__; border-radius: 12px; padding: 0 12px; }"
                 "QPushButton:hover { background: __INK8__; border-color: __INK30__; }")
    button.setStyleSheet(
        style + "QPushButton:focus { border: 1px solid __ACCENT__; }"
        "QPushButton:disabled { color: __MUTED__;"
        " background: transparent; border-color: __INK12__; }")
    return button


def _rail_empty_state() -> QWidget:
    """队列栏的空位：一个虚线的 64 方块，中间一个「＋」。

    和步骤方块同尺寸——空位是「第一个步骤将来站的地方」，不是一块说明牌。
    教程里讲的就是这个形状，常驻之后没道理换一套。
    """
    box = QWidget()
    tile = QLabel("＋")
    tile.setFixedSize(64, 64)       # 与操作位的虚线格同高，两处空位一个尺寸
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setFont(theme.font(12))
    tile.setStyleSheet(
        "QLabel { color: __MUTED__; border: 1px dashed __INK48__;"
        " border-radius: 12px; }")
    tile.setToolTip(translate("队列是空的"))
    col = QVBoxLayout(box)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(0)
    col.addWidget(tile, 0, Qt.AlignmentFlag.AlignHCenter)
    return box


def _danger(text: str, tip: str = "") -> QPushButton:
    """破坏性动作：系统红，和主按钮同高同形，但绝不与主按钮同色。"""
    button = QPushButton(text)
    button.setFont(theme.font(9, QFont.Weight.DemiBold))
    button.setFixedHeight(_H_ACTION)
    button.setMinimumWidth(88)          # 和「完成」同宽，一对按钮才站得齐
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        button.setToolTip(tip)
    red = _danger_text().name()
    button.setStyleSheet(
        "QPushButton { color: %s; background: rgba(255,69,58,0.10);"
        " border: 1px solid rgba(255,69,58,0.36); border-radius: 12px;"
        " padding: 0 14px; }"
        "QPushButton:hover { background: rgba(255,69,58,0.18);"
        " border-color: rgba(255,69,58,0.60); }"
        "QPushButton:focus { border-color: %s; }" % (red, red))
    return button


def _primary(text: str, tip: str = "") -> QPushButton:
    """本页唯一的主按钮。其余动作都是描边、虚线或纯文字，只有它上实色。"""
    button = QPushButton(text)
    button.setFont(theme.font(9, QFont.Weight.DemiBold))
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
            " border: 1px solid rgba(255,69,58,0.45); border-radius: 12px;"
            " padding: 0 16px; }"
            "QPushButton:hover { background: rgba(255,69,58,0.14); }"
            "QPushButton:focus { border-color: __ACCENT__; }"
            % _danger_text().name())
    else:
        button.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 12px; padding: 0 16px; }"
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
    chip.setFont(theme.font(8, QFont.Weight.DemiBold))
    chip.setStyleSheet(
        "QLabel { color: __TEXT__; background: %s; border-radius: 4px; }"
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
        row.setContentsMargins(12, 0, 4, 0)
        row.setSpacing(8)
        name = ElidedLabel(self.path.name, theme.font(9), theme.TEXT)
        name.setToolTip(str(self.path))
        row.addWidget(name, 1)
        row.addWidget(_muted(meta, 9))
        if note:
            row.addWidget(_label(note, 8.5, note_color or theme.TEXT_MUTED))
        remove = _icon_btn("close", "从列表移除（不会删除原文件）", 26)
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
        self.box.setSpacing(4)
        self.box.setAlignment(Qt.AlignmentFlag.AlignHCenter)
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
            if isinstance(widget, _StepRow) and widget.isVisible():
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


class _CloseChip(QWidget):
    """方块右上角那个删除叉：两笔自己画，居中是算出来的，不是碰运气。

    QPushButton 的图标位置受样式内边距影响，20px 的小按钮里会右偏好几个像素，
    文字「×」更糟——字形自带基线和侧边距，怎么调都差一点。
    """

    clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hot = False

    def enterEvent(self, event) -> None:            # noqa: N802
        self._hot = True
        self.update()

    def leaveEvent(self, event) -> None:            # noqa: N802
        self._hot = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:     # noqa: N802
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()

    def paintEvent(self, event) -> None:            # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.DANGER if self._hot else QColor(0, 0, 0, 158))
        painter.drawRoundedRect(self.rect(), 8, 8)
        pen = QPen(QColor(255, 255, 255))
        pen.setWidthF(1.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        # 20 的方框，内切 6.4 见方：两笔的端点关于 (10,10) 对称。
        painter.drawLine(QPointF(6.8, 6.8), QPointF(13.2, 13.2))
        painter.drawLine(QPointF(13.2, 6.8), QPointF(6.8, 13.2))


class _StepRow(QFrame):
    """队列里的一个方块：序号 + 图标。文字一律搬到左边的设置区。

    图标已经能认出是哪一步，再挂一行小字只会在 96 px 里变成省略号。悬停看
    完整说明，点一下在设置区打开它，按住拖动调整先后。
    """

    edited = Signal(int)
    removed = Signal(int)
    moved = Signal(int, int)               # (队列位置, -1 上移 / +1 下移)

    def __init__(self, pos: int, index: int, step: cvt.Step,
                 out_dir: Path | None = None, total: int = 0,
                 name: str = "", matched: int = -1,
                 selected: bool = False) -> None:
        super().__init__()
        self.pos = pos
        self.index = index
        self.step = step
        self._selected = selected
        self._press = QPoint()
        self._dragged = False
        self.setObjectName("stepChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(64, 64)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(
            "QFrame#stepChip { background: __INK6__; border: 1px solid __INK10__;"
            " border-radius: 12px; }"
            "QFrame#stepChip:hover { background: __INK14__; border-color: __INK26__; }")
        # 图标在上、序号在下：两样都压在图标角上会互相打架。
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        lay.setSpacing(4)
        mark = QLabel()
        mark.setFixedSize(40, 40)
        mark.setPixmap(glyphs.app_icon(glyph_of(step.type), 40,
                                       tint_of(step.type)))
        mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)

        badge = QLabel(str(pos + 1))
        badge.setFixedHeight(12)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFont(theme.font(8, QFont.Weight.DemiBold))
        badge.setStyleSheet("QLabel { color: __MUTED__; background: transparent; }")
        badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(badge)

        self._remove = _CloseChip(self)
        self._remove.move(42, 2)
        self._remove.setToolTip("删除这一步（磁盘上的文件不动）")
        self._remove.clicked.connect(lambda: self.removed.emit(index))
        self._remove.setVisible(selected)

        extra = change_note(step, out_dir, total, name)
        tip = "%d · %s" % (pos + 1, translate(step.label))
        if extra and extra != step.label:
            tip += "\n" + translate(extra)
        self.setToolTip(tip + "\n\n" + translate("点一下改设置；按住拖动调整顺序"))
        self.setAccessibleName(tip)

    # ---------------------------------------------------------------- 状态
    def is_selected(self) -> bool:
        return self._selected

    def enterEvent(self, event) -> None:           # noqa: N802
        self._remove.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:           # noqa: N802
        self._remove.setVisible(self._selected)
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:         # noqa: N802
        # 只用键盘的人拿不到 hover：焦点一到就把「删除」露出来。
        self._remove.setVisible(True)
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:        # noqa: N802
        self._remove.setVisible(self._selected)
        super().focusOutEvent(event)

    # ---------------------------------------------------------------- 键盘
    def keyPressEvent(self, event) -> None:        # noqa: N802
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)):
            self.moved.emit(self.pos, -1 if event.key() == Qt.Key.Key_Up else 1)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.edited.emit(self.index)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:           # noqa: N802
        super().paintEvent(event)
        if not (self._selected or self.hasFocus()):
            return
        # 选中和焦点用同一圈强调色：告诉人「设置区里现在改的是这一步」。
        painter = QPainter(self)
        pen = QPen(theme.ACCENT)
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 12, 12)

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
        self._dragged = True
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_StepList.MIME, str(self.pos).encode("ascii"))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(self._press)
        drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, event) -> None:    # noqa: N802
        # 拖动之后松手不算「点击」；只有真的没拖过才打开设置。
        if event.button() == Qt.MouseButton.LeftButton and not self._dragged:
            self.edited.emit(self.index)
        self._dragged = False
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# 首次进入的四步说明（蒙版聚光，叠在页面之上）
# ---------------------------------------------------------------------------
_TOUR = (
    ("先把文件加进来",
     ("拖进来，或点「＋ 文件」「＋ 文件夹」。"
      "也能按 Ctrl+O 选文件、Ctrl+V 粘文件或截图。",),
     "_add_btn"),
    ("能用什么，这里都列着",
     ("这批文件跑得动的操作都列在这里。"
      "点一下就进队列，左边随即打开它的设置。",),
     "_stack"),
    ("右边是执行顺序",
     ("左边点一个操作，它就排到这里。点方块改设置，按住拖动调先后。"
      "哪一类文件撤掉了，只对它生效的步骤会自动移出队列。",),
     "_rail"),
    ("队列可以存成预设",
     ("点「存为预设」记下这条队列。存过之后，这栏顶上会出现 ‹ 1/2 ›，"
      "一翻就换一条；和这批文件对不上的会先提醒，不会硬装进来。",),
     "_preset_action"),
    ("最后按「执行」",
     ("按队列从上到下跑。会改动原文件的步骤，动手前还会再确认一次。",
      "在本机完成：不上传、不联网；改动原文件前会自动备份"),
     "_start_btn"),
)


class _Coach(QWidget):
    """蒙版教学：压暗整页，只在要讲的那一块留个洞，卡片贴着它说话。

    比在页面顶部插一张卡更清楚——人不用在「说的」和「指的」之间来回找。
    """

    closed = Signal()

    def __init__(self, page, steps) -> None:
        super().__init__(page)
        self._page = page
        self._steps = list(steps)
        self._index = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self._card = QFrame(self)
        self._card.setObjectName("coachCard")
        self._card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._card.setStyleSheet(
            # 卡片必须不透明：半透明的话，底下的文件名会从字缝里透出来。
            "QFrame#coachCard { background: __CARD__;"
            " border: 1px solid __INK26__; border-radius: 12px; }")
        col = QVBoxLayout(self._card)
        col.setContentsMargins(16, 12, 16, 12)
        col.setSpacing(8)
        self._title = _label("", 10, weight=QFont.Weight.DemiBold)
        self._body = _muted("", 9)
        self._body.setWordWrap(True)
        for widget in (self._title, self._body):
            col.addWidget(widget)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._foot = foot
        self._count = _muted("", 9)
        foot.addWidget(self._count)
        foot.addStretch(1)
        self._prev = _ghost("上一步", "回到上一条")
        self._prev.clicked.connect(lambda: self._go(-1))
        foot.addWidget(self._prev)
        self._skip = _ghost("不再显示", "以后不再自动出现")
        self._skip.clicked.connect(self._finish)
        foot.addWidget(self._skip)
        self._next = QPushButton("下一步")
        self._next.setFont(theme.font(9, QFont.Weight.DemiBold))
        self._next.setFixedHeight(_H_ACTION)
        self._next.setMinimumWidth(80)
        self._next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._next.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 12px; padding: 0 12px; }"
            "QPushButton:hover { background: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.lighter(112).name()))
        self._next.clicked.connect(lambda: self._go(1))
        foot.addWidget(self._next)
        col.addLayout(foot)

        # 卡片宽度按内容来：中文三颗按钮 360 刚好，英文的 “Don't show again”
        # 一颗就要两百多像素，写死 360 会把底排挤到互相压住。只增不减，
        # 免得翻到最后一步（按钮换成更短的 “Got it”）时卡片忽地缩一下。
        self._card_width = 360
        self._card.setFixedWidth(self._card_width)
        # 教程是运行中才建出来的：页面早被翻译过一轮，这一棵树还没有。
        # 不补这一下，英文界面里会蹦出「上一步 / 不再显示」两颗中文按钮。
        localize_widget(self)
        self._render()

    # ------------------------------------------------------------------
    def _target(self):
        """这一条要指的控件；没显示出来就当没有，换成整页居中。"""
        name = self._steps[self._index][2]
        widget = getattr(self._page, name, None)
        if widget is None or not widget.isVisible():
            return None
        return widget

    def _target_rect(self):
        widget = self._target()
        if widget is None:
            return None
        # 目标可能在滚动区里、和蒙版不是父子关系；统一绕一圈全局坐标。
        rect = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        rect.moveTopLeft(self.mapFromGlobal(rect.topLeft()))
        if rect.width() < 24 or rect.height() < 24:
            return None          # 还没铺开或者没显示，别画一个退化的洞
        return rect.adjusted(-6, -6, 6, 6)

    def paintEvent(self, event) -> None:           # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        veil = QColor(0, 0, 0, 132) if theme.is_light() else QColor(0, 0, 0, 168)
        whole = QPainterPath()
        whole.addRect(QRectF(self.rect()))
        hole = self._target_rect()
        if hole is not None:
            cut = QPainterPath()
            cut.addRoundedRect(QRectF(hole), 12, 12)
            whole = whole.subtracted(cut)
        painter.fillPath(whole, veil)
        if hole is not None:
            pen = QPen(theme.ACCENT, 2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(hole).adjusted(1, 1, -1, -1), 12, 12)
        painter.end()

    def resizeEvent(self, event) -> None:          # noqa: N802
        super().resizeEvent(event)
        self._place()

    # ------------------------------------------------------------------
    def _place(self) -> None:
        self._card.adjustSize()
        width, height = self.width(), self.height()
        card = self._card
        hole = self._target_rect()
        if hole is None:
            card.move(max(0, (width - card.width()) // 2),
                      max(0, (height - card.height()) // 2))
            return
        x = hole.center().x() - card.width() // 2
        x = max(16, min(x, width - card.width() - 16))
        below = hole.bottom() + 12
        above = hole.top() - card.height() - 12
        if below + card.height() <= height - 16:
            y = below
        elif above >= 16:
            y = above
        else:
            y = max(16, height - card.height() - 16)
        card.move(int(x), int(y))

    def _render(self) -> None:
        title, parts, _target = self._steps[self._index]
        self._title.setText(translate(title))
        self._body.setText("\n\n".join(translate(part) for part in parts))
        self._count.setText(translate("第 %d / %d 步")
                            % (self._index + 1, len(self._steps)))
        last = self._index == len(self._steps) - 1
        self._next.setText(translate("知道了" if last else "下一步"))
        self._prev.setEnabled(self._index > 0)
        self._skip.setVisible(not last)
        self._fit_width()
        self._card.adjustSize()
        self._place()
        self.update()

    def _fit_width(self) -> None:
        """按底排（计数 + 三颗按钮）的最小宽度定卡片宽度。

        布局在空间不够时不会报错，只会把按钮压到比文字还窄——看着就是
        「按钮叠在一起」。宁可让卡片宽一点，也不让字被切。
        """
        self._foot.invalidate()
        # 用 sizeHint 而不是 minimumSize：`_ghost` 们可能被显式设成很窄的
        # 最小宽，minimumSize 会报一个「压扁也合规」的数，算不出真实需要。
        # 32 是左右内边距，2 是卡片描边，4 留给布局取整——差这两像素
        # 就会把最长的按钮切掉半个字母。
        need = self._foot.sizeHint().width() + 38
        cap = max(320, self._page.width() - 32)
        self._card_width = max(self._card_width, min(need, cap))
        width = min(self._card_width, cap)
        if width != self._card.width():
            self._card.setFixedWidth(width)
        self._body.setFixedWidth(width - 32)

    def _go(self, delta: int) -> None:
        if delta > 0 and self._index >= len(self._steps) - 1:
            self._finish()
            return
        self._index = max(0, min(self._index + delta, len(self._steps) - 1))
        self._render()

    def _finish(self) -> None:
        self.closed.emit()

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:      # noqa: N802
        event.accept()          # 蒙版吞掉点击，别让下面的控件被误触

    def mouseReleaseEvent(self, event) -> None:    # noqa: N802
        event.accept()

    def keyPressEvent(self, event) -> None:        # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._finish()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                           Qt.Key.Key_Right):
            self._go(1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Left:
            self._go(-1)
            event.accept()
            return
        super().keyPressEvent(event)


class _DropHint(QFrame):
    """没文件时的空状态：拖什么、点哪儿、能收哪些格式，外加最近改过的文件。"""

    picked = Signal(object)

    def __init__(self, recent=()) -> None:
        super().__init__()
        self.setObjectName("dropHint")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#dropHint { background: __INK4__; border: 1px dashed __INK22__;"
            " border-radius: 12px; }")
        col = QVBoxLayout(self)
        col.setContentsMargins(16, 16, 16, 16)
        col.setSpacing(8)
        self.setMinimumHeight(96)       # 下面是操作占位，它不必再撑场面
        col.addStretch(1)

        top = QHBoxLayout()
        top.setSpacing(12)
        mark = QLabel()
        mark.setFixedSize(36, 36)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setPixmap(glyphs.pixmap("drop", 24, theme.TEXT_MUTED))
        mark.setStyleSheet(
            "QLabel { background: __INK6__; border-radius: 8px; }")
        top.addWidget(mark)

        text = QVBoxLayout()
        text.setSpacing(4)
        text.setContentsMargins(0, 0, 0, 0)
        text.addWidget(_label("把文件或文件夹拖到这里", 10,
                              weight=QFont.Weight.DemiBold))
        text.addWidget(_muted("图片 · 文档 · 文本 · 音频 · 压缩包 · 其他", 9))
        top.addLayout(text, 1)
        col.addLayout(top)

        if recent:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(_muted("最近处理", 9))
            for path in recent:
                chip = QPushButton(Path(path).name)
                chip.setFont(theme.font(9))
                chip.setFixedHeight(24)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setToolTip(str(path))
                chip.setStyleSheet(
                    "QPushButton { color: __TEXT__; background: __INK8__;"
                    " border: 1px solid __INK16__; border-radius: 12px;"
                    " padding: 0 8px; }"
                    "QPushButton:hover { background: __INK16__; }")
                chip.clicked.connect(
                    lambda _c=False, p=path: self.picked.emit(p))
                row.addWidget(chip)
            row.addStretch(1)
            col.addLayout(row)
        col.addStretch(1)


class _ArrowChip(QWidget):
    """边栏翻页用的箭头：人字形自己画，20px 的框里才真正居中。

    原先只有一个孤零零的三角形，看着像装饰；补上悬停圆底、加粗笔画、
    提亮颜色之后，它才像「按得动」的东西。
    """

    clicked = Signal()

    def __init__(self, direction: int, parent=None) -> None:
        super().__init__(parent)
        self._dir = -1 if direction < 0 else 1
        self._hot = False
        self._down = False
        self.setFixedSize(20, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 只有一个箭头图形，读屏和悬停都得有话说（HIG：控件要有名字）。
        name = "上一条预设" if self._dir < 0 else "下一条预设"
        self.setAccessibleName(translate(name))
        self.setToolTip(translate(name))

    def enterEvent(self, event) -> None:            # noqa: N802
        self._hot = True
        self.update()

    def leaveEvent(self, event) -> None:            # noqa: N802
        self._hot = False
        self.update()

    def mousePressEvent(self, event) -> None:       # noqa: N802
        if self.isEnabled() and event.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self.update()

    def mouseReleaseEvent(self, event) -> None:     # noqa: N802
        was_down = self._down
        self._down = False
        self.update()
        if (was_down and self.isEnabled()
                and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()

    def paintEvent(self, event) -> None:            # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self.isEnabled():
            self._hot = False
        elif self._hot or self._down:
            # 按下去比悬停更实：自定义按钮没有系统的按压反馈，得自己给。
            level = 46 if self._down else 30
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, level) if not theme.is_light()
                             else QColor(0, 0, 0, level - 8))
            painter.drawRoundedRect(QRectF(1, 1, 18, 18), 6, 6)
        colour = QColor(theme.TEXT)
        if not self.isEnabled():
            colour.setAlpha(70)              # 还不能翻：淡到看得出「等一下」
        elif not self._hot:
            colour.setAlpha(200)
        pen = QPen(colour)
        pen.setWidthF(1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # 两笔关于 x=10 对称；圆头各多出 0.85px，正好占满 5..15 这十格。
        path = QPainterPath()
        if self._dir < 0:
            path.moveTo(12.0, 6.0)
            path.lineTo(7.5, 10.0)
            path.lineTo(12.0, 14.0)
        else:
            path.moveTo(8.0, 6.0)
            path.lineTo(12.5, 10.0)
            path.lineTo(8.0, 14.0)
        painter.drawPath(path)


class _PresetBar(QFrame):
    """边栏顶部的预设切换条：‹ 1/2 ›，三个部件共用一个圆角槽。

    只摆三个淡色符号时，它读起来像状态而不是控件；套一层底、页码加粗、
    箭头带悬停底，才看得出「能按」。
    """

    prev_pressed = Signal()
    next_pressed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("presetBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(28)
        self.setStyleSheet(
            "QFrame#presetBar { background: __INK12__; border: none;"
            " border-radius: 8px; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(0)
        self._left = _ArrowChip(-1)
        self._left.clicked.connect(lambda: self.prev_pressed.emit())
        row.addWidget(self._left)
        self._label = _label("", 9, weight=QFont.Weight.DemiBold)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self._label, 1)
        self._right = _ArrowChip(1)
        self._right.clicked.connect(lambda: self.next_pressed.emit())
        row.addWidget(self._right)

    def show_page(self, index: int, total: int) -> None:
        # 只写「第几条 / 共几条」：这里只有 30px 宽，中文两字刚好、英文的
        # “Presets” 会被切掉，纯数字两边都放得下，也不用来回翻译。
        self._label.setText("%d/%d" % (index + 1 if index >= 0 else 0, total))


class _OpsPlaceholder(QWidget):
    """没文件时的操作位：一排和操作卡同宽、略矮一点的虚线格子。

    列宽、间距、列位都照着有文件时的目录来，加进文件后真卡会原位换上去；
    高度比真卡少 8px——空位不该长得跟可用操作一模一样。
    """

    def __init__(self) -> None:
        super().__init__()
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)   # 12：两个圆角之间留足空气，缝不打架
        grid.setVerticalSpacing(8)
        for column in range(3):
            slot = QFrame()
            slot.setObjectName("opSlot")
            slot.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            slot.setFixedHeight(64)      # 与操作卡同高，换上去不跳
            slot.setStyleSheet(
                "QFrame#opSlot { background: transparent;"
                " border: 1px dashed __INK48__; border-radius: 12px; }")
            cell = QVBoxLayout(slot)
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(0)
            plus = QLabel("＋")          # 和队列栏那个空位同一个记号
            plus.setAlignment(Qt.AlignmentFlag.AlignCenter)
            plus.setFont(theme.font(12))
            plus.setStyleSheet(
                "QLabel { color: __MUTED__; background: transparent;"
                " border: none; }")
            cell.addWidget(plus)
            grid.addWidget(slot, 0, column)
            grid.setColumnStretch(column, 1)     # 与磁贴三列同宽，换上去不跳
        # 8px 顶距 + 末尾 stretch：和队列栏那个空位同一水平线，不是居中飘着。
        col.addSpacing(8)
        col.addLayout(grid)
        col.addStretch(1)


class _OpCatalog(QFrame):
    """常驻的操作目录：只列这批文件真能跑的；多类型时分两栏，单类型一栏到底。"""

    picked = Signal(str)

    def __init__(self, ops, kinds, count: int) -> None:
        super().__init__()
        self.setObjectName("opCatalog")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        inner = QWidget()
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)

        present = [name for name in KIND_NAMES
                   if (kinds or {}).get(name) and KIND_STEPS.get(name)]
        # 分组只决定先后顺序，不再各占一行标题：按节排版时，只有一条操作的节
        # 会空掉两格，「图片」「文档」这种单卡片节把版面拉得又长又稀。
        shared = [op for op in ops if not op.tidy and len(op.kinds) > 1]
        flat: list[Op] = shared + [op for op in ops if op.tidy]
        seen = {op.kind for op in shared}
        for name in present:
            items = [op for op in ops if not op.tidy and name in op.kinds
                     and op.kind not in seen]
            seen.update(op.kind for op in items)
            flat.extend(items)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for column in range(3):
            grid.setColumnStretch(column, 1)
        for index, op in enumerate(flat):
            tile = _OpTile(op, op_coverage(op, kinds, count), count)
            tile.picked.connect(self.picked.emit)
            grid.addWidget(tile, index // 3, index % 3)
        if not flat:
            col.addStretch(1)
        # 8px 顶距：和右侧队列栏的内边距、以及空态那排虚线格站同一条线。
        col.addSpacing(8)
        col.addLayout(grid)
        col.addStretch(1)

        outer.addWidget(inner)


class _RunPanel(QFrame):
    """跑的时候逐条列出文件状态：等待 / 完成 / 跳过 / 失败。

    只有一个总进度条时，人不知道「现在卡的是哪个文件」；单条失败也没法只重跑
    那一条。这个面板把两件事一起解决，跑完保留，直到下一批文件进来。
    """

    retry = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("runPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#runPanel { background: __INK4__; border: 1px solid __INK10__;"
            " border-radius: 12px; }")
        self._rows: dict[str, tuple[QLabel, QLabel]] = {}
        self._failed: list[Path] = []

        col = QVBoxLayout(self)
        col.setContentsMargins(12, 8, 12, 8)
        col.setSpacing(4)
        self._head = _muted("处理进度", 9)
        col.addWidget(self._head)
        self._body = QVBoxLayout()
        self._body.setSpacing(4)
        col.addLayout(self._body)
        self._more = _muted("", 9)
        self._more.setVisible(False)
        col.addWidget(self._more)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        self._retry_btn = _pill("重试失败项")
        self._retry_btn.setVisible(False)
        self._retry_btn.clicked.connect(
            lambda: self.retry.emit(list(self._failed)))
        foot.addWidget(self._retry_btn)
        col.addLayout(foot)
        self.setVisible(False)

    # ------------------------------------------------------------------
    def start(self, files) -> None:
        _drop_layout(self._body)
        self._rows = {}
        self._failed = []
        self._retry_btn.setVisible(False)
        items = list(files)
        for path in items[:10]:
            row = QHBoxLayout()
            row.setSpacing(8)
            name = ElidedLabel(Path(path).name, theme.font(9), theme.TEXT_SOFT)
            name.setToolTip(str(path))
            row.addWidget(name, 1)
            state = QLabel("等待")
            state.setFont(theme.font(9))
            state.setStyleSheet("QLabel { color: __MUTED__; background: transparent; }")
            state.setMinimumWidth(48)
            state.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(state)
            self._body.addLayout(row)
            self._rows[str(path)] = (name, state)
        rest = len(items) - 10
        self._more.setText("另有 %d 个文件未展开" % rest if rest > 0 else "")
        self._more.setVisible(rest > 0)
        self._head.setText("处理进度 · 共 %d 个文件" % len(items))
        self.setVisible(True)

    def mark(self, progress) -> None:
        source = str(progress.result.source)
        pair = self._rows.get(source) or self._rows.get(str(Path(source)))
        if pair is None:
            return
        status = progress.result.status
        text, colour = {
            "success": ("完成", theme.OK.name()),
            "failed": ("失败", theme.DANGER.name()),
            "skipped": ("跳过", theme.TEXT_MUTED.name()),
        }.get(status, ("处理中", theme.TEXT_SOFT.name()))
        state = pair[1]
        state.setText(text)
        state.setStyleSheet("QLabel { color: %s; background: transparent; }" % colour)
        state.setToolTip(progress.result.detail or "")
        if status == "failed":
            self._failed.append(Path(source))

    def finish(self) -> None:
        for _name, state in self._rows.values():
            if state.text() == "等待":
                state.setText("未处理")
        if self._failed:
            self._retry_btn.setText("重试失败项 (%d)" % len(self._failed))
            self._retry_btn.setVisible(True)

    def reset(self) -> None:
        self._failed = []
        self._rows = {}
        self._retry_btn.setVisible(False)
        self.setVisible(False)


class _Stack(QStackedWidget):
    """只按「当前那一页」算高度的堆叠容器。

    QStackedWidget 默认取所有页里最高的那个，于是切成短的设置页时，卡片还是
    按操作目录的高度撑着，下面留出一大片空白。这里改成跟着当前页走。
    """

    def sizeHint(self):                            # noqa: N802
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):                     # noqa: N802
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()


class _OpTile(QFrame):
    """一个操作：一块 App 图标 + 名字 + 一句效果 + 覆盖数量。

    图标占 44 px、带圆角渐变底板——先认出图形，再读名字。数量 `8/12` 表示
    这批里它处理不了四个，混合类型时正是靠这个数字看出「选了它会漏掉谁」。
    """

    picked = Signal(str)

    def __init__(self, op: Op, matched: int, total: int) -> None:
        super().__init__()
        self.op = op
        self.setObjectName("opTile")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(196)
        self.setFixedHeight(64)
        self.setStyleSheet(
            "QFrame#opTile { background: __INK6__; border: 1px solid __INK10__;"
            " border-radius: 12px; }"
            "QFrame#opTile:hover { background: __INK14__; border-color: __INK26__; }")
        self.setAccessibleName(op.label)
        self.setAccessibleDescription(op.desc)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 8, 8, 8)
        row.setSpacing(8)

        mark = QLabel()
        mark.setFixedSize(44, 44)
        mark.setPixmap(glyphs.app_icon(op.glyph, 44, op.tint))
        row.addWidget(mark)

        text = QVBoxLayout()
        text.setSpacing(4)
        text.setContentsMargins(0, 0, 0, 0)
        text.addWidget(_label(translate(op.label), 10,
                              weight=QFont.Weight.DemiBold))
        text.addWidget(ElidedLabel(translate(op.desc), theme.font(9),
                                   theme.TEXT_MUTED))
        row.addLayout(text, 1)

        if total > 1 and matched < total:
            # 只在「管不全」时标数字：全都管是默认预期。
            scope = QLabel("%d/%d" % (matched, total))
            scope.setFont(theme.font(9, QFont.Weight.DemiBold))
            scope.setStyleSheet(
                "QLabel { color: __MUTED__; background: __INK8__;"
                " border-radius: 8px; padding: 4px 8px; }")
            scope.setToolTip(translate("这一步会作用到 %d 个文件（共 %d 个）"
                                       % (matched, total)))
            row.addWidget(scope, 0, Qt.AlignmentFlag.AlignVCenter)

        tip = translate(op.desc)
        if 0 < matched < total:
            tip += "\n\n" + translate(
                "只作用于能处理的 %d 个文件，其余 %d 个会被跳过。"
                % (matched, total - matched))
        self.setToolTip(tip + "\n\n" + translate("点击加入队列，右侧出现图标后即可设置"))

    def keyPressEvent(self, event) -> None:        # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.picked.emit(self.op.kind)
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event) -> None:    # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(self.op.kind)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:           # noqa: N802
        super().paintEvent(event)
        if not self.hasFocus():
            return
        painter = QPainter(self)
        pen = QPen(theme.ACCENT)
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 12, 12)


def _ago(stamp: str) -> str:
    """日志里的 ISO 时刻换成人话：刚刚 / 12 分钟前 / 昨天 / 03-14。

    列表只回答「多久以前」，精确到秒的那一串挂在 tooltip 上。同一周内用天数，
    再远退回月-日，跨年才带年份——和文件管理器的时间列一个路数。
    """
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return (stamp or "")[11:16] or "—"
    now = datetime.now()
    gap = int((now - when).total_seconds())
    if gap < 60:            # 含时钟被往回拨的情况，别出现「-3 分钟前」
        return "刚刚"
    if gap < 3600:
        return "%d 分钟前" % (gap // 60)
    if gap < 86400 and when.date() == now.date():
        return "%d 小时前" % (gap // 3600)
    days = (now.date() - when.date()).days
    if days <= 1:
        return "昨天"
    if days < 7:
        return "%d 天前" % days
    if when.year == now.year:
        return "%02d-%02d" % (when.month, when.day)
    return "%04d-%02d-%02d" % (when.year, when.month, when.day)


class _RunRow(QFrame):
    """一条执行记录：勾选框 + 时间 + 目录 + 改动数；点行本身展开详情。"""

    opened = Signal(str)
    picked = Signal(str, bool)

    def __init__(self, info: cvt.RunInfo, checked: bool = False,
                 when: str = "", when_width: int = 0) -> None:
        super().__init__()
        self.run_id = info.run_id
        self.setObjectName("runRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QFrame#runRow { background: __INK8__; border: 1px solid __INK14__;"
            " border-radius: 8px; }"
            "QFrame#runRow:hover { background: __INK10__; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 0, 8, 0)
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

        stamp = _label(when or _ago(info.created), 9,
                       weight=QFont.Weight.DemiBold)
        # 相对时间的字数不一样（「刚刚」两字、「12 分钟前」五字），各写各的会把
        # 右边的路径列推得参差不齐；整列共用最宽的那档宽度。
        if when_width > 0:
            stamp.setFixedWidth(when_width)
        stamp.setToolTip(info.created.replace("T", " ") or "—")
        row.addWidget(stamp)
        row.addWidget(ElidedLabel(info.root or "?", theme.font(9),
                                  theme.TEXT_MUTED), 1)
        row.addWidget(_muted("%d 项改动" % info.changes, 9))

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
        # 没有文件时不摆操作（也就没得可挑）；教程要讲这一块，讲的时候临时摆出来。
        self._catalog_forced = False
        self._pruning = False          # 正在播放「步骤退场」的动画
        self._preset_index: int | None = None   # 队列此刻装的是第几条预设
        self._custom_steps: list = []           # 翻去预设之前，自己那条队列

        self._steps: list[cvt.Step] = []
        self._editing: int | None = None      # 设置区里正在改哪一步
        self._tour: _Tour | None = None
        self._drafts: list[int] = []   # 空白步骤所在的位置（混合序列下标）
        self._last: cvt.RunResult | None = None
        self._open_run: str | None = None      # 展开了详情的那条记录
        self._picked: set[str] = set()         # 勾选待批量处理的记录
        self._worker: _Worker | None = None
        self._cancel = threading.Event()
        self._closed = False
        self._targets: list[tuple[str, str]] = [("PDF", "pdf")]

        self._guide_btn = _icon_btn("help", "用法", 26)
        self._guide_btn.clicked.connect(lambda: self._show_tour(force=True))
        self.actions_row.addWidget(self._guide_btn)
        self._build()
        self._load_rule()
        self._tour_pending = not self._settings.convert_tour_seen
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(lambda pg=self: pg.shutdown())

    def showEvent(self, event) -> None:            # noqa: N802
        super().showEvent(event)
        if self._tour_pending:
            # 构造时控件还没有几何（全是 0×0），量出来的框会落在左上角。
            self._tour_pending = False
            QTimer.singleShot(0, self._show_tour)
        if self._history_toggle.isChecked():
            self._render_history()   # 离开一阵再回来，「3 分钟前」早就不对了

    def resizeEvent(self, event) -> None:          # noqa: N802
        super().resizeEvent(event)
        if self._tour is not None:
            self._tour.setGeometry(self.rect())

    # ---------------------------------------------------------------- 组装
    def _build(self) -> None:
        self.files_dropped.connect(lambda items, pg=self: pg._add_paths(items))

        # 页面的滚动区只把内容撑到 minimumSizeHint：这个页面一屏放不下（文件 +
        # 步骤 + 预览 + 历史），不把布局的最小高度算进去，多出来的部分会被压成
        # 一条线，行与行直接叠在一起。
        self.body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        # 卡片固定在标题下方：切到较矮的设置页时，卡片只会从底部收起，
        # 不会因为上下拉伸重新分配而整体往下跳。
        self.body.addSpacing(8)

        # 教程只占顶部一条：看完就收起，之后这块高度归零。
        self._tour_box = QVBoxLayout()
        self._tour_box.setContentsMargins(0, 0, 0, 0)
        self.body.addLayout(self._tour_box)

        # 文件、步骤、输出到同在一张卡里：三段读下来就是「选什么 → 做什么 →
        # 放哪儿」，最后一行是执行按钮。
        card = Card()
        card.body.setSpacing(8)

        # ---- 文件：抬头右侧就是唯一的入口，文件和文件夹都从这一个按钮进
        files_head = QHBoxLayout()
        files_head.setSpacing(8)
        files_head.addWidget(_label("文件", 9, weight=QFont.Weight.DemiBold))
        self._file_count = _muted("0 个", 9)
        files_head.addWidget(self._file_count)
        self._kinds_label = _muted("", 9)
        files_head.addWidget(self._kinds_label)
        files_head.addStretch(1)
        self._clear_files_btn = _ghost("移除全部", "把文件移出列表（不删磁盘文件）")
        self._clear_files_btn.clicked.connect(lambda: self._clear_files())
        files_head.addWidget(self._clear_files_btn)
        self._add_btn = _dashed("＋ 文件", True, "添加文件（可多选）")
        self._add_btn.clicked.connect(lambda: self._pick_files())
        self._add_dir_btn = _dashed("＋ 文件夹", False, "把整个文件夹加进来")
        self._add_dir_btn.clicked.connect(lambda: self._pick_folder())
        # Ctrl+O 是文件类工具的通用入口；只在这一页有焦点时生效，不抢别的页。
        pick_key = QShortcut(QKeySequence.StandardKey.Open, self)
        pick_key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        pick_key.activated.connect(lambda: self._pick_files())
        # Ctrl+V 是这一类工具的第四个入口：贴文件、贴文件夹、贴截图。
        paste_key = QShortcut(QKeySequence.StandardKey.Paste, self)
        paste_key.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        paste_key.activated.connect(lambda: self._paste())
        files_head.addWidget(self._add_btn)
        files_head.addWidget(self._add_dir_btn)
        card.body.addLayout(files_head)

        self._file_box = QVBoxLayout()
        self._file_box.setSpacing(4)
        card.body.addLayout(self._file_box)

        card.body.addWidget(_hline())

        # ---- 步骤
        self._steps_head_host = QWidget()
        step_head = QHBoxLayout(self._steps_head_host)
        step_head.setContentsMargins(0, 0, 0, 0)
        step_head.setSpacing(8)
        # 左边这一栏永远是「能用的操作」，排了几步归右边那条队列说。
        self._step_title = _label("操作", 9, weight=QFont.Weight.DemiBold)
        step_head.addWidget(self._step_title)
        # 还没文件时，这一栏只有虚线空位——那句话就贴在这个标题右边，
        # 不再占一行版面。
        self._ops_hint = _muted("先加文件，能用的操作会排在这里", 9)
        self._ops_hint.setVisible(False)
        step_head.addSpacing(4)      # 8+4：标题和这句之间留一口气
        step_head.addWidget(self._ops_hint)
        # 会动原文件这件事，在这一行说一次；每行只留一个「改」字小牌。
        step_head.addSpacing(8)
        self._write_hint = _label("", 8.5, _danger_text())
        self._write_hint.setVisible(False)
        step_head.addWidget(self._write_hint)
        step_head.addStretch(1)
        # 「队列」和「操作」并排成一条基线，宽度锁成栏宽，正好压在队列栏上方。
        # 和左边「操作」同一套字：两栏抬头不该一个亮一个淡。
        self._rail_title = _label("队列", 9, weight=QFont.Weight.DemiBold)
        self._rail_title.setFixedWidth(96)
        self._rail_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        step_head.addWidget(self._rail_title)
        card.body.addWidget(self._steps_head_host)

        # 左边目录常驻、右边是这条流水线。没有「先建一个空步骤」这一步了：
        # 加了文件就能直接挑，挑一次加一步，加几次都行。
        self._panes_host = QWidget()
        panes = QHBoxLayout(self._panes_host)
        panes.setContentsMargins(0, 0, 0, 0)
        panes.setSpacing(12)

        # 主面积给「选功能 / 配参数」，两者共用一个栈，就地换页。
        self._stack = _Stack()
        self._catalog_page = QWidget()
        self._catalog_box = QVBoxLayout(self._catalog_page)
        self._catalog_box.setContentsMargins(0, 0, 0, 0)
        self._catalog_box.setSpacing(8)
        self._detail_page = QWidget()
        self._detail_box = QVBoxLayout(self._detail_page)
        self._detail_box.setContentsMargins(0, 0, 0, 0)
        self._detail_box.setSpacing(0)
        self._stack.addWidget(self._catalog_page)
        self._stack.addWidget(self._detail_page)
        # 没文件时这一页顶上去：一整块虚线占位，版面才不塌。
        self._empty_ops_page = _OpsPlaceholder()
        self._stack.addWidget(self._empty_ops_page)
        panes.addWidget(self._stack, 1)

        # 队列缩成窄栏：它是已排好的顺序，不是主工作区。
        rail = QFrame()
        rail.setObjectName("stepRail")
        rail.setFixedWidth(96)
        # 高度跟着内容走：默认策略会把这一栏拉成和左边一样高，空的时候像个白条。
        rail.setSizePolicy(QSizePolicy.Policy.Fixed,
                           QSizePolicy.Policy.Maximum)
        rail.setStyleSheet(
            "QFrame#stepRail { background: __INK4__; border: 1px solid __INK8__;"
            " border-radius: 12px; }")
        rail.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        rail.customContextMenuRequested.connect(
            lambda pos, pg=self: pg._preset_context_menu(pos))
        lane = QVBoxLayout(rail)
        lane.setContentsMargins(8, 8, 8, 8)
        # 栏内只有一列方块，方块的间距由 `_step_box` 自己管；这里不要额外的
        # spacing，否则空位会被推低 8px，和左边的虚线格对不齐。
        lane.setSpacing(0)
        # 标题不在栏内：「队列」和左边的「操作」同在一行，两条栏的标题才对得齐。
        # 预设也收在这一栏里：上面翻页，下面存，换预设就是换这一栏的内容。
        self._preset_bar = _PresetBar()
        self._preset_bar.prev_pressed.connect(lambda: self._flip_preset(-1))
        self._preset_bar.next_pressed.connect(lambda: self._flip_preset(1))
        self._preset_bar.setVisible(False)
        lane.addWidget(self._preset_bar)
        # 翻页时靠这个 0 高的间隙推着整个列表上下动：动 pos 会被布局打回原位。
        self._flip_gap = QWidget()
        self._flip_gap.setMaximumHeight(12)
        self._flip_gap.setMinimumHeight(0)
        lane.addWidget(self._flip_gap)
        self._step_list = _StepList()
        self._step_list.reordered.connect(lambda a, b, pg=self: pg._drop_step(a, b))
        self._step_box = self._step_list.box       # 渲染代码沿用这个名字
        lane.addWidget(self._step_list)
        # 空位和队列同住一栏：有步骤就收起，没步骤就摆在那儿等。
        self._rail_empty = _rail_empty_state()
        lane.addWidget(self._rail_empty)
        # 一颗按钮、两种身份：还没套预设时是「存为预设」，套上之后同一个
        # 位置换成「删除预设」——不并列摆一颗此刻用不上的。
        # 装在容器里，容器一收，连那道 8px 的缝一起消失，空栏才不留空。
        self._preset_actions = QWidget()
        acts = QVBoxLayout(self._preset_actions)
        acts.setContentsMargins(0, 8, 0, 0)
        acts.setSpacing(0)
        self._preset_action = QPushButton()
        self._preset_action.setFont(theme.font(9))
        self._preset_action.setFixedHeight(28)
        self._preset_action.setCursor(Qt.CursorShape.PointingHandCursor)
        self._preset_action.clicked.connect(
            lambda: self._take_preset_action())
        self._preset_action.setVisible(False)
        acts.addWidget(self._preset_action)
        self._preset_actions.setVisible(False)
        lane.addWidget(self._preset_actions)
        lane.addStretch(1)
        self._rail = rail
        panes.addWidget(rail, 0,
                        Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        card.body.addWidget(self._panes_host)

        # 逐文件状态：跑起来才有，跑完留着，下一批文件进来才清。
        self._run_panel = _RunPanel()
        self._run_panel.retry.connect(lambda paths, pg=self: pg._retry_failed(paths))
        card.body.addWidget(self._run_panel)

        card.body.addWidget(_hline())

        # ---- 输出到：路径后面紧跟一个小小的「更改」，不跟执行抢位置
        out_row = QHBoxLayout()
        out_row.setContentsMargins(0, 0, 0, 0)
        out_row.setSpacing(4)
        out_label = _label("输出到", 9, weight=QFont.Weight.DemiBold)
        out_label.setFixedWidth(52)
        out_row.addWidget(out_label)
        self._out_label = _muted("", 9)
        out_row.addWidget(self._out_label)
        self._out_btn = _tiny("更改…", "换个输出文件夹")
        self._out_btn.clicked.connect(lambda: self._pick_out())
        out_row.addWidget(self._out_btn)
        out_row.addStretch(1)
        card.body.addLayout(out_row)

        # ---- 最后一行只有执行按钮：它跑起来原地变「停止」，进度在上方抬头里
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(12)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda pg=self: pg._status_line(""))

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setVisible(False)   # 空闲时不占视觉：浅槽会被当成分隔线
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(6)
        self._bar.setStyleSheet(
            "QProgressBar { background: __INK8__; border: none; border-radius: 4px; }"
            "QProgressBar::chunk { background: %s; border-radius: 4px; }"
            % theme.ACCENT.name())
        # 进度条独占一行：藏在 footer 里时，一隐藏就会把执行按钮拉成整条。
        self._bar_row = QHBoxLayout()
        self._bar_row.setContentsMargins(0, 0, 0, 0)
        self._bar_row.addWidget(self._bar)
        card.body.addLayout(self._bar_row)
        foot.addStretch(1)
        self._start_btn = _primary("执行", "按上面的步骤处理这些文件")
        self._start_btn.clicked.connect(lambda: self._on_start())
        foot.addWidget(self._start_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(foot)
        self.body.addWidget(card)
        # 反馈贴着卡片：写在页面底下隔着半屏，等于没说。
        self._status = _muted("", 9)
        self._status.setWordWrap(True)
        self._status.setVisible(False)
        self.body.addWidget(self._status)
        self.body.addStretch(1)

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
        hist_head.setContentsMargins(16, 0, 16, 0)   # 与卡片内边距对齐
        hist_head.setSpacing(8)
        hist_head.addWidget(self._history_toggle)
        hist_head.addStretch(1)
        self._all_box = QCheckBox("全选")
        self._all_box.setFont(theme.font(9))
        self._all_box.setCursor(Qt.CursorShape.PointingHandCursor)
        # 和记录行里的勾选框同一套画法，免得一大一小两种方块。
        self._all_box.setStyleSheet(
            "QCheckBox::indicator { width: 14px; height: 14px; border-radius: 4px;"
            " border: 1px solid __INK30__; background: transparent; }"
            "QCheckBox::indicator:hover { border-color: %s; }"
            "QCheckBox::indicator:checked { background: %s; border-color: %s; }"
            % (theme.ACCENT.name(), theme.ACCENT.name(), theme.ACCENT.name()))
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
        history.setContentsMargins(16, 0, 16, 0)
        history.setSpacing(8)
        self._history_box = QVBoxLayout()
        self._history_box.setSpacing(8)
        history.addLayout(self._history_box)
        self._history_body.setVisible(False)
        self.body.addWidget(self._history_body)

        # 相对时间会过期：列表展开期间每分钟重算一次，收起就停。
        self._hist_clock = QTimer(self)
        self._hist_clock.setInterval(60_000)
        self._hist_clock.timeout.connect(self._tick_history)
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
        # 旧规则里可能存着「全部文件」的图片步骤：读回来就把范围补上，
        # 免得它在执行时对着 txt 安静跳过。
        self._steps = [self._normalized_step(step) for step in steps]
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
        # 每个文件的体积只量一次：一行一步都要用它算「这一步管几个文件」。
        sizes: dict[Path, int] = {}
        for path in self._files:
            try:
                sizes[path] = path.stat().st_size
            except OSError:
                sizes[path] = 0
        for index, step in enumerate(self._steps):
            matched = sum(1 for path in self._files
                          if step.filter.matches(path.name, path.suffix,
                                                 sizes.get(path, 0)))
            row = _StepRow(index, index, step, self._out_dir(), total, only,
                           matched, selected=(self._editing == index))
            row.edited.connect(lambda i, pg=self: pg._edit_step(i))
            row.removed.connect(lambda i, pg=self: pg._remove_step(i))
            row.moved.connect(lambda p, d, pg=self: pg._nudge_step(p, d))
            self._step_box.addWidget(row)
        # 没有文件就没有可选的操作，整块（目录 + 队列）一起收起来，空态只剩
        # 拖放区。教程要指它，那会儿会临时摆出来。
        self._sync_panes()
        self._sync_write_hint()
        self._refresh_header()

    # ---------------------------------------------------------------- 教程
    def _show_tour(self, force: bool = False) -> None:
        """首次进入时盖上蒙版讲五步；`force` 是从「用法」再点开的。"""
        if self._tour is not None:
            return
        if not force and self._settings.convert_tour_seen:
            return
        # 没文件时这一块是收起的，要讲就只能临时摆出来——讲完再收回去，
        # 常态不留一堆现在跑不动的操作。
        self._catalog_forced = True
        self._render_catalog()
        self._render_steps()
        coach = _Coach(self, self._tour_steps())
        coach.setGeometry(self.rect())
        coach.closed.connect(lambda pg=self: pg._close_tour())
        self._tour = coach
        coach.show()
        coach.raise_()
        coach.setFocus()

    def _tour_steps(self):
        """五步固定：即使还没加文件，目录与「存为预设」也会临时摆出来，框得住。"""
        return list(_TOUR)

    def _close_tour(self) -> None:
        tour = self._tour
        self._tour = None
        if tour is not None:
            tour.hide()
            tour.setParent(None)
            tour.deleteLater()
        if self._catalog_forced:
            self._catalog_forced = False
            self._render_catalog()
            self._render_steps()      # 教程借来的操作收回去
        if not self._settings.convert_tour_seen:
            self._settings.convert_tour_seen = True
            self._save()

    def _show_ops(self) -> bool:
        """这一块摆不摆：有文件才谈得上「能用的操作」，教程期间破例。"""
        return bool(self._files) or self._catalog_forced

    def _sync_panes(self) -> None:
        """操作区 + 队列这一块：一直都在，只是没文件时操作位换成虚线占位。"""
        shown = self._show_ops()
        self._panes_host.setVisible(True)
        self._steps_head_host.setVisible(True)
        self._ops_hint.setVisible(not shown)
        self._rail.setVisible(True)
        self._rail_empty.setVisible(not self._steps)
        self._sync_preset_bar()

    def _show_catalog_page(self) -> None:
        """列表页 / 占位页之间换页。正在改某一步、或在看预设时都别抢。"""
        if self._editing is not None:
            return
        self._stack.setCurrentWidget(self._catalog_page if self._show_ops()
                                     else self._empty_ops_page)

    def _render_catalog(self) -> None:
        """文件变了才重建左边目录：可用操作只跟种类和数量有关。"""
        # 先摘出控件树再删：deleteLater 生效前它仍会被整页扫描扫到。
        while self._catalog_box.count():
            item = self._catalog_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if not self._show_ops():
            self._show_catalog_page()
            self._sync_panes()
            return                      # 没文件：摆占位，别列一堆现在跑不动的操作
        kinds = kinds_of(self._files)
        # 教程里第一次进来也要有东西可框：那时 kinds 是空的，目录会退成通用组。
        ops = ops_catalog(kinds, len(self._files))
        catalog = _OpCatalog(ops, kinds, len(self._files))
        catalog.picked.connect(lambda kind, pg=self: pg._pick_op(kind))
        self._catalog_box.addWidget(catalog)
        self._show_catalog_page()
        self._sync_panes()

    def _sync_write_hint(self) -> None:
        """抬头那一句：有几步会动原文件。为零时整句收起来。"""
        writes = cvt.writes_of(self._steps)
        self._write_hint.setText("· %d 步会改动原文件" % len(writes) if writes else "")
        self._write_hint.setVisible(bool(writes))

    def _render_files(self) -> None:
        _drop_layout(self._file_box)
        if not self._files:
            # 空着就说明白：能拖什么、还能点哪儿。留白屏等于让人猜。
            self._file_count.setText("")
            self._clear_files_btn.setVisible(False)
            self._kinds_label.setText("")
            hint = _DropHint(self._recent_files())
            hint.picked.connect(lambda p, pg=self: pg._add_paths([p]))
            self._file_box.addWidget(hint)
            self._render_catalog()
            self._refresh_header()
            return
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
        for path in self._files[:3]:
            try:
                size = human_size(path.stat().st_size)
            except OSError:
                size = "找不到"
            row = _QueueRow(path, size)
            row.removed.connect(lambda p, pg=self: pg._remove_file(p))
            self._file_box.addWidget(row)
        if len(self._files) > 3:
            self._file_box.addWidget(
                _muted("另有 %d 个文件未列出" % (len(self._files) - 3), 9))
        self._render_catalog()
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
        # 一列共用一个时间宽度：字宽跟着内容走，但整列要齐。
        stamps = [_ago(info.created) for info in runs]
        metrics = QFontMetrics(theme.font(9, QFont.Weight.DemiBold))
        width = max(metrics.horizontalAdvance(text) for text in stamps) + 2
        for info, stamp in zip(runs, stamps):
            row = _RunRow(info, info.run_id in self._picked, stamp, width)
            row.opened.connect(lambda rid, pg=self: pg._open_detail(rid))
            row.picked.connect(lambda rid, on, pg=self: pg._pick(rid, on))
            self._history_box.addWidget(row)
            if info.run_id == self._open_run:
                self._history_box.addWidget(self._detail_card(info))
        self._sync_pick()
        self._relocalize()

    def _detail_card(self, info: cvt.RunInfo) -> QWidget:
        """点开某条记录后才出现的详情：改动构成 + 动作。时间与目录行里已经有了。"""
        card = QFrame()
        card.setObjectName("runDetail")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setStyleSheet(
            "QFrame#runDetail { background: __INK4__; border: 1px solid __INK10__;"
            " border-radius: 12px; }")
        col = QVBoxLayout(card)
        col.setContentsMargins(12, 8, 12, 8)
        col.setSpacing(8)

        journal = cvt.load_journal(info.run_id)
        if journal is None:
            col.addWidget(_muted(
                "日志已经清理，这一条看不到细节，也不能再撤销。", 9))
        else:
            counts: dict[str, int] = {}
            for entry in journal.entries:
                name = _ACTION_NAMES.get(entry["action"], entry["action"])
                counts[name] = counts.get(name, 0) + 1
            detail = " · ".join("%s %d" % pair for pair in counts.items())
            col.addWidget(_muted(
                "共 %d 项：%s" % (len(journal.entries), detail or "无"), 9))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        target = (journal.out_dir if journal is not None else None) or Path(info.root or "")
        # 完成之后只该做三件事：打开文件、打开所在文件夹、复制路径。其余都
        # 往后退一步——「撤销这次」是后悔药，必须留着但也排在后面。
        just_ran = self._last is not None and self._last.run_id == info.run_id
        outs = [item.output for item in getattr(self._last, "results", ())
                if just_ran and item.status == "success" and item.output]
        if just_ran and len(outs) == 1:
            open_one = _pill("打开文件", "用系统默认程序打开这次产出的那个文件")
            open_one.clicked.connect(lambda o=outs[0]: self._open_file(Path(o)))
            buttons.addWidget(open_one)
        open_btn = _pill("打开文件夹", "在文件管理器里打开输出目录")
        open_btn.clicked.connect(lambda: self._open_path(Path(target)))
        buttons.addWidget(open_btn)
        copy_btn = _pill("复制路径", "把输出目录复制到剪贴板")
        copy_btn.clicked.connect(
            lambda p=str(target): self._copy_path(p))
        buttons.addWidget(copy_btn)
        undo_btn = _pill("撤销这次", "还原这次执行的全部改动")
        undo_btn.clicked.connect(lambda: self._undo_run(info.run_id))
        undo_btn.setEnabled(journal is not None)
        buttons.addWidget(undo_btn)
        forget_btn = _danger("删除记录", "只删记录与备份，已经处理好的文件不动")
        forget_btn.clicked.connect(lambda: self._forget_run(info.run_id))
        buttons.addWidget(forget_btn)
        if self._last is not None and self._last.run_id == info.run_id:
            export_btn = _pill("导出报告")
            export_btn.clicked.connect(lambda: self._export())
            buttons.addWidget(export_btn)
        buttons.addStretch(1)
        col.addLayout(buttons)

        # 缩进 + 强调色描边：让它看得出是「上面那条的详情」，不是又一条记录。
        card.setStyleSheet(
            "QFrame#runDetail { background: __INK6__; border: 1px solid %s;"
            " border-radius: 12px; }" % theme.accent_rgba(0.35))
        holder = QWidget()
        wrap = QHBoxLayout(holder)
        wrap.setContentsMargins(24, 0, 0, 0)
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
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(translate("删除执行记录"))
        box.setText(
            "删除 %d 条记录（含备份）。\n\n只删记录与备份，已经处理好的文件"
            "不会被改动；删掉之后就不能再撤销对应的执行了。" % count)
        localize_widget(box)
        yes = box.addButton(translate("删除"), QMessageBox.ButtonRole.AcceptRole)
        yes.setStyleSheet(
            "QPushButton { color: white; background: %s; border: none;"
            " border-radius: 8px; padding: 4px 14px; }" % _danger_text().name())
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
        metrics = QFontMetrics(theme.font(9))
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
        # 没有文件时目录里只有一句提示，本身就没有可点的卡片。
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
    def _auto_filter(self, kind: str) -> cvt.Filter:
        """这一步能处理哪些文件，就写进它自己的范围里。

        以前只在「文件种类超过一种」时才收窄：一条图片步骤在只有图片时会被
        记成「全部文件」，存成预设、回头套到 txt 上照样放行。范围是这一步的
        属性，跟当下这批文件碰巧有几种无关。
        """
        op = OP_BY_KIND.get(op_kind_of(kind))
        if op is None or not op.exts:
            return cvt.Filter()
        return cvt.Filter(exts=op.exts)

    def _normalized_step(self, step: cvt.Step) -> cvt.Step:
        """老预设里写成「全部文件」的步骤，按它真正能处理的类型补上范围。

        补这一下不只是为了好看：`_preset_fit` 和执行层都按 `filter` 选文件，
        空范围等于「谁都能喂」，图片步骤会安静地跳过 txt（用户看到的是
        「没报错也没做事」）。
        """
        op = OP_BY_KIND.get(op_kind_of(step.type))
        if step.filter.empty() and op is not None and op.exts:
            return cvt.Step(step.type, dict(step.params),
                            cvt.Filter(exts=op.exts), step.id)
        return step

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

    def _add_step(self, kind: str, draft=None, params: dict | None = None) -> int:
        """按默认参数加一步，插在流水线末尾；返回它的下标。"""
        kind, params = step_of(kind, dict(params) if params else
                               default_params(kind))
        step = cvt.Step(kind, params, self._auto_filter(kind))
        self._steps.append(step)
        self._render_steps()
        self._persist_rule()
        return len(self._steps) - 1

    def _set_param(self, index: int, key: str, value) -> None:
        """行里那个「基础参数」被改了：只换参数，类型与范围不动。"""
        if not 0 <= index < len(self._steps):
            return
        step = self._steps[index]
        params = dict(step.params)
        params[key] = value
        self._steps[index] = cvt.Step(step.type, params, step.filter, step.id)
        self._render_steps()
        self._persist_rule()

    def _drop_preset_mark(self) -> None:
        """手工改过队列，就不再算「还套着某条预设」——它成了你自己的队列。"""
        if self._preset_index is None:
            return
        self._custom_steps = list(self._steps)
        self._preset_index = None
        self._sync_preset_bar()

    def _pick_op(self, kind: str) -> None:
        """点操作：一律先入队，再在设置区打开它。

        不做「有些直接加、有些要设置」的分支——规则只有一条，用户不必先判断
        这个操作属于哪一种。参数为空的步骤，设置区只说一句「不需要设置」。
        """
        self._drop_preset_mark()
        index = self._add_step(kind)
        self._open_step_config(kind, index)

    def _open_step_config(self, kind: str, index: int | None = None) -> None:
        op = OP_BY_KIND.get(op_kind_of(kind))
        if op is None:
            return
        step = None
        if index is not None and 0 <= index < len(self._steps):
            step = self._steps[index]
        else:
            index = None
        self._close_detail()
        matched, total, scope = -1, len(self._files), []
        if step is not None and total:
            sizes = {}
            for path in self._files:
                try:
                    sizes[path] = path.stat().st_size
                except OSError:
                    sizes[path] = 0
            for path in self._files:
                if step.filter.matches(path.name, path.suffix, sizes.get(path, 0)):
                    scope.append(path.name)
            matched = len(scope)
        page = _DetailPage(op, step, self._targets, index=index,
                           total=total, matched=matched, scope=tuple(scope))
        page.submitted.connect(lambda k, p, i=index: self._commit_detail(k, p, i))
        page.cancelled.connect(self._close_detail)
        page.removed.connect(lambda i, pg=self: pg._remove_step(i))
        # 不设横向对齐：面板要铺到可用宽度，两栏才站得开；上限由它自己的
        # maximumWidth 管着。
        page.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self._detail_box.addWidget(page)
        self._editing = index
        self._render_steps()
        self._stack.setCurrentWidget(self._detail_page)
        page.setFocus()

    def _close_detail(self) -> None:
        while self._detail_box.count():
            item = self._detail_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._editing = None
        self._show_catalog_page()
        self._render_steps()

    def _commit_detail(self, kind: str, params: dict, index) -> None:
        self._drop_preset_mark()
        kind, params = step_of(kind, params)
        if index is None:
            self._steps.append(cvt.Step(kind, params, self._auto_filter(kind)))
        elif 0 <= index < len(self._steps):
            old = self._steps[index]
            self._steps[index] = cvt.Step(kind, params, old.filter, old.id)
        self._close_detail()
        self._render_steps()
        self._persist_rule()

    def _edit_step(self, index: int) -> None:
        if not 0 <= index < len(self._steps):
            return
        self._open_step_config(self._steps[index].type, index)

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
            if isinstance(widget, _StepRow) and widget.pos == target:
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
        self._drop_preset_mark()
        if not 0 <= index < len(self._steps):
            return
        # 设置区正开着被删的那一步：先收起来，免得继续改一个已经不存在的步骤。
        if self._editing is not None:
            self._close_detail()
        # 去掉这一项后重算空行位置，避免指向不存在的下标。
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
            if self._worker is None:
                self._run_panel.reset()
            self._render_files()

    def _retry_failed(self, paths) -> None:
        """只重跑失败的那几个文件；步骤用上一次的那串。"""
        if not paths or self._worker is not None:
            return
        if not self._steps and getattr(self, "_last_steps", None):
            self._steps = list(self._last_steps)
        self._files = [Path(item) for item in paths]
        self._render_files()
        self._render_steps()
        self._on_start()

    def _paste(self) -> None:
        """Ctrl+V：贴文件、贴文件夹、贴截图。走本机，不联网。"""
        mime = QApplication.clipboard().mimeData()
        if mime is not None and mime.hasUrls():
            paths = [Path(url.toLocalFile()) for url in mime.urls()
                     if url.isLocalFile()]
            files = [item for item in paths if item.is_file()]
            folders = [item for item in paths if item.is_dir()]
            if files:
                self._add_paths(files)
            for folder in folders:
                self._add_folder(str(folder))
            if files or folders:
                self._status_line("已粘贴 %d 项" % (len(files) + len(folders)))
                return
        if mime is not None and mime.hasImage():
            image = QImage(mime.imageData())
            if image.isNull():
                self._status_line("剪贴板里这张图读不出来。", warn=True)
                return
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = self._out_dir() / ("pasted-%s.png" % stamp)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not image.save(str(target), "PNG"):
                    raise OSError("写不进这个目录")
            except OSError as exc:
                self._status_line("截图存不下来：%s" % exc, warn=True)
                return
            self._add_paths([target])
            self._status_line("已把截图存成 %s" % target.name)
            return
        self._status_line("剪贴板里没有文件或图片。", warn=True)

    def _recent_files(self, limit: int = 3) -> list[Path]:
        """最近处理过的文件：从回滚日志里取源路径，给空状态当入口。"""
        out: list[Path] = []
        try:
            runs = cvt.listing(2)
        except OSError:
            return out
        for info in runs:
            journal = cvt.load_journal(info.run_id)
            if journal is None:
                continue
            for entry in journal.entries:
                path = Path(str(entry.get("src") or ""))
                if not path.is_file() or path in out:
                    continue
                out.append(path)
                if len(out) >= limit:
                    return out
        return out

    def _pick_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, translate("选择文件"), str(Path.home()))
        if paths:
            self._add_paths(paths)

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, translate("选择文件夹"), str(Path.home()))
        if folder:
            self._add_folder(folder)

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

    # ---------------------------------------------------------------- 预设
    def _presets(self) -> list[tuple[str, str]]:
        """配置里存着的队列：(名字, 原始 JSON)。坏掉的一条跳过，不带崩整列。"""
        out: list[tuple[str, str]] = []
        for raw in list(self._settings.convert_presets or []):
            try:
                name, _steps = cvt.loads(raw)
            except (TypeError, ValueError):
                continue
            out.append((name or "未命名", str(raw)))
        return out

    def _sync_preset_bar(self) -> None:
        """预设这一组：翻页条、名字、以及那颗「存 / 删」按钮。"""
        bar = getattr(self, "_preset_bar", None)
        if bar is None:
            return
        items = self._presets()
        total = len(items)
        if self._preset_index is not None and self._preset_index >= total:
            self._preset_index = None
        loaded = self._preset_index is not None
        # 「自定义」也算作一页（第 1 页），所以永远有路回到自己那条队列。
        pages = total + 1
        # 一个文件都没有时翻页没有意义，摆着只会让人点个空；有文件才出来。
        bar.setVisible(bool(self._files) and total > 0)
        if total:
            page = (self._preset_index + 1) if loaded else 0
            bar.show_page(page, pages)
            if loaded:
                bar.setToolTip(translate(
                    "第 %d/%d 页：%s，左右翻页换一页"
                    % (page + 1, pages, items[self._preset_index][0])))
            else:
                bar.setToolTip(translate("第 1/%d 页：自定义队列" % pages))
        self._sync_rail_title(items)
        self._style_preset_action(loaded)
        # 教程要讲「存成预设」，那会儿先摆出来（队列还空着，点也不会出事）。
        show = loaded or bool(self._steps) or self._catalog_forced
        self._preset_action.setVisible(show)
        self._preset_actions.setVisible(show)
        # 子项藏起来不会把父栏的旧高度叫回来（高度策略是「跟着内容走」，
        # 但布局不会自己重算），不主动收一次，空态底部就挂一条空白。
        # invalidate() 先清掉布局缓存的 sizeHint，adjustSize() 才算得准。
        self._rail.layout().invalidate()
        self._rail.adjustSize()

    def _sync_rail_title(self, items) -> None:
        """右上那一格：平时写「队列」，套着预设时直接写名字。

        两种状态都是 96 宽、侧栏居中——这一格是「这一栏现在是什么」，
        不是标题加注脚；名字太长就省略，完整的那份在悬停里。
        """
        title = getattr(self, "_rail_title", None)
        if title is None:
            return
        title.setFixedWidth(96)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if self._preset_index is None:
            title.setText(translate("队列"))
            title.setToolTip("")
            return
        name = items[self._preset_index][0]
        title.setText(title.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideRight, 88))
        title.setToolTip(translate("当前预设：%s" % name))

    def _style_preset_action(self, delete: bool) -> None:
        """同一颗按钮换身份：存为预设（中性）↔ 删除预设（红描边）。"""
        if delete:
            text = translate("删除预设")
            tip = translate("删除当前预设")
            qss = ("QPushButton { color: %s; background: transparent;"
                   " border: 1px dashed __INK18__; border-radius: 12px;"
                   " padding: 0 12px; }"
                   "QPushButton:hover { background: rgba(255,69,58,0.12);"
                   " border-color: rgba(255,69,58,0.50); }"
                   % _danger_text().name())
        else:
            text = translate("存为预设")
            tip = translate("把这条队列存成预设")
            qss = ("QPushButton { color: __MUTED__; background: transparent;"
                   " border: 1px dashed __INK18__; border-radius: 12px;"
                   " padding: 0 12px; }"
                   "QPushButton:hover { color: __TEXT__;"
                   " border-color: __INK30__; }")
        if self._preset_action.text() != text:
            self._preset_action.setText(text)
        self._preset_action.setToolTip(tip)
        self._preset_action.setStyleSheet(qss)

    def _take_preset_action(self) -> None:
        """那颗按钮现在是什么意思，就做哪件事。"""
        if self._preset_index is None:
            self._save_preset()
        else:
            self._forget_current_preset()

    def _forget_current_preset(self) -> None:
        """删掉此刻翻到的那一条。"""
        items = self._presets()
        if not items:
            return
        index = self._preset_index if self._preset_index is not None else 0
        self._forget_preset(items[index][1])

    def _flip_preset(self, delta: int) -> None:
        """在边栏里翻一页：第 1 页是自定义队列，后面依次是存下来的预设。"""
        items = self._presets()
        total = len(items)
        if not total:
            return
        pages = total + 1
        current = 0 if self._preset_index is None else self._preset_index + 1
        page = (current + delta) % pages
        if page == current:
            return
        effect = QGraphicsOpacityEffect(self._step_list)
        effect.setOpacity(1.0)
        self._step_list.setGraphicsEffect(effect)
        group = QParallelAnimationGroup(self)
        fade = QPropertyAnimation(effect, b"opacity", group)
        fade.setDuration(110)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        # 位移交给布局：把列表上方的间隙撑到 12px，整列就往下走一截。
        move = QPropertyAnimation(self._flip_gap, b"minimumHeight", group)
        move.setDuration(110)
        move.setStartValue(0)
        move.setEndValue(12)
        move.setEasingCurve(QEasingCurve.Type.InCubic)
        group.addAnimation(fade)
        group.addAnimation(move)
        group.finished.connect(lambda p=page: self._page_in(p))
        group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _page_in(self, page: int) -> None:
        self._show_page(page)
        effect = QGraphicsOpacityEffect(self._step_list)
        effect.setOpacity(0.0)
        self._step_list.setGraphicsEffect(effect)
        group = QParallelAnimationGroup(self)
        fade = QPropertyAnimation(effect, b"opacity", group)
        fade.setDuration(150)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        back = QPropertyAnimation(self._flip_gap, b"minimumHeight", group)
        back.setDuration(150)
        back.setStartValue(12)
        back.setEndValue(0)
        back.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(fade)
        group.addAnimation(back)
        group.finished.connect(lambda: self._step_list.setGraphicsEffect(None))
        group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _preset_fit(self, steps) -> int:
        """这条预设里有几步能落到当前文件上；没文件时不判配不配。"""
        if not self._files:
            return len(steps)
        sizes: dict[Path, int] = {}
        for path in self._files:
            try:
                sizes[path] = path.stat().st_size
            except OSError:
                sizes[path] = 0
        return sum(
            1 for step in steps
            if any(step.filter.matches(path.name, path.suffix,
                                       sizes.get(path, 0))
                   for path in self._files))

    def _show_page(self, page: int) -> None:
        """翻到第几页：0 是自定义，其余对应预设。"""
        if page <= 0:
            self._back_to_custom()
        else:
            self._load_preset(page - 1)

    def _back_to_custom(self) -> None:
        """回到自己那条队列——翻页条永远留着这一页，不怕进去出不来。"""
        if self._preset_index is None:
            return
        if self._editing is not None:
            self._close_detail()
        self._steps = list(self._custom_steps)
        self._drafts = []
        self._preset_index = None
        self._render_steps()
        self._persist_rule()
        self._sync_preset_bar()
        self._status_line("回到自定义队列。")

    def _load_preset(self, index: int) -> None:
        items = self._presets()
        if not 0 <= index < len(items):
            return
        name, raw = items[index]
        try:
            _name, loaded = cvt.loads(raw)
        except (TypeError, ValueError) as exc:
            self._status_line("这个预设读不出来：%s" % exc, warn=True)
            return
        steps = [self._normalized_step(step) for step in loaded]
        usable = self._preset_fit(steps)
        if steps and not usable:
            # 一步都落不到这批文件上：装进去只会得到一条全是「跳过」的队列。
            self._status_line("「%s」不适用于这批文件。" % name, warn=True)
            return
        if self._editing is not None:
            self._close_detail()
        if self._preset_index is None:
            # 从自己的队列翻过来：先把它收进快照，翻回去才有得还原。
            self._custom_steps = list(self._steps)
        self._steps = list(steps)
        self._drafts = []
        self._preset_index = index
        self._render_steps()
        self._persist_rule()
        self._sync_preset_bar()
        if usable < len(steps):
            self._status_line("已装载「%s」，其中 %d 步对这批文件不起作用。"
                              % (name, len(steps) - usable), warn=True)
        else:
            self._status_line("已装载预设「%s」（%d 步）。" % (name, len(steps)))

    def _preset_context_menu(self, pos) -> None:
        """右键边栏：删掉当前这一页的预设（桌面惯例，不占版面）。"""
        items = self._presets()
        if not items:
            return
        index = self._preset_index if self._preset_index is not None else 0
        name, raw = items[index]
        menu = QMenu(self)
        act = menu.addAction(translate("删除预设「%s」" % name))
        act.triggered.connect(lambda: self._forget_preset(raw))
        menu.exec(self._rail.mapToGlobal(pos))

    def _save_preset(self) -> None:
        if not self._steps:
            return
        default = "预设 %d" % (len(self._presets()) + 1)
        name = _ask_name(self, "存为预设", "给这条队列起个名字", default)
        if not name:
            return
        try:
            raw = cvt.dumps(self._steps, name)
        except (TypeError, ValueError) as exc:
            self._status_line("存不下来：%s" % exc, warn=True)
            return
        self._settings.convert_presets = [
            *list(self._settings.convert_presets or []), raw]
        self._save()
        # 存下来的就是这条队列，所以它同时也是你的自定义那一页。
        self._custom_steps = list(self._steps)
        self._preset_index = len(self._presets()) - 1
        self._sync_preset_bar()
        self._status_line("已存为预设「%s」。" % name)
        self._refresh_header()

    def _apply_preset(self, raw: str) -> None:
        try:
            name, steps = cvt.loads(raw)
        except (TypeError, ValueError) as exc:
            self._status_line("这个预设读不出来：%s" % exc, warn=True)
            return
        if self._steps and not _ask(
                self, "换成预设「%s」" % name,
                "当前的 %d 个步骤会被替换。" % len(self._steps), yes="替换"):
            return
        if self._editing is not None:
            self._close_detail()
        self._steps = list(steps)
        self._drafts = []
        self._render_steps()
        self._persist_rule()
        self._status_line("已套用预设「%s」（%d 步）。" % (name or "未命名",
                                                          len(steps)))

    def _forget_preset(self, raw: str) -> None:
        items = self._presets()
        name = next((item[0] for item in items if item[1] == raw), "未命名")
        current = self._preset_index
        was_current = (current is not None and 0 <= current < len(items)
                       and items[current][1] == raw)
        if not _ask(self, "删除预设「%s」" % name,
                    "只删这一条预设，队列里的步骤和文件都不动。",
                    yes="删除", danger=True):
            return
        self._settings.convert_presets = [
            item for item in list(self._settings.convert_presets or [])
            if item != raw]
        self._save()
        if not was_current:
            self._sync_preset_bar()
        else:
            remaining = self._presets()
            if not remaining:
                # 一条预设都不剩了：翻页条会连「预设页」一起收走，回到自定义。
                self._back_to_custom()
            else:
                # 顺延到同位置的下一条；删的是最后一条就自然落到新的末条。
                nxt = min(current, len(remaining) - 1)
                self._load_preset(nxt)
                if self._preset_index != nxt:
                    # 这条对不上现在这批文件、装不上：别停在半路。
                    self._back_to_custom()
        self._status_line("已删除预设「%s」。" % name)

    def _stale_steps(self) -> list[int]:
        """按现在这批文件重算：一个文件都碰不到的步骤，已经没有依据了。"""
        if not self._files:
            return list(range(len(self._steps)))
        sizes: dict[Path, int] = {}
        for path in self._files:
            try:
                sizes[path] = path.stat().st_size
            except OSError:
                sizes[path] = 0
        stale = []
        for index, step in enumerate(self._steps):
            hit = any(step.filter.matches(path.name, path.suffix,
                                          sizes.get(path, 0))
                      for path in self._files)
            if not hit:
                stale.append(index)
        return stale

    def _prune_steps(self) -> None:
        """文件一变就复核队列：对不上任何文件的步骤，缩掉、淡出，再移除。"""
        if self._pruning:
            return
        stale = self._stale_steps()
        if not stale:
            return
        # 队列没显示（文件撤光了）或者行还没建出来，就没得可演；直接清。
        if not self._rail.isVisible() or self._step_box.count() != len(self._steps):
            self._flush_stale(stale)
            return
        self._pruning = True
        group = QParallelAnimationGroup(self)
        for index in stale:
            item = self._step_box.itemAt(index)
            row = item.widget() if item is not None else None
            if row is None:
                continue
            row.setMinimumHeight(0)      # setFixedSize 把最小高度钉死了
            row.setMaximumHeight(64)
            effect = QGraphicsOpacityEffect(row)
            effect.setOpacity(1.0)
            row.setGraphicsEffect(effect)
            # 先淡出再收起：两件事同时做的话，方块收缩时会露出被裁掉一半的图标。
            seq = QSequentialAnimationGroup(group)
            fade = QPropertyAnimation(effect, b"opacity")
            fade.setDuration(130)
            fade.setStartValue(1.0)
            fade.setEndValue(0.0)
            seq.addAnimation(fade)
            shrink = QPropertyAnimation(row, b"maximumHeight")
            shrink.setDuration(150)
            shrink.setStartValue(64)
            shrink.setEndValue(0)
            shrink.setEasingCurve(QEasingCurve.Type.InCubic)
            seq.addAnimation(shrink)
            group.addAnimation(seq)
        group.finished.connect(lambda: self._flush_stale(stale))
        group.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _flush_stale(self, stale: list[int]) -> None:
        """动画走完（或没机会演）之后，真正把这几步从队列里拿掉。"""
        self._pruning = False
        dropped = len(stale)
        if not dropped:
            return
        had_files = bool(self._files)
        drop = set(stale)
        self._steps = [step for index, step in enumerate(self._steps)
                       if index not in drop]
        self._drafts = []
        if self._editing is not None:
            self._close_detail()          # 正在改的那一步可能就在其中
        else:
            self._render_steps()
        self._persist_rule()
        self._drop_preset_mark()
        if not had_files:
            self._status_line("文件已清空，同时清掉了 %d 个步骤。" % dropped)
        else:
            self._status_line("有 %d 个步骤对剩下的文件不生效，已移出。" % dropped)

    def _remove_file(self, path: Path) -> None:
        self._files = [item for item in self._files
                       if str(item).lower() != str(path).lower()]
        self._render_files()
        self._prune_steps()

    def _clear_files(self) -> None:
        if not self._files:
            return
        self._files = []
        self._status_line("")
        if self._worker is None:
            self._run_panel.reset()
        self._render_files()
        self._prune_steps()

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
    def _on_start(self, files=None) -> None:
        if self._worker is not None:
            return
        items = list(files) if files else list(self._files)
        if not items:
            self._status_line("先用「添加文件」挑几个要处理的文件。", warn=True)
            return
        if not self._steps:
            self._status_line("从左边挑一个操作，双击加到右边。", warn=True)
            return
        writes = cvt.writes_of(self._steps)
        if writes:
            lines = ["· %s — %s" % (translate(step.label), translate(step.summary()))
                     for step in writes]
            if not _ask(self, "确认改动原文件",
                        translate("以下步骤会改动或删除原文件：") + "\n\n"
                        + "\n".join(lines) + "\n\n"
                        + translate("删除的文件会先备份；执行完可以在「最近执行」里整批撤销。")
                        + "\n\n" + translate("开始执行吗？"), yes="开始",
                        danger=True):
                return

        out_dir = self._out_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _alert(self, "输出目录不可用", str(exc), error=True)
            return

        self._cancel.clear()
        self._last = None
        self._last_steps = list(self._steps)     # 重跑失败项时要用回来
        self._run_panel.start(items)
        worker = _Worker(items, list(self._steps), out_dir, None,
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
        self._bar.setVisible(True)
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
        self._run_panel.mark(progress)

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
            self._run_panel.finish()
            self._progress("")
            self._bar.setValue(100)
            QTimer.singleShot(2500, lambda pg=self: pg._reset_bar())
            if self._last is not None:
                self._history_toggle.setChecked(True)
                self._reset_inputs()
        self._refresh_header()
        worker.deleteLater()

    def _reset_inputs(self) -> None:
        """跑完只清文件，步骤留着：换一批同类文件不用重新排流水线。"""
        self._files = []
        self._drafts = []
        self._render_files()
        self._render_steps()
        self._persist_rule()

    def _reset_bar(self) -> None:
        """满格停一会儿再归零：立刻消失会让人以为没跑完。"""
        if self._closed or self._worker is not None:
            return
        self._bar.setValue(0)
        self._bar.setVisible(False)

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
            self._hist_clock.start()
        else:
            self._hist_clock.stop()

    def _tick_history(self) -> None:
        """只在这块是展开的时候被定时器叫醒，重算「多久以前」。"""
        if self._history_toggle.isChecked():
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

    def _open_file(self, path: Path) -> None:
        if not path or not Path(path).is_file():
            self._status_line("这个文件已经不在了。", warn=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _copy_path(self, text: str) -> None:
        QApplication.clipboard().setText(str(text or ""))
        self._status_line("已复制路径")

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
