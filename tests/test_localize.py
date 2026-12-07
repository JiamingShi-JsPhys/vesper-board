"""英文层：控件树翻译与切回中文的原文恢复。"""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from wsdock import i18n
from wsdock.ui.localize import localize_widget, translate


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_language():
    before = i18n.LANG
    yield
    i18n.set_language(before)


def test_translate_static_and_dynamic():
    i18n.set_language("en")
    assert translate("作业") == "Homework"
    assert translate("待交 3 项 · 最近 1 天") == "3 to submit · soonest in 1 days"
    assert translate("第 2 节") == "Period 2"
    assert translate("还有 15 分钟") == "15 min left"
    assert translate("开放 12-10 08:00") == "Available 12-10 08:00"
    assert translate("可提交至 12-20 08:00") == "Submit until 12-20 08:00"
    assert translate("Classical Mechanics") == "Classical Mechanics"


def test_translate_returns_chinese_when_not_english():
    i18n.set_language("zh")
    assert translate("作业") == "作业"


def test_widget_tree_translates_and_restores():
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    app = QApplication.instance() or QApplication([])
    label = QLabel("作业")
    button = QPushButton("刷新")
    hold = QLabel("自定义课程名")            # 用户数据不应被改
    from PySide6.QtWidgets import QWidget
    root = QWidget()
    from PySide6.QtWidgets import QVBoxLayout
    box = QVBoxLayout(root)
    box.addWidget(label)
    box.addWidget(button)
    box.addWidget(hold)

    i18n.set_language("en")
    localize_widget(root)
    assert label.text() == "Homework"
    assert button.text() == "Refresh"
    assert hold.text() == "自定义课程名"

    i18n.set_language("zh")
    localize_widget(root)
    assert label.text() == "作业"
    assert button.text() == "刷新"
    app.processEvents()


def test_main_pages_have_no_chinese_when_english(tmp_path, monkeypatch):
    """英文模式下主页面不应再残留中文标签（回归守卫）。"""
    import re
    from datetime import datetime, timedelta

    from PySide6.QtWidgets import QApplication, QAbstractButton, QLabel

    from wsdock import paths, vault
    from wsdock.models import Assignment, Snapshot
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")
    app = QApplication.instance() or QApplication([])
    i18n.set_language("en")
    shell = Shell(settings=Settings())
    now = datetime.now()
    shell.apply_snapshot(Snapshot(
        user_name="Alice",
        assignments=[Assignment(id=1, course_id=1, course_name="Linear Algebra",
                                title="Problem set 4", due_at=now + timedelta(days=1),
                                html_url="https://x/1", submitted=False,
                                graded=False, submission_types=["online_upload"])],
    ))
    cjk = re.compile(r"[\u4e00-\u9fff]")
    leftovers = set()
    for key in ("today", "courses", "assign", "messages", "plugins", "settings"):
        shell.open_page(key)
        app.processEvents()
        page = shell._pages[key]
        for widget in list(page.findChildren(QLabel)) + list(page.findChildren(QAbstractButton)):
            text = widget.text()
            if text and cjk.search(text):
                leftovers.add(text)
    shell.deleteLater()
    assert leftovers == set(), leftovers


# ---------------------------------------------------------------------------
# 文件处理页：整页 + 弹出层都不许留中文
# ---------------------------------------------------------------------------
CJK = re.compile(r"[\u4e00-\u9fff]")


def _spy_boxes(monkeypatch):
    """把 QMessageBox.exec 换成「记一笔就走」，顺手拿到标题、正文与按钮。

    确认框是这一页唯一不可撤销动作的关口，光测页面本体不够——它们都是临时
    造出来的，控件树抓不到。
    """
    from PySide6.QtWidgets import QMessageBox

    seen: list[str] = []

    def fake(self):
        seen.append(self.windowTitle())
        seen.append(self.text())
        seen.extend(button.text() for button in self.buttons())
        checkbox = self.checkBox()
        if checkbox is not None:
            seen.append(checkbox.text())
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake)
    return seen


def _all_texts(root):
    from PySide6.QtWidgets import (
        QAbstractButton, QComboBox, QLabel, QLineEdit, QMenu,
    )

    out: list[str] = []
    for widget in [root] + list(root.findChildren(object)):
        if getattr(widget, "isWindow", None) and widget.isWindow():
            out.append(widget.windowTitle())
        if isinstance(widget, (QLabel, QAbstractButton)):
            out += [widget.text(), widget.toolTip()]
        elif isinstance(widget, QLineEdit):
            out += [widget.placeholderText(), widget.toolTip()]
        elif isinstance(widget, QComboBox):
            out += [widget.itemText(i) for i in range(widget.count())]
        elif isinstance(widget, QMenu):
            out += [action.text() for action in widget.actions()]
    return [text for text in out if text]


def _chinese(texts) -> set[str]:
    return {text for text in texts if CJK.search(text)}


def test_file_tools_page_is_english_all_the_way_down(tmp_path, monkeypatch, app):
    """页面、步骤菜单、每个编辑对话框、每个确认框——英文模式下一个汉字都不许剩。"""
    from pathlib import Path as _Path

    from PySide6.QtWidgets import QMenu

    from wsdock import paths as app_paths, vault
    from wsdock.convert.model import STEP_LABELS, Step
    from wsdock.settings import Settings
    from wsdock.ui.pages.convert import (
        ConvertPage, _StepDialog, available_steps, kinds_of, templates_for,
    )

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    boxes = _spy_boxes(monkeypatch)
    i18n.set_language("en")

    page = ConvertPage(settings=Settings())
    try:
        # 七类文件都放进来：菜单才会把全部步骤与预设都列出来
        work = tmp_path / "src"
        work.mkdir()
        for name in ("a.jpg", "b.png", "c.pdf", "d.docx", "e.txt", "f.mp3",
                     "g.tex", "h.zip", "i.xyz"):
            (work / name).write_bytes(b"x")
        page._files = [work / name for name in
                       ("a.jpg", "b.png", "c.pdf", "d.docx", "e.txt", "f.mp3",
                        "g.tex", "h.zip", "i.xyz")]
        page._render_files()

        leftovers = _chinese(_all_texts(page))

        # 步骤菜单
        kinds = kinds_of(page._files)
        menu = QMenu(page)
        for item in templates_for(kinds, len(page._files)):
            menu.addAction(item.name)
        for title, steps in available_steps(kinds, len(page._files)):
            menu.addSection(title)
            for kind in steps:
                menu.addAction(STEP_LABELS[kind])
        localize_widget(menu)
        leftovers |= _chinese(_all_texts(menu))

        # 每种步骤的编辑对话框
        for kind in STEP_LABELS:
            dialog = _StepDialog(page, kind=kind)
            leftovers |= _chinese(_all_texts(dialog))
            dialog.deleteLater()

        # 带步骤时才会出现的几个确认框
        page._steps = [Step("rename", {"prefix": "p_"}), Step("delete")]
        page._render_steps()
        page._on_start()                     # 有写操作 → 确认改动原文件
        page._clear_steps()                  # 清空步骤
        page._apply_template("sort-by-ext")  # 有步骤 → 替换现有步骤
        page._confirm_forget(2)              # 删除记录
        dialog = _StepDialog(page, kind="delete")
        dialog._confirm()                    # 删除类步骤的二次确认
        dialog.deleteLater()

        page._render_files()
        localize_widget(page)
        leftovers |= _chinese(_all_texts(page))
        leftovers |= _chinese(boxes)
        assert leftovers == set(), leftovers
    finally:
        page._worker = None
        page.shutdown()
        page.deleteLater()


def test_no_chinese_string_in_the_page_source_goes_untranslated():
    """源码里每个中文字面量都得翻得出来——加新文案时忘了补表，这条先红。

    只扫界面文件（`pages/convert.py`）。`convert/model.py` 里的步骤名、模板名、
    摘要由上面那条整页用例覆盖：菜单和对话框会把它们全渲染一遍。
    日志里的文字不算——用户看不到，翻了也没用。
    """
    import ast

    from PySide6.QtCore import QCoreApplication

    from wsdock.ui.localize import translate

    QCoreApplication.instance() or QCoreApplication([])
    path = Path(__file__).resolve().parent.parent / "wsdock/ui/pages/convert.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parent = {child: node for node in ast.walk(tree)
              for child in ast.iter_child_nodes(node)}

    def is_docstring(node) -> bool:
        holder = parent.get(node)
        while holder is not None and not isinstance(
                holder, (ast.Module, ast.ClassDef, ast.FunctionDef)):
            holder = parent.get(holder)
        body = getattr(holder, "body", [])
        return bool(body) and body[0] is parent.get(node)

    def in_log_call(node) -> bool:
        holder = parent.get(node)
        while holder is not None and not isinstance(holder, ast.Call):
            holder = parent.get(holder)
        func = getattr(holder, "func", None)
        return getattr(func, "attr", "") in (
            "debug", "info", "warning", "error", "exception")

    spec = re.compile(r"%[-+ #0]*[\d.]*[sdifrxXeEgG]")
    sample = {"s": "1", "d": "1", "i": "1", "f": "1.0", "r": "1", "x": "1",
              "X": "1", "e": "1.0", "E": "1.0", "g": "1.0", "G": "1.0"}

    def filled(template: str) -> str:
        """把 %d / %s 换成样本值：字面量本身带格式符，翻的是填好之后的句子。"""
        return spec.sub(lambda m: sample[m.group(0)[-1]],
                        template.replace("%%", "%"))

    i18n.set_language("en")
    missed = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if not CJK.search(node.value) or is_docstring(node) or in_log_call(node):
            continue
        if CJK.search(translate(filled(node.value))):
            missed.append(node.value)
    assert missed == [], missed


def test_switching_back_to_chinese_restores_the_page(tmp_path, monkeypatch):
    """英文再切回中文，文案要跟刚打开时一模一样。

    英文层靠「记下第一次看到的原文」来还原。页面在中文模式下也会重绘（加文件、
    拖步骤），如果那些重绘顺手把英文写死进去，切回来就再也回不去了。
    """
    from wsdock import paths as app_paths, vault
    from wsdock.convert.model import Step
    from wsdock.settings import Settings
    from wsdock.ui.pages.convert import ConvertPage

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    i18n.set_language("zh")

    page = ConvertPage(settings=Settings())
    try:
        (tmp_path / "a.jpg").write_bytes(b"x")
        page._files = [tmp_path / "a.jpg"]
        page._steps = [Step("rename", {"prefix": "p_"}), Step("delete")]
        page._render_files()
        page._render_steps()
        page._status_line("已撤销 2 次执行（5 项改动）")
        localize_widget(page)

        def snapshot():
            return sorted(text for text in _all_texts(page)
                          if text and not text.startswith("· "))

        before = snapshot()
        assert _chinese(before), "中文模式下本来就应该有中文"

        i18n.set_language("en")
        localize_widget(page)
        assert _chinese(_all_texts(page)) == set()

        i18n.set_language("zh")
        localize_widget(page)
        assert snapshot() == before
    finally:
        page._worker = None
        page.shutdown()
        page.deleteLater()


def test_exported_report_follows_the_interface_language(tmp_path, monkeypatch):
    """导出的报告也要跟着语言走：CSV 表头、动作名、状态、逐条说明都不许留中文。"""
    import csv

    from wsdock import paths as app_paths, vault
    from wsdock.convert import Step, execute, export
    from wsdock.convert import model as cvt_model

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    i18n.set_language("en")

    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    (root / "b.jpg").write_bytes(b"not an image")
    # 改名成功 + 图片跳过（不是图片格式）+ 移动时「已经在目标目录里」
    run = execute([root / "a.txt", root / "b.jpg"],
                  [Step("rename", {"prefix": "p_"}), Step("image")],
                  out_dir=tmp_path / "out")
    assert run.results

    path = export(run.results, tmp_path / "r.csv", translate=translate)
    rows = list(csv.reader(path.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0] == ["Index", "Source", "Action", "Status", "Detail",
                       "Output"]
    assert _chinese(cell for row in rows for cell in row) == set()
    assert {row[3] for row in rows[1:]} <= {"Done", "Failed", "Skipped"}


def test_report_detail_strings_are_translated():
    """报告里那一列「说明」是执行层写死的句子，加新的也要能翻。

    只扫会进报告的位置：`_ok` / `_skip` / `_fail` 的第三个参数。info/warning
    之类的日志不在其中。
    """
    import ast

    from PySide6.QtCore import QCoreApplication

    from wsdock.ui.localize import translate

    QCoreApplication.instance() or QCoreApplication([])
    i18n.set_language("en")
    base = Path(__file__).resolve().parent.parent / "wsdock/convert"
    files = sorted(base.glob("*.py")) + [base / "executor.py"]

    spec = re.compile(r"%[-+ #0]*[\d.]*[sdifrxXeEgG]")
    sample = {"s": "1", "d": "1", "i": "1", "f": "1.0", "r": "1", "x": "1",
              "X": "1", "e": "1.0", "E": "1.0", "g": "1.0", "G": "1.0"}

    def filled(template: str) -> str:
        return spec.sub(lambda m: sample[m.group(0)[-1]],
                        template.replace("%%", "%"))

    missed = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
            if name not in ("_ok", "_skip", "_fail") or len(node.args) < 3:
                continue
            arg = node.args[2]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                text = arg.value
            elif (isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Mod)
                    and isinstance(arg.left, ast.Constant)
                    and isinstance(arg.left.value, str)):
                text = arg.left.value
            else:
                continue
            if CJK.search(filled(text)) and CJK.search(translate(filled(text))):
                missed.append("%s: %s" % (path.name, text))
    assert missed == [], missed
