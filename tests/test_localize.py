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


def test_item_counts_pick_singular_for_one():
    """英语的单复数：知识库分组标题曾写成「Chemistry 1 items」。"""
    i18n.set_language("en")
    assert translate("1 项") == "1 item"
    assert translate("共 1 项") == "1 item"
    assert translate("共 15 项") == "15 items"
    assert translate("1 个") == "1 item"
    assert translate("1 个页面") == "1 page"
    # 课表副标题是两组数，各自决定单复数
    assert translate("本周 1 项 · 今天 1 项") == "1 item this week · 1 today"
    assert translate("本周 3 项 · 今天 1 项") == "3 items this week · 1 today"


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
    leftovers = set()
    for key in ("today", "courses", "assign", "messages", "plugins", "settings"):
        shell.open_page(key)
        app.processEvents()
        # 文字、悬停提示、下拉项、占位符、菜单项一起扫：1.3.0 只看了
        # QLabel 与按钮，恰好漏掉「打开本周课表」这种 tooltip。
        leftovers |= _chinese(_all_texts(shell._pages[key]))
    leftovers |= _chinese(_all_texts(shell))
    shell.deleteLater()
    assert leftovers == set(), leftovers


def test_plugin_host_page_and_tour_are_english(app):
    """Drawer 插件页：标题、分组、详情、下载卡和引导都不许留中文。

    页面是数据回来后才搭的，控件树翻译跑不到这批控件；漏一条就会在英文
    界面里看到「共 15 项」或中文的引导正文。
    """
    from wsdock.settings import Settings
    from wsdock.ui.shell import PluginHostPage
    from wsdock.ui.coach import Coach

    class Registry:
        class Manifest:
            id = "westlake.drawer"

            class permissions:
                network = ("drawer.westlakehive.com", "github.com")
                auth = ()

        def views(self):
            return [{"plugin": "westlake.drawer", "id": "catalog"}]

        def manifests(self):
            return [self.Manifest()]

        def is_enabled(self, *args, **kwargs):
            return True

    i18n.set_language("en")
    settings = Settings()
    settings.plugin_tour_seen = True
    page = PluginHostPage(registry=Registry(), settings=settings)
    payload = {
        "subtitle": "共 2 项",
        "search": "搜索课程、笔记或作者…",
        "facets": [
            {"id": "kind", "label": "类型",
             "options": [{"value": "notes", "label": "笔记"}]},
            {"id": "subject", "label": "学科",
             "options": [{"value": "math", "label": "数学"}]},
            {"id": "course", "label": "所属课程", "depends": ["subject"],
             "options": [{"value": "calculus", "label": "Calculus"}]},
        ],
        "items": [{
            "title": "Calculus",
            "subtitle": "2025 Fall · qwerasdasd1",
            "note": "笔记 · 1 PDF",
            "facets": {"kind": "notes", "subject": "math",
                       "course": "calculus"},
            "detail": {
                "description": "Single-variable and multivariable calculus.",
                "fields": [["学科", "数学"], ["所属课程", "Calculus"],
                           ["学期", "2025 Fall"], ["作者", "qwerasdasd1"],
                           ["仓库", "qwerasdasd1/Calculus-notes"]],
                "links": [{"label": "在 GitHub 打开",
                           "url": "https://github.com/qwerasdasd1/Calculus-notes"}],
                "notice": "作者、README 等仍在后台读取；稍后点「刷新」查看。",
                "tabs": [{"label": "概览", "markdown": "（没有概览）"}],
                "downloads": [{
                    "label": "PDF v2026.12.05",
                    "url": "https://drawer.westlakehive.com/api/v1/pdfs/x",
                    "fallback": "https://github.com/qwerasdasd1/Calculus-notes/x.pdf",
                    "name": "Calculus - PDF.pdf",
                }],
            },
        }],
    }
    page._render_payload("westlake.drawer", "西湖 Drawer 知识库", payload)
    leftovers = _chinese(_all_texts(page))

    page._select(page._items[0], page._cards[id(page._items[0])])
    leftovers |= _chinese(_all_texts(page))

    coach = Coach(page, page._tour_steps())
    leftovers |= _chinese(_all_texts(coach))
    assert "Westlake Drawer Knowledge" in page.title.text()
    coach.deleteLater()
    page.deleteLater()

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
        ConvertPage, OP_BY_KIND, _DetailPage, _OpCatalog, available_steps,
        kinds_of, ops_catalog, templates_for,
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

        # 步骤弹层：卡片名、说明、覆盖数量、分类页签、提示气泡
        kinds = kinds_of(page._files)
        catalog = _OpCatalog(ops_catalog(kinds, len(page._files)), kinds,
                             len(page._files))
        leftovers |= _chinese(_all_texts(catalog))
        catalog.deleteLater()

        # 旧的分组写法仍在被规则层使用，一并检查
        menu = QMenu(page)
        for title, steps in available_steps(kinds, len(page._files)):
            menu.addSection(title)
            for kind in steps:
                menu.addAction(STEP_LABELS[kind])
        localize_widget(menu)
        leftovers |= _chinese(_all_texts(menu))

        # 每种操作的配置页：基本参数 + 展开的高级选项
        for kind in STEP_LABELS:
            op = OP_BY_KIND.get(kind)
            if op is None:
                continue
            panel = _DetailPage(op, None, page._targets)
            if hasattr(panel, "_toggle"):
                panel._toggle.setChecked(True)      # 高级选项也要一起检查
            leftovers |= _chinese(_all_texts(panel))
            panel.deleteLater()

        # 带步骤时才会出现的几个确认框
        page._steps = [Step("rename", {"prefix": "p_"}), Step("delete")]
        page._render_steps()
        page._on_start()                     # 有写操作 → 确认改动原文件
        page._clear_steps()                  # 清空步骤
        page._apply_template("code-tidy")    # 有步骤 → 替换现有步骤
        page._confirm_forget(2)              # 删除记录
        page._add_step("dedup")              # 判重：直接入队，无参数
        page._clear_steps()

        page._render_files()
        localize_widget(page)
        leftovers |= _chinese(_all_texts(page))
        leftovers |= _chinese(boxes)
        assert leftovers == set(), leftovers
    finally:
        page._worker = None
        page.shutdown()
        page.deleteLater()


def test_every_ui_string_has_an_english_entry():
    """整个 `wsdock/` 与 `main.py` 里每个中文字面量都得翻得出来。

    以前只扫 `pages/convert.py`，所以主窗口的托盘、气泡、登录窗、插件中心
    漏了一大片；1.3.1 起改成全量扫，非界面模块（网络层、加密层）也算在内——
    它们的报错会原样出现在界面和对话框里。

    跳过三类：
    - `wsdock/timefmt.py`、`wsdock/skins.py`：自己按 `i18n.LANG` 分支，中文
      只给中文界面用，且都带着英文副本；
    - 日志与调试输出（`log.*` / `_log` / `print` / `_boot_mark`）；
    - 正则字面量（含 `[^` 或以 `^` 开头），它们不是文案。
    """
    import ast

    from PySide6.QtCore import QCoreApplication

    from wsdock.ui.localize import translate

    QCoreApplication.instance() or QCoreApplication([])
    root = Path(__file__).resolve().parent.parent
    skip_files = {"localize.py", "localize_convert.py", "i18n.py",
                  "timefmt.py", "skins.py"}
    paths = [root / "main.py"] + sorted((root / "wsdock").rglob("*.py"))
    paths = [path for path in paths
             if path.name not in skip_files and "__pycache__" not in path.parts]

    spec = re.compile(r"%[-+ #0]*[\d.]*[sdifrxXeEgG]")
    sample = {"s": "1", "d": "1", "i": "1", "f": "1.0", "r": "1", "x": "1",
              "X": "1", "e": "1.0", "E": "1.0", "g": "1.0", "G": "1.0"}

    def filled(template: str) -> str:
        return spec.sub(lambda m: sample[m.group(0)[-1]],
                        template.replace("%%", "%"))

    # 「西」是院徽上的那个字，属于图形而不是文案，中英文界面都画它。
    allowed = {"西"}

    def looks_like_regex(text: str) -> bool:
        return "[^" in text or text.startswith("^") or text.endswith("$")
    # `_finish(message)` 只把 message 写进日志，不显示给用户。
    log_funcs = ("debug", "info", "warning", "error", "exception",
                 "_log", "print", "_boot_mark", "trace", "_finish")

    i18n.set_language("en")
    missed: list[str] = []
    for path in paths:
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
            name = getattr(func, "attr", "") or getattr(func, "id", "")
            return name in log_funcs

        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant)
                    and isinstance(node.value, str)):
                continue
            text = node.value
            if not CJK.search(text) or is_docstring(node) or in_log_call(node):
                continue
            if looks_like_regex(text) or text in allowed:
                continue
            if CJK.search(translate(filled(text))):
                missed.append("%s:%d %s" % (path.name, node.lineno, text))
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


def _page_texts(page, lang: str) -> list[str]:
    """页面上的可见文字：标签、按钮、下拉项。"""
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel

    out = [w.text() for w in page.findChildren(QLabel)
           + page.findChildren(QAbstractButton) if w.text()]
    for combo in page.findChildren(QComboBox):
        out += [combo.itemText(i) for i in range(combo.count())]
    return sorted(out)


def test_settings_page_survives_a_language_round_trip(tmp_path, monkeypatch):
    """设置页在英文模式下建出来，切回中文要和「一开始就是中文」一模一样。

    这一页的下拉框与数字框在构造时填文字。英文模式下建出来的实例，切回中文后
    那些值会一直停在英文（构造时写进去的就是英文，没有中文原文可还原）。
    """
    from PySide6.QtWidgets import QApplication

    from wsdock import paths as app_paths, vault
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    theme.install_qss_hook()
    theme.apply_mode("dark")

    def build(lang: str):
        i18n.set_language(lang)
        vault.reset_cache()
        shell = Shell(settings=Settings())
        shell.resize(1080, 900)
        shell.show()
        QApplication.instance().processEvents()
        shell.open_page("settings")
        QApplication.instance().processEvents()
        return shell

    zh_shell = build("zh")
    baseline = _page_texts(zh_shell._pages["settings"], "zh")
    zh_shell.deleteLater()

    en_shell = build("en")
    page = en_shell._pages["settings"]
    assert _chinese(_page_texts(page, "en")) == set()

    i18n.set_language("zh")
    # 账号标题/登录键这类由 refresh() 按当前语言重设的文字（t() 键表），
    # 构造时写进去的就是英文、没有中文原文可还原——真机上的做法是换语言
    # 整窗重建（main._rebuild_shell），重建即重跑 refresh()。这里照搬。
    localize_widget(en_shell)
    page.refresh()
    QApplication.instance().processEvents()
    after = _page_texts(page, "zh")
    en_shell.deleteLater()

    assert [text for text in after if text not in baseline] == []


def test_history_toggle_stays_english_after_collapsing(tmp_path, monkeypatch, app):
    """折叠一次再展开，标题不能又变回中文。

    `_toggle_history` 是重新写一遍标题（写的是中文原文）；英文模式下不补翻一次，
    收起之后就会一直挂着「▸ 最近执行」。
    """
    from wsdock import convert as cvt, paths as app_paths, vault
    from wsdock.settings import Settings
    from wsdock.ui.pages.convert import ConvertPage

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    i18n.set_language("en")

    page = ConvertPage(settings=Settings())
    try:
        work = tmp_path / "src"
        work.mkdir()
        (work / "a.txt").write_text("x", encoding="utf-8")
        cvt.execute([work / "a.txt"], [cvt.Step("rename", {"prefix": "p_"})],
                    out_dir=page._out_dir())
        page._render_history()
        assert not page._history_toggle.isHidden()

        for expanded in (True, False, True, False):
            page._history_toggle.setChecked(expanded)
            page._toggle_history(expanded)
            app.processEvents()
            assert _chinese([page._history_toggle.text()]) == set(), expanded
        assert "Recent runs" in page._history_toggle.text()
        assert _chinese(_all_texts(page)) == set()
    finally:
        page._worker = None
        page.shutdown()
        page.deleteLater()


def test_switching_language_updates_the_whole_window(tmp_path, monkeypatch):
    """用设置页那个下拉真真切切切一遍：整窗（含文件处理页与设置页）都得跟着变。

    这条盯的是「切了之后没人重译」「行是按数据拼的、翻控件树管不到」「点了
    折叠按钮又把英文顶回中文」这一类问题——它们都不出现在首次构建的路径里。
    """
    from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel

    from wsdock import paths as app_paths, vault
    from wsdock.convert.model import Step
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")
    i18n.set_language("zh")

    shell = Shell(settings=Settings())
    page = shell.convert
    try:
        work = tmp_path / "src"
        work.mkdir()
        for name in ("a.jpg", "b.txt"):
            (work / name).write_bytes(b"x")
        page._files = [work / "a.jpg", work / "b.txt"]
        page._steps = [Step("rename", {"prefix": "p_"}), Step("move")]
        page._render_files()
        page._render_steps()
        shell.resize(1080, 760)
        shell.open_page("settings")
        app_localize(shell)

        def leftovers(root):
            out = set()
            for widget in root.findChildren(QLabel) + root.findChildren(QAbstractButton):
                if widget.text() and CJK.search(widget.text()):
                    out.add(widget.text())
            for combo in root.findChildren(QComboBox):
                for index in range(combo.count()):
                    if CJK.search(combo.itemText(index)):
                        out.add("combo: " + combo.itemText(index))
            return out

        settings_page = shell._pages["settings"]
        assert leftovers(settings_page)          # 中文界面本来就有中文

        # 1) 切到英文：设置页、文件处理页、整个窗口都不许再有汉字
        settings_page.language.setCurrentIndex(2)
        assert i18n.LANG == "en"
        assert leftovers(shell) == set(), leftovers(shell)

        # 2) 英文下点几下：折叠历史、勾一条记录——这些会就地改文案
        page._toggle_history(True)
        page._toggle_history(False)
        page._pick("run-1", True)
        assert page._history_toggle.text() == "▸ Recent runs"
        assert CJK.search(page._undo_many.text()) is None

        # 3) 切回中文：同一批文字要变回中文
        settings_page.language.setCurrentIndex(1)
        assert i18n.LANG == "zh"
        assert "▸ 最近执行" == page._history_toggle.text()
        assert leftovers(settings_page)           # 设置页回到中文
        assert leftovers(page)                    # 文件处理页也回到中文
    finally:
        shell.deleteLater()


def app_localize(root):
    from wsdock.ui.localize import localize_widget
    localize_widget(root)


def test_no_chinese_tooltips_anywhere_in_english_mode(tmp_path, monkeypatch, app):
    """整窗扫一遍提示气泡。

    提示文字不在第一轮的整页用例里（那条只看文字与下拉项），侧栏那个「安装」
    就是这么漏掉的：它走的是 `translate()`，可表里只有「安装 %s」没有「安装」。
    """
    from PySide6.QtWidgets import QAbstractButton, QLabel

    from wsdock import paths as app_paths, vault
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.shell import Shell

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")
    i18n.set_language("en")

    shell = Shell(settings=Settings())
    try:
        shell.resize(1080, 760)
        shell.show()
        app.processEvents()
        tips = set()
        for widget in shell.findChildren(QLabel) + shell.findChildren(QAbstractButton):
            if widget.toolTip():
                tips.add(widget.toolTip())
        assert tips
        assert _chinese(tips) == set(), _chinese(tips)
    finally:
        shell.deleteLater()


def test_skin_cards_follow_the_language(tmp_path, monkeypatch, app):
    """形象卡片的标题是画上去的（自绘 QFrame），英文层扫不到，得自己跟着语言走。

    以前 `SkinPicker.reload()` 只在构造时跑一次，把当时的语言写进了卡片；
    切到英文后标题仍是「图标球 / 晚星看板 / 院徽球」。
    """
    from wsdock import paths as app_paths, vault
    from wsdock.settings import Settings
    from wsdock.ui import theme
    from wsdock.ui.pages.settings import SettingsPage

    monkeypatch.setattr(app_paths, "data_dir", lambda: tmp_path / "data")
    vault.reset_cache()
    theme.install_qss_hook()
    theme.apply_mode("dark")

    i18n.set_language("zh")
    page = SettingsPage(Settings())
    try:
        labels = page.skin.labels()
        assert labels and _chinese([t for pair in labels for t in pair])
        assert _chinese([], ) == set()

        page.language.setCurrentIndex(2)          # English
        assert i18n.LANG == "en"
        app.processEvents()
        assert _chinese([t for pair in page.skin.labels() for t in pair]) == set()

        page.language.setCurrentIndex(1)          # 中文
        assert _chinese([t for pair in page.skin.labels() for t in pair])
    finally:
        page.deleteLater()


def test_timetable_weekday_names_follow_the_language(app):
    """周视图的星期名是画上去的，英文层扫不到，切语言要自己重算。"""
    from datetime import date

    from wsdock import timefmt
    from wsdock.ui.pages.courses import WeekView

    i18n.set_language("zh")
    view = WeekView()
    monday = date(2026, 12, 7)
    view.set_week(monday, monday, {day: [] for day in range(7)})
    assert view.day_labels[0][0] == timefmt.WEEKDAYS_ZH[0]

    i18n.set_language("en")
    view.refresh_language()
    assert [name for name, _ in view.day_labels] == timefmt.WEEKDAYS_EN
    # 日期那一列不受影响
    assert view.day_labels[0][1] == "12/7"
    view.deleteLater()


# ------------------------------------------------------------ 现场造的弹层
def test_on_demand_menu_is_translated_before_showing(app):
    """右键菜单是点那一下才 new 的，控件树扫描追不上，必须显示前自己翻。

    1.3.9 英文界面里右键自建日程，蹦出来的还是中文的「删除日程」。
    """
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    from wsdock.ui.localize import install_auto_localize

    i18n.set_language("en")
    install_auto_localize(app)

    menu = QMenu()
    action = menu.addAction("删除日程")
    menu.popup(QPoint(0, 0))
    app.processEvents()
    try:
        assert action.text() == "Delete event", action.text()
    finally:
        menu.close()
        menu.deleteLater()


def test_on_demand_menu_stays_chinese_in_chinese(app):
    """中文界面不能被「自动翻译」反过来改成英文。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    from wsdock.ui.localize import install_auto_localize

    i18n.set_language("zh")
    install_auto_localize(app)

    menu = QMenu()
    action = menu.addAction("删除日程")
    menu.popup(QPoint(0, 0))
    app.processEvents()
    try:
        assert action.text() == "删除日程"
    finally:
        menu.close()
        menu.deleteLater()
