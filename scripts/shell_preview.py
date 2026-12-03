"""开发用：把主窗口离屏渲染成一张 PNG，方便不开桌面看版式。

只用假数据，不读真实快照、不碰数据目录。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Windows 上 offscreen 平台没有字体库，中文会全变方框；只有没显示器的机器才用离屏。
if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from wsdock.models import (Assignment, CourseGrade, GradeItem, Lesson,  # noqa: E402
                           Notice, Snapshot)
from wsdock.ui import theme  # noqa: E402
from wsdock.ui.shell import Shell  # noqa: E402


def demo_snapshot() -> Snapshot:
    now = datetime.now()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def lesson(hour: int, minute: int, title: str, room: str, teacher: str) -> Lesson:
        start = day + timedelta(hours=hour, minutes=minute)
        return Lesson(title=title, start=start, end=start + timedelta(minutes=90),
                      location=room, teacher=teacher)

    today = [
        lesson(8, 0, "高等数学（下）", "E1-101", "王老师"),
        lesson(10, 0, "计算导论", "E2-305", "陈老师"),
        lesson(13, 30, "现代物理实验", "E3-201", "李老师"),
    ]
    week = today + [
        lesson(9, 50, "线性代数", "E1-203", "赵老师"),
        lesson(15, 0, "写作与沟通", "H2-110", "周老师"),
    ]

    assignments = [
        Assignment(id=1, course_id=11, course_name="现代物理实验",
                   title="实验报告 4 · 磁滞回线",
                   due_at=day + timedelta(hours=23, minutes=59), html_url="https://canvas.example/a1",
                   submitted=False, graded=False, submission_types=["online_upload"]),
        Assignment(id=2, course_id=12, course_name="计算导论",
                   title="第 5 次编程作业",
                   due_at=day + timedelta(days=3, hours=23, minutes=59),
                   html_url="https://canvas.example/a2", submitted=False, graded=False,
                   submission_types=["online_upload"]),
        Assignment(id=3, course_id=13, course_name="高等数学（下）",
                   title="期中订正", due_at=day + timedelta(days=5),
                   html_url="https://canvas.example/a3", submitted=False, graded=False,
                   submission_types=["online_text_entry"]),
        Assignment(id=4, course_id=12, course_name="计算导论",
                   title="第 4 次编程作业", due_at=day - timedelta(days=2),
                   html_url="https://canvas.example/a4", submitted=True, graded=True,
                   score=92, points_possible=100, submission_types=["online_upload"]),
    ]

    notices = [
        Notice(uid="n1", title="关于 12 月调课与补课安排的通知",
               posted_at=now - timedelta(hours=6), source="ams", url="https://ams.example/1"),
        Notice(uid="n2", title="实验报告 4 已发布，今晚 23:59 截止",
               posted_at=now - timedelta(days=2), source="canvas", course="现代物理实验",
               url="https://canvas.example/n2"),
        Notice(uid="n3", title="冬季学期选课预通知",
               posted_at=now - timedelta(days=5), source="ams", url="https://ams.example/3"),
    ]

    grades = [
        CourseGrade(course_id=11, name="现代物理实验", current=88.5),
        CourseGrade(course_id=12, name="计算导论", current=92.0,
                    items=[GradeItem("第 4 次编程", 92, 100)]),
        CourseGrade(course_id=13, name="高等数学（下）", current=85.0),
    ]
    return Snapshot(assignments=assignments, lessons=today, lessons_week=week,
                    grades=grades, notices=notices, updated_at=now,
                    canvas_ok=True, ams_ok=True, user_name="李同学")


def main() -> int:
    app = QApplication(sys.argv[:1])
    theme.install_qss_hook()
    theme.apply_mode(os.environ.get("SHELL_PREVIEW_THEME", "dark"))
    theme.apply_palette(app)

    window = Shell()
    window.apply_snapshot(demo_snapshot())
    window.resize(1160, 760)
    if os.environ.get("SHELL_PREVIEW_SHOW") != "1":
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.show()
    app.processEvents()

    page = os.environ.get("SHELL_PREVIEW_PAGE", "today")
    window.open_page(page)
    if os.environ.get("SHELL_PREVIEW_QUERY"):
        window.today.search.setText(os.environ["SHELL_PREVIEW_QUERY"])
    app.processEvents()

    if os.environ.get("SHELL_PREVIEW_SHOW") == "1":
        ms = int(os.environ.get("SHELL_PREVIEW_SHOW_MS", "0") or 0)
        if ms:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(ms, app.quit)
        return app.exec()

    suffix = os.environ.get("SHELL_PREVIEW_SUFFIX", "")
    out = ROOT / "build" / ("shell-%s%s.png" % (page, suffix))
    out.parent.mkdir(parents=True, exist_ok=True)
    window.grab().save(str(out))
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
