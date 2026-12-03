"""生成 README 截图：全部使用虚构数据，不读取本机账号/课程/作业。

用法：python scripts/make_readme_shots.py
输出：assets/screenshot*.png（中/英各三张）
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from wsdock import i18n, paths, vault  # noqa: E402
from wsdock.models import (Assignment, AssignmentDetail, Attachment,  # noqa: E402
                           CourseGrade, Lesson, Notice, Snapshot)
from wsdock.settings import Settings  # noqa: E402
from wsdock.ui import theme  # noqa: E402
from wsdock.ui.shell import Shell  # noqa: E402

OUT = PROJECT / "assets"


def _snapshot(lang: str) -> tuple[Snapshot, Assignment]:  # noqa: C901
    zh = lang == "zh"
    now = datetime.now().replace(second=0, microsecond=0)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0)
    names = {
        "math": "高等数学" if zh else "Calculus",
        "physics": "大学物理" if zh else "Physics",
        "code": "程序设计" if zh else "Programming",
        "english": "大学英语" if zh else "English",
        "lab": "物理实验" if zh else "Physics Lab",
        "talk": "通识讲座" if zh else "Open Lecture",
    }
    week = [
        Lesson(title=names["math"], start=monday + timedelta(days=0, hours=8),
               end=monday + timedelta(days=0, hours=9, minutes=35), location="E1-101"),
        Lesson(title=names["physics"], start=monday + timedelta(days=0, hours=10, minutes=40),
               end=monday + timedelta(days=0, hours=12, minutes=15), location="E2-203"),
        Lesson(title=names["code"], start=monday + timedelta(days=1, hours=9, minutes=50),
               end=monday + timedelta(days=1, hours=12, minutes=15), location="H3-305"),
        Lesson(title=names["math"], start=monday + timedelta(days=2, hours=8),
               end=monday + timedelta(days=2, hours=9, minutes=35), location="E1-101"),
        Lesson(title=names["lab"], start=monday + timedelta(days=2, hours=13, minutes=30),
               end=monday + timedelta(days=2, hours=15, minutes=55), location="H6-403"),
        Lesson(title=names["english"], start=monday + timedelta(days=3, hours=10, minutes=40),
               end=monday + timedelta(days=3, hours=12, minutes=15), location="E3-210"),
        Lesson(title=names["talk"], start=monday + timedelta(days=3, hours=18, minutes=30),
               end=monday + timedelta(days=3, hours=20, minutes=5), location="H1-101"),
        Lesson(title=names["code"], start=monday + timedelta(days=4, hours=9, minutes=50),
               end=monday + timedelta(days=4, hours=12, minutes=15), location="H3-305"),
    ]
    today = [lesson for lesson in week if lesson.start and lesson.start.date() == now.date()]
    tomorrow = [lesson for lesson in week if lesson.start and lesson.start.date() == now.date() + timedelta(days=1)]

    def due(days: int, hour: int = 21) -> datetime:
        return (now + timedelta(days=days)).replace(hour=hour, minute=0)

    assignments = [
        Assignment(id=101, course_id=1, course_name=names["math"],
                   title="习题 5" if zh else "Problem Set 5", due_at=due(1),
                   html_url="", submitted=False, graded=False,
                   submission_types=["online_upload"]),
        Assignment(id=102, course_id=2, course_name=names["physics"],
                   title="实验报告 4" if zh else "Lab Report 4", due_at=due(3, 23),
                   html_url="", submitted=False, graded=False,
                   submission_types=["online_upload"]),
        Assignment(id=103, course_id=4, course_name=names["english"],
                   title="读书报告" if zh else "Reading Response", due_at=due(5, 23),
                   html_url="", submitted=False, graded=False,
                   submission_types=["online_upload"]),
        Assignment(id=104, course_id=3, course_name=names["code"],
                   title="课程项目" if zh else "Course Project", due_at=due(10),
                   html_url="", submitted=False, graded=False,
                   submission_types=["online_upload"]),
        Assignment(id=105, course_id=1, course_name=names["math"],
                   title="习题 4" if zh else "Problem Set 4", due_at=due(-2),
                   html_url="", submitted=True, graded=False,
                   submission_types=["online_upload"]),
    ]
    notices = [
        Notice(uid="demo-1", title="关于调课的通知" if zh else "Room change notice",
               posted_at=now - timedelta(hours=2), source="ams",
               url="https://example.org/notice/1"),
        Notice(uid="demo-2", title="实验报告模板已发布" if zh else "Lab template published",
               posted_at=now - timedelta(hours=6), source="canvas",
               course=names["physics"], url=""),
    ]
    grades = [
        CourseGrade(course_id=1, name=names["math"], current=92.5),
        CourseGrade(course_id=2, name=names["physics"], current=88.0),
        CourseGrade(course_id=3, name=names["code"], current=95.0),
    ]
    snap = Snapshot(assignments=assignments, lessons=lessons_today(today),
                    lessons_week=week, lessons_tomorrow=tomorrow, notices=notices,
                    grades=grades, user_name="演示同学" if zh else "Demo Student",
                    canvas_ok=True, ams_ok=True)
    return snap, assignments[1]


def lessons_today(items):
    return list(items)


def _detail(assignment: Assignment, lang: str) -> AssignmentDetail:
    zh = lang == "zh"
    return AssignmentDetail(
        assignment=assignment,
        description=("记录实验步骤与误差来源，附上原始数据表。\n\n"
                     "报告中请写清：测量方法、误差分析、结论。") if zh else
                    ("Record the procedure and sources of error; attach the raw data.\n\n"
                     "Cover method, error analysis and conclusion."),
        attachments=[
            Attachment(id=1, name=("实验数据.xlsx" if zh else "lab-data.xlsx"),
                       size=24_000, url="https://example.org/f/1"),
            Attachment(id=2, name=("报告模板.pdf" if zh else "report-template.pdf"),
                       size=310_000, url="https://example.org/f/2"),
        ],
        course_files=[],
    )


def _shot(shell: Shell, path: Path, app: QApplication) -> None:
    app.processEvents()
    shell.grab().save(str(path))
    print("saved", path.name, shell.size().width(), shell.size().height())


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="vesper-shots-"))
    paths.data_dir = lambda: tmp          # 不读真实设置/已读/插件状态
    vault.reset_cache()

    app = QApplication(sys.argv)
    OUT.mkdir(exist_ok=True)
    for lang, suffix in (("zh", ""), ("en", "-en")):
        i18n.set_language(lang)
        theme.install_qss_hook()
        theme.apply_mode("dark")
        theme.apply_palette(app)
        settings = Settings(language=lang, theme_mode="dark")
        shell = Shell(settings=settings)
        shell.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        shell.resize(1160, 760)
        shell.show()
        app.processEvents()

        snap, focus = _snapshot(lang)
        shell.apply_snapshot(snap)
        app.processEvents()

        shell.open_page("today")
        _shot(shell, OUT / ("screenshot%s.png" % suffix), app)

        shell.open_page("courses")
        _shot(shell, OUT / ("screenshot-courses%s.png" % suffix), app)

        shell.open_page("assign")
        shell.assignments.select(focus)
        shell.assignments.show_detail(_detail(focus, lang))
        _shot(shell, OUT / ("screenshot-homework%s.png" % suffix), app)

        shell.close()
        shell.deleteLater()
        app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
