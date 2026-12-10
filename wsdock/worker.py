"""Background polling thread: talks to Canvas and AMS, never blocks the UI."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import paths, security, session as session_store, sso
from .ams import AmsClient, AmsError
from .canvas import CanvasClient, CanvasError
from .models import Assignment, Snapshot
from .net import snapshot_cookies
from .settings import Settings
from .timefmt import to_local

log = logging.getLogger("wsdock.worker")


def notice_sort_key(notice):
    """公告排序：Canvas 是 aware UTC、AMS 是 naive 本地，先统一再比。"""
    return (notice.posted_at is not None, to_local(notice.posted_at) or datetime.min)


class Worker(QThread):
    snapshot = Signal(object)      # Snapshot
    busy = Signal(bool)
    submitted = Signal(object)     # {"ok": bool, "message": str, "assignment": Assignment|None}
    detail_ready = Signal(object)  # AssignmentDetail
    downloaded = Signal(object)    # {"ok": bool, "message": str}
    auth_expired = Signal(str)     # "canvas" | "ams"
    log = Signal(str)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._stop = False
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._job: tuple[Assignment, str] | None = None
        self._detail_job = None
        self._download_job = None

    # ---------------------------------------------------------------- public
    def reload(self, settings: Settings) -> None:
        with self._lock:
            self._settings = settings
        self.kick()

    def kick(self) -> None:
        self._wake.set()

    def request_submit(self, assignment: Assignment, files) -> None:
        if isinstance(files, (str, Path)):
            files = [files]
        with self._lock:
            self._job = (assignment, list(files))
        self._wake.set()

    def request_detail(self, assignment: Assignment) -> None:
        with self._lock:
            self._detail_job = assignment
        self._wake.set()

    def request_download(self, attachment, target=None) -> None:
        with self._lock:
            self._download_job = (attachment, target)
        self._wake.set()

    def stop(self, timeout_ms: int = 8000) -> bool:
        """协作式停止；超时也不 terminate。

        强杀 Python 线程可能正好卡在写 cookie / AES 加密 / 持有锁的瞬间，
        留下半个文件反而更危险。所有网络请求都有超时，等它自己结束；
        真等不及就保留引用、让进程退出时由系统回收。
        """
        self._stop = True
        self._wake.set()
        if self.wait(timeout_ms):
            return True
        log.warning("工作线程 %d ms 内未结束；不强制终止，等进程退出", timeout_ms)
        return False

    # ------------------------------------------------------------------ loop
    def run(self) -> None:  # noqa: C901 - simple state machine
        while not self._stop:
            # 先清唤醒再读任务：生产者如果在「读完任务」和「清唤醒」之间 set()，
            # 旧顺序会把这次唤醒吞掉，任务要等下一个轮询周期（审查 高-1）。
            self._wake.clear()
            with self._lock:
                job = self._job
                detail_job = self._detail_job
                download_job = self._download_job
                self._job = None
                self._detail_job = None
                self._download_job = None
                settings = self._settings
            if job is not None:
                try:
                    self._do_submit(*job, settings)
                except Exception:                 # 任何意外都不能把工作线程打死
                    log.exception("提交任务异常")
                    self.submitted.emit({"ok": False,
                                         "message": "提交时出错，详情见日志",
                                         "assignment": job[0]})
                continue
            if detail_job is not None:
                self._do_detail(detail_job, settings)
                continue
            if download_job is not None:
                self._do_download(download_job, settings)
                continue

            self.busy.emit(True)
            _t0 = time.time()
            try:
                snap = self._collect(settings)
                logging.getLogger("wsdock.perf").info(
                    "数据刷新 %.0f ms", (time.time() - _t0) * 1000)
                self.snapshot.emit(snap)
            except Exception as exc:            # never let the thread die
                log.exception("刷新异常")
                self.log.emit(f"刷新异常：{exc}")
            finally:
                self.busy.emit(False)

            interval = max(1, int(settings.poll_minutes)) * 60
            self._wake.wait(timeout=interval)

    # --------------------------------------------------------------- helpers
    def _collect(self, settings: Settings) -> Snapshot:
        """Canvas 与 AMS 互不依赖，两路并行拉；最后合并成一个快照。

        以前是串行，刷新耗时 = 两者之和（审计 O5）。cookie 快照的写回放在
        两路都结束后再做：cookies.bin 是读-改-写，两个线程同时写会互相覆盖，
        登录态会莫名其妙丢一半。
        """
        snap = Snapshot(updated_at=datetime.now())
        with ThreadPoolExecutor(max_workers=2) as pool:
            canvas_job = pool.submit(self._collect_canvas, settings)
            ams_job = pool.submit(self._collect_ams, settings)
            try:
                canvas = canvas_job.result()
            except Exception as exc:        # 一路挂了不能把另一路也丢掉
                canvas = {"assignments": [], "ok": False,
                          "error": f"意外错误：{exc}", "user_name": "",
                          "grades": [], "notices": [], "client": None}
                self.log.emit(f"Canvas: {exc}")
            try:
                ams = ams_job.result()
            except Exception as exc:
                ams = {"week": None, "ok": False, "error": f"意外错误：{exc}",
                       "notices": [], "client": None}
                self.log.emit(f"AMS: {exc}")

        # 只在这次真的拉成功时写回：失败时服务端常常已经把 SESSION 清掉，
        # 把那个残缺的 jar 存回去，会覆盖掉登录窗刚换到的新会话（「刚登录
        # 又断了」）。成功的请求才会轮换 cookie，够用。
        if canvas.get("client") is not None and canvas.get("ok"):
            self._persist_canvas(canvas["client"])
        if ams.get("client") is not None and ams.get("ok"):
            self._persist_ams(ams["client"])

        snap.assignments = canvas["assignments"]
        snap.canvas_ok = canvas["ok"]
        snap.canvas_error = canvas["error"]
        snap.canvas_partial = canvas.get("canvas_partial") or []
        snap.user_name = canvas["user_name"]
        snap.grades = canvas["grades"]

        week = ams["week"]
        if week is not None:
            today = datetime.now().date()
            tomorrow = today + timedelta(days=1)
            snap.lessons_week = week
            snap.lessons = [l for l in week if l.start and l.start.date() == today]
            snap.lessons_tomorrow = [l for l in week if l.start and l.start.date() == tomorrow]
        snap.ams_ok = ams["ok"]
        snap.ams_error = ams["error"]
        snap.lessons_ahead = ams.get("ahead") or []

        snap.notices = canvas["notices"] + ams["notices"]
        snap.notices.sort(key=notice_sort_key, reverse=True)
        return snap

    def _collect_canvas(self, settings: Settings) -> dict:
        result = {"assignments": [], "ok": False, "error": "",
                  "user_name": "", "grades": [], "notices": [], "client": None}
        cookies = session_store.load_cookies()
        canvas_token = security.load_secret(paths.canvas_token_file())
        if not (cookies or canvas_token):
            result["error"] = "尚未设置 Canvas 访问令牌"
            return result
        try:
            client = CanvasClient(
                settings.canvas_url,
                token="" if cookies else canvas_token,
                cookies=cookies or None,
            )
            result["client"] = client
            result["assignments"] = client.assignments()
            result["ok"] = True
            # assignments() 只在全部课程都失败时才抛异常；部分失败会带着
            # 成功的数据回来——不在这里消费 last_errors，用户就会看着
            # 正常的界面错过另一门课的作业（code review P1）。
            partial = list(getattr(client, "last_errors", []) or [])
            result["canvas_partial"] = partial
            if partial:
                self.log.emit("作业: %d 门课程未加载" % len(partial))
                for item in partial:
                    self.log.emit("  %s" % item)
            result["user_name"] = client.self_name()
            try:
                result["grades"] = client.grades()
            except CanvasError as exc:
                self.log.emit(f"成绩: {exc}")
            try:
                result["notices"] = client.announcements()
            except CanvasError as exc:
                self.log.emit(f"公告: {exc}")
        except CanvasError as exc:
            result["error"] = str(exc)
            if "登录已失效" in str(exc):
                self.auth_expired.emit("canvas")
            self.log.emit(f"Canvas: {exc}")
        except Exception as exc:
            result["error"] = f"意外错误：{exc}"
            self.log.emit(f"Canvas: {exc}")
        return result

    def _collect_ams(self, settings: Settings) -> dict:
        result = {"week": None, "ok": False, "error": "", "notices": [],
                  "client": None, "ahead": []}
        ams_cookies = session_store.load_ams_cookies()
        renewed = False
        if not ams_cookies:
            # 盘上没有 AMS 会话，但 IAM 通常还在：先走一次纯 HTTP 的静默续期
            # （AMS /sso/login 的 CAS 换票），成功就不必打扰用户。
            fresh = sso.renew_ams()
            if not fresh:
                result["error"] = "尚未登录 AMS"
                return result
            session_store.save_ams_cookies(fresh)
            ams_cookies = fresh
            renewed = True
            self.log.emit("AMS: 会话已自动续期")

        week = None
        err = ""
        ams = None
        for attempt in (1, 2):              # 偶发失败重试一次，别整页清空
            try:
                ams = AmsClient(settings.ams_url, cookies=ams_cookies)
                week = ams.week()
                err = ""                 # 重试成功：别把上一轮的错留在结果里
                break
            except AmsError as exc:
                err = str(exc)
                if "登录已失效" in err:
                    # 先别急着喊「请重新登录」：AMS 的 SESSION 是会话级 cookie，
                    # 闲置一会儿就会被服务端回收，而 IAM 的 usk 通常还在。用
                    # /sso/login 换一张票就能拿到新会话，用户完全无感。
                    if not renewed:
                        renewed = True
                        fresh = sso.renew_ams()
                        if fresh:
                            session_store.save_ams_cookies(fresh)
                            ams_cookies = fresh
                            self.log.emit("AMS: 登录已过期，已自动续期")
                            continue
                    self.auth_expired.emit("ams")
                    break
                if attempt == 1:
                    time.sleep(1.2)
            except Exception as exc:
                err = f"意外错误：{exc}"
                if attempt == 1:
                    time.sleep(1.2)

        if week is None and getattr(self, "_last_week", None):
            week = self._last_week           # 拉不到就沿用上一份，别让课表空掉
            self.log.emit(f"AMS: {err}（沿用上次课表）")
        if week is None:
            result["error"] = err or "尚未登录 AMS"
            return result

        self._last_week = week
        result["week"] = week
        result["ok"] = not err
        result["error"] = err
        if not err:
            self.log.emit("AMS: 课表已更新")
        if ams is not None and not err:
            # 会话已经失效时不要再拿它拉通知：多一次必然失败的请求，
            # 还会把「登录已失效」的日志刷两遍。
            result["client"] = ams
            try:
                result["notices"] = ams.notices()
            except AmsError as exc:
                self.log.emit(f"AMS 通知: {exc}")
            result["ahead"] = self._ahead_lessons(ams, week)
        return result

    def _ahead_lessons(self, client, week) -> list:
        """本周已经没有更晚的课时，再往后看一眼「下一节」。

        以前 Today 页只看到「今天」和「明天」：周五傍晚就只剩一句「课表里
        没有明天的安排」，而真正的下一节课在下周一。这里只在本周确实没有
        未开始的课时才多发一次请求，且结果缓存半小时——半小时里这个答案
        不会变，没必要每轮轮询都问一遍。
        """
        now = datetime.now()
        if any(l.end is None or l.end >= now for l in week):
            return []
        cached = getattr(self, "_ahead", None)
        if cached is not None:
            stamp, items = cached
            if (now - stamp).total_seconds() < 1800 and all(
                    l.start is None or l.start >= now for l in items):
                return items
        try:
            items = client.ahead()
        except AmsError as exc:
            # 「下一节」只是锦上添花：拉不到就留空，别把整轮刷新拖成失败。
            self.log.emit(f"AMS 下一节: {exc}")
            return []
        self._ahead = (now, items)
        return items

    def _client(self, settings: Settings):
        cookies = session_store.load_cookies()
        token = security.load_secret(paths.canvas_token_file())
        if not cookies and not token:
            return None
        return CanvasClient(settings.canvas_url, token="" if cookies else token,
                            cookies=cookies or None)

    @staticmethod
    def _persist_canvas(client) -> None:
        """把服务端刚轮换过的 cookie 写回加密快照。

        Canvas 的 `_csrf_token` / `log_session_id` 每次响应都可能更新；
        只靠登录时那一次快照，关掉程序再打开就会拿着旧的 CSRF 去提交。
        """
        try:
            records = snapshot_cookies(client.session.cookies,
                                       "canvas.westlake.edu.cn")
            records = [r for r in records if r.get("name") and r.get("value") is not None]
            if not records:
                return
            session_store.update_cookie_map("canvas.westlake.edu.cn", records)
            session_store.save_cookies({r["name"]: r["value"] for r in records})
        except Exception:
            # 这是登录态持久化的唯一路径；静默失败会导致「重开就掉登录」无从排查。
            log.warning("Canvas 会话写回失败", exc_info=True)

    @staticmethod
    def _persist_ams(client) -> None:
        try:
            records = snapshot_cookies(client.session.cookies, "ams.westlake.edu.cn")
            records = [r for r in records if r.get("name") and r.get("value") is not None]
            if not records:
                return
            session_store.update_cookie_map("ams.westlake.edu.cn", records)
            session_store.save_ams_cookies({r["name"]: r["value"] for r in records})
        except Exception:
            log.warning("AMS 会话写回失败", exc_info=True)

    def _do_detail(self, assignment: Assignment, settings: Settings) -> None:
        from .models import AssignmentDetail
        client = self._client(settings)
        if client is None:
            self.detail_ready.emit(AssignmentDetail(assignment=assignment, error="尚未登录 Canvas"))
            return
        self.busy.emit(True)
        try:
            detail = client.assignment_detail(assignment)
            self._persist_canvas(client)
            self.detail_ready.emit(detail)
        except Exception as exc:
            self.detail_ready.emit(AssignmentDetail(assignment=assignment, error=str(exc)))
        finally:
            self.busy.emit(False)

    def _do_download(self, job, settings: Settings) -> None:
        attachment, target_path = job
        client = self._client(settings)
        if client is None:
            self.downloaded.emit({"ok": False, "message": "尚未登录 Canvas"})
            return
        self.busy.emit(True)
        try:
            target = paths.download_dir() / "VesperBoard"
            path = client.download(attachment, target, target_path=target_path)
            self._persist_canvas(client)
            self.downloaded.emit({"ok": True, "message": f"已下载到 {path}"})
        except Exception as exc:
            self.downloaded.emit({"ok": False, "message": f"下载失败：{exc}"})
        finally:
            self.busy.emit(False)

    def _do_submit(self, assignment: Assignment, files: list, settings: Settings) -> None:
        # 注意：参数不能叫 paths —— 会遮住模块级的 paths，取配置文件时直接 AttributeError
        cookies = session_store.load_cookies()
        token = security.load_secret(paths.canvas_token_file())
        if not cookies and not token:
            self.submitted.emit({"ok": False, "message": "尚未登录 Canvas", "assignment": assignment})
            return
        self.busy.emit(True)
        try:
            client = CanvasClient(
                settings.canvas_url,
                token="" if cookies else token,
                cookies=cookies or None,
            )
            client.submit_files(assignment, [Path(p) for p in files])
            self._persist_canvas(client)
            self.submitted.emit({
                "ok": True,
                "message": f"已提交：{assignment.title}（{len(files)} 个文件）" if len(files) > 1 else f"已提交：{assignment.title}",
                "assignment": assignment,
            })
        except CanvasError as exc:
            self.submitted.emit({"ok": False, "message": str(exc), "assignment": assignment})
        except Exception as exc:
            log.exception("提交失败")
            self.submitted.emit({"ok": False, "message": f"提交失败：{exc}", "assignment": assignment})
        finally:
            self.busy.emit(False)
            self._wake.set()
