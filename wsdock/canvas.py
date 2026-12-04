"""Minimal Canvas LMS REST client (only the calls this app needs)."""

from __future__ import annotations

import ipaddress
import logging
import mimetypes
import math
import os
import re
import threading
from contextlib import contextmanager
from html.parser import HTMLParser
import time
from urllib.parse import unquote, urljoin, urlsplit
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from .net import (
    GuardedSession, TransferSession, UnsafeAddress, cookie_value, in_domain,
    public_ip, resolve_public, same_origin, set_cookies,
)
from .models import (
    Assignment, AssignmentDetail, Attachment, CourseGrade, GradeItem, Notice,
)
from .timefmt import to_local

USER_AGENT = "VesperBoard/1.0 (+desktop widget)"
_MAX_REDIRECTS = 5

log = logging.getLogger("wsdock.canvas")

# 只有这些方法可以自动重试。POST/PUT/PATCH/DELETE 一旦在服务器侧执行成功、
# 而客户端没收到响应，重发就会造成重复提交（审计 P2）。
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# 对象存储下载的硬上限；附件元数据给了更小的大小时以元数据为准。
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_ALLOWED_PORTS = (None, 443)


def _public_ip(value: str) -> bool:
    """地址是否属于公网单播。实现在 `net.public_ip()`，与插件 API 共用。"""
    return public_ip(value)


def _resolve_public(host: str, port: int = 443) -> None:
    """解析主机并要求所有 A/AAAA 记录都是公网地址。

    这挡的是「附件服务器把桌面应用引向内网 HTTPS 服务」的客户端 SSRF。
    仍然存在 DNS rebinding 的时间窗（校验与连接各解析一次）；要彻底消除，
    需要把连接固定到已校验的 IP 并自己做 TLS SNI——那属于后续独立进程
    下载器的范围。这里先把绝大多数静态指向挡住。
    """
    try:
        resolve_public(host, port)
    except UnsafeAddress as exc:
        raise CanvasError("下载地址%s：%s" % (exc.reason, exc.host)) from exc


def _require_public_https(url: str) -> None:
    """下载/上传目标必须是 https、443、无 userinfo、解析到公网地址。"""
    parsed = urlsplit(url)
    if (parsed.scheme or "").lower() != "https":
        raise CanvasError("下载被重定向到非 https 地址，已拒绝")
    if parsed.username is not None or parsed.password is not None:
        raise CanvasError("下载地址不允许携带用户名/密码")
    try:
        port = parsed.port
    except ValueError as exc:
        raise CanvasError("下载地址端口不合法") from exc
    if port not in _ALLOWED_PORTS:
        raise CanvasError("下载地址只允许标准 https 端口")
    host = (parsed.hostname or "").lower()
    if not host:
        raise CanvasError("下载地址缺少主机名")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        _resolve_public(host, 443)
    else:
        if not _public_ip(host):
            raise CanvasError("下载地址指向非公网地址，已拒绝：%s" % host)


def _error_text(resp: requests.Response) -> str:
    """把 Canvas 的错误 JSON 翻成一句人能看懂的话。"""
    try:
        data = resp.json()
    except ValueError:
        return "HTTP %d %s" % (resp.status_code, resp.text[:120])
    if isinstance(data, dict):
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            message = first.get("message") if isinstance(first, dict) else first
            if message:
                return str(message)
        if data.get("message"):
            return str(data["message"])
    return "HTTP %d" % resp.status_code

_FILE_LINK = re.compile(r"/(?:courses/\d+/)?files/(\d+)")

_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    "%s%d" % (prefix, i) for prefix in ("COM", "LPT") for i in range(1, 10)}


def _safe_filename(name: str, fallback: str) -> str:
    """把 Canvas 给的文件名变成 Windows 上能安全落盘的名字。

    Canvas 的文件名是服务端可控输入：除了路径分隔符，还要处理控制字符、
    结尾的点和空格、``CON``/``NUL`` 这类保留设备名，以及过长导致 OSError 的情况。
    """
    safe = _BAD_FILENAME.sub("_", str(name or "")).strip(" .")
    if not safe:
        return fallback
    stem, sep, ext = safe.rpartition(".")
    if not sep:
        stem, ext = safe, ""
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    stem = stem[:160] or "file"
    ext = ext[:20].rstrip(" .")
    return stem + ("." + ext if ext else "")


class _TextExtractor(HTMLParser):
    """Canvas gives the assignment body as HTML; the panel wants readable text."""

    _BREAK = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "img":
            self.parts.append("[图片] ")
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    if not html:
        return ""
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n[ \t]*(\n[ \t]*)+", "\n\n", text)
    return text.strip()


def extract_file_ids(html: str) -> list[int]:
    """按出现顺序去重。

    原先用 list 做 `fid not in seen`，`in` 是 O(n)，几万个链接的作业描述
    会退化成平方级、把 UI 线程卡住。dict 的键即集合，同时保留插入顺序。
    """
    seen: dict[int, None] = {}
    for match in _FILE_LINK.finditer(html or ""):
        seen[int(match.group(1))] = None
    return list(seen)


class CanvasError(RuntimeError):
    pass


# course files / graded items / announcements 都缓存在实例上：以前放在模块级，
# 键只有 course_id，换账号登录后会把上一个账号的数据当成自己的返回。
_SUBMITTED_STATES = frozenset({"submitted", "pending_review", "graded"})


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class CanvasClient:
    def __init__(self, base_url: str, token: str = "", cookies: dict | None = None,
                 timeout: int = 20):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.session = GuardedSession()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        })
        self.session_auth = bool(cookies)
        self.csrf: str | None = None
        self._raw_cache: dict[int, list] = {}
        # 一轮刷新里 assignments / grades / 公告都要课程列表，缓存起来只拉一次。
        self._courses_cache: tuple[float, list[dict]] | None = None
        # 这些缓存必须挂在实例上：模块级 dict 不区分账号，换人登录会串数据。
        self._course_files_cache: dict[int, tuple[float, list]] = {}
        self._grade_items_cache: dict[int, tuple[float, list]] = {}
        self._announce_cache: dict[str, tuple[float, list]] = {}
        # 这一轮里哪些课程/附件没拉到。为空不代表没问题，但非空一定要让用户看到。
        self.last_errors: list[str] = []
        # ThreadPoolExecutor 里的每个线程拿一份自己的 Session：requests 的
        # cookie jar / 连接池不是线程安全的，共享会偶发丢 cookie 或串会话。
        self._pool_session = threading.local()
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        if cookies:
            # 不能 jar.update()：那样造出的 cookie 没有域名，会被发给任意主机。
            set_cookies(self.session.cookies, self.base, cookies)

    def _clone_session(self) -> GuardedSession:
        """给池线程的独立 Session：复制默认头和域名绑定后的 cookie。"""
        session = GuardedSession()
        session.headers.update(self.session.headers)
        host = urlsplit(self.base).hostname or ""
        cookies = {
            c.name: c.value
            for c in self.session.cookies
            if in_domain((c.domain or "").lstrip("."), host)
        }
        set_cookies(session.cookies, self.base, cookies)
        return session

    @contextmanager
    def _pool_scope(self):
        session = self._clone_session()
        self._pool_session.session = session
        try:
            yield session
        finally:
            self._pool_session.session = None
            session.close()

    def _active_session(self):
        return getattr(self._pool_session, "session", None) or self.session

    def self_name(self) -> str:
        """Canvas 上当前登录用户的名字，用来做问候语。失败就返回空串。"""
        try:
            resp = self._request("GET", "/api/v1/users/self")
            data = resp.json() if resp.content else {}
        except Exception:
            return ""
        if not isinstance(data, dict):
            return ""
        name = str(data.get("short_name") or data.get("name") or "").strip()
        # 学校的名字形如「某某 |GIVEN FAMILY」，问候语只要竖线前面那段
        if "|" in name:
            name = name.split("|")[0].strip()
        return name[:24]

    # ---------------------------------------------------------------- helpers
    def _trusted(self, url: str) -> bool:
        """只有 Canvas 自己这个来源才配拿到令牌 / 会话 cookie。"""
        return same_origin(url, self.base)

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        if self.session_auth and method.upper() != "GET":
            self._ensure_csrf()
            if self.csrf:
                headers = dict(kwargs.pop("headers", None) or {})
                headers.setdefault("X-CSRF-Token", self.csrf)
                kwargs["headers"] = headers

        url = path if path.startswith("http") else f"{self.base}{path}"
        if path.startswith("http") and not self._trusted(url):
            # 分页 Link、重定向目标都算输入；跨来源一律不带凭据。
            raise CanvasError("拒绝向 Canvas 之外的地址发送登录凭据")

        timeout = kwargs.pop("timeout", self.timeout)
        attempt = 0
        redirects = 0
        retryable = method.upper() in _SAFE_METHODS
        while True:
            try:
                resp = self._active_session().request(
                    method, url, timeout=timeout, allow_redirects=False, **kwargs)
            except requests.RequestException as exc:
                # 写请求不自动重试：服务器可能已经执行成功，只是响应没回来。
                if not retryable or attempt >= 2:
                    raise CanvasError(f"网络不通：{exc}") from exc
                attempt += 1
                time.sleep(1.5 * attempt)
                continue

            if resp.status_code in (301, 302, 303, 307, 308):
                redirects += 1
                if redirects > _MAX_REDIRECTS:
                    raise CanvasError("Canvas 重定向次数过多")
                if method.upper() not in ("GET", "HEAD"):
                    raise CanvasError(
                        "Canvas 对写入请求返回了重定向，已拒绝继续携带登录凭据")
                location = (resp.headers.get("Location")
                            or resp.headers.get("location") or "")
                if not location:
                    raise CanvasError("Canvas 返回了没有目标地址的重定向")
                target = urljoin(url, location)
                if ((urlsplit(target).scheme or "").lower() != "https"
                        or not same_origin(target, self.base)):
                    raise CanvasError(
                        "Canvas 返回了不安全的重定向，已拒绝携带登录凭据")
                url = target
                # 跟随重定向时不再重复带上一次请求的 body / 参数
                for key in ("json", "data", "files", "params"):
                    kwargs.pop(key, None)
                try:
                    resp.close()          # stream=True 的下载也要把旧连接放掉
                except Exception:
                    pass
                continue

            if resp.status_code == 429:
                if not retryable:
                    # 写请求交给调用方处理；自动重发可能重复执行。
                    return resp
                try:
                    wait = float(resp.headers.get("Retry-After", 3))
                except (TypeError, ValueError):
                    wait = 3.0    # Retry-After 也可能是 HTTP-date，或代理给的怪值
                if not math.isfinite(wait):
                    wait = 3.0
                if attempt >= 2:
                    return resp
                attempt += 1
                # stream=True 的响应不读也不关会一直占着连接池里的 socket。
                try:
                    resp.close()
                except Exception:       # noqa: BLE001 - 关闭失败没有补救动作
                    pass
                time.sleep(max(0.0, min(wait, 30)))
                continue
            if resp.status_code in (500, 502, 503, 504) and retryable and attempt < 2:
                attempt += 1
                try:
                    resp.close()        # 同上：重试前先放掉旧响应
                except Exception:       # noqa: BLE001
                    pass
                time.sleep(1.5 * attempt)
                continue
            return resp

    def _ensure_csrf(self) -> None:
        """Session-cookie auth needs a CSRF token for POST/PUT/DELETE."""
        if self.csrf or not self.session_auth:
            return
        try:
            # 默认 Accept 是 application/json，首页会直接 406；
            # 想拿 <meta name="csrf-token"> 就得明确要 HTML。
            page = self._request(
                "GET", "/",
                headers={"Accept": "text/html,application/xhtml+xml"})
            m = re.search(r'name="csrf-token"[^>]*content="([^"]+)"', page.text)
            if m:
                self.csrf = m.group(1)
                return
        except (requests.RequestException, CanvasError):
            pass
        # cookie 里存的是拼进 Set-Cookie 的百分号编码版本（%2F、%2B、%3D），
        # 原样放进 X-CSRF-Token 会让 Rails 校验失败并回一句通用的 422。
        raw = cookie_value(self.session.cookies, "_csrf_token")
        self.csrf = unquote(raw) if raw else ""

    def _get_json(self, path: str, params: dict | None = None) -> Any:
        resp = self._request("GET", path, params=params)
        if resp.status_code == 401:
            raise CanvasError("登录已失效，请在设置里重新登录 Canvas")
        if resp.status_code >= 400:
            raise CanvasError(f"Canvas 返回 {resp.status_code}：{resp.text[:160]}")
        return resp.json()

    def _paginate(self, path: str, params: dict | None = None, limit: int = 1000) -> list[dict]:
        params = dict(params or {})
        params.setdefault("per_page", 100)
        out: list[dict] = []
        url: str | None = f"{self.base}{path}"
        first = True
        while url and len(out) < limit:
            resp = self._request("GET", url, params=params if first else None)
            first = False
            if resp.status_code == 401:
                raise CanvasError("登录已失效，请在设置里重新登录 Canvas")
            if resp.status_code >= 400:
                raise CanvasError(f"Canvas 返回 {resp.status_code}：{resp.text[:160]}")
            chunk = resp.json()
            if isinstance(chunk, dict):
                chunk = [chunk]
            out.extend(chunk)
            url = self._next_link(resp.headers.get("Link", ""))
        return out[:limit]

    @staticmethod
    def _next_link(header: str) -> str | None:
        for part in header.split(","):
            if 'rel="next"' in part:
                m = re.search(r"<([^>]+)>", part)
                if m:
                    return m.group(1)
        return None

    # ------------------------------------------------------------------ calls
    def whoami(self) -> dict:
        return self._get_json("/api/v1/users/self")

    def _course_rows(self, ttl: float = 300) -> list[dict]:
        """课程列表：一次刷新只拉一次（审计 O3）。

        assignments / grades / 公告原先各自 `_paginate('/api/v1/courses')`，
        参数不同但课程列表相同，一轮刷新多付两个请求。这里统一带上
        `total_scores`（grades 需要 enrollments 里的分数）并做 TTL 缓存。
        """
        cached = self._courses_cache
        if cached is not None and time.time() - cached[0] < ttl:
            return cached[1]
        data = self._paginate(
            "/api/v1/courses",
            {"enrollment_state": "active",
             "include[]": ["term", "total_scores"],
             "state[]": ["available"], "per_page": 100},
        )
        rows = [c for c in data if c.get("id")]
        self._courses_cache = (time.time(), rows)
        return rows

    def courses(self) -> list[dict]:
        return list(self._course_rows())

    def assignments(self, look_back_days: int = 60, look_ahead_days: int = 120) -> list[Assignment]:
        courses = self.courses()
        now = datetime.now(timezone.utc)
        earliest = now - timedelta(days=look_back_days)
        latest = now + timedelta(days=look_ahead_days)
        results: list[Assignment] = []
        failures: list[str] = []          # 逐个课程收集，pool.map 之后统一处理

        def one(course: dict) -> list[Assignment]:
            with self._pool_scope():
                cid = course["id"]
                name = course.get("name") or course.get("course_code") or f"课程 {cid}"
                try:
                    raw = self._assignments_raw(cid)
                except CanvasError as exc:
                    # 以前这里静默 return []：界面显示「没有待交的作业」，
                    # 用户反而因为界面干净而放心，然后错过 ddl。
                    log.warning("课程 %s(%s) 的作业拉取失败，本次为空：%s",
                                cid, name, exc)
                    failures.append("%s: %s" % (name, exc))
                    return []
                items: list[Assignment] = []
                for a in raw:
                    sub = a.get("submission") or {}
                    state = (sub.get("workflow_state") or "").lower()
                    submitted = bool(sub.get("submitted_at")) or state in {"submitted", "graded", "pending_review"}
                    graded = state == "graded"
                    due = _parse_time(a.get("due_at"))
                    if due is not None and not (earliest <= due <= latest):
                        continue
                    items.append(Assignment(
                        id=a["id"],
                        course_id=cid,
                        course_name=name,
                        title=a.get("name") or "(未命名作业)",
                        due_at=due,
                        html_url=a.get("html_url") or "",
                        submitted=submitted,
                        graded=graded,
                        submission_types=list(a.get("submission_types") or []),
                        points_possible=a.get("points_possible"),
                        quiz=bool(a.get("quiz_id")),
                        discussion=bool(a.get("discussion_topic")),
                        submitted_at=_parse_time(sub.get("submitted_at")),
                    ))
                return items

        with ThreadPoolExecutor(max_workers=6) as pool:
            for batch in pool.map(one, courses):
                results.extend(batch)

        self.last_errors = list(failures)
        if courses and len(failures) == len(courses):
            raise CanvasError("所有课程的作业都没拉到：%s" % failures[0])

        results.sort(key=lambda x: (x.due_at is None, x.due_at or now))
        return results

    # ----------------------------------------------------------------- grades
    def _assignments_raw(self, course_id: int) -> list:
        cached = self._raw_cache.get(course_id)
        if cached is not None:
            return cached
        data = self._paginate(
            "/api/v1/courses/%d/assignments" % course_id,
            {"include[]": ["submission"], "order_by": "due_at", "per_page": 100},
        )
        self._raw_cache[course_id] = data
        return data

    def _graded_items(self, course_id: int, ttl: float = 600) -> list:
        now = time.time()
        hit = self._grade_items_cache.get(course_id)
        if hit and now - hit[0] < ttl:
            return hit[1]
        try:
            raw = self._assignments_raw(course_id)
        except CanvasError as exc:
            log.warning("课程 %s 的成绩拉取失败，本次为空：%s", course_id, exc)
            return []
        items: list[GradeItem] = []
        for assignment in raw:
            submission = assignment.get("submission") or {}
            score = submission.get("score")
            if score is None:
                continue
            graded_at = _parse_time(submission.get("graded_at"))
            if graded_at is not None and graded_at.tzinfo:
                graded_at = graded_at.astimezone().replace(tzinfo=None)
            items.append(GradeItem(
                name=str(assignment.get("name") or "作业"),
                score=score,
                points=assignment.get("points_possible"),
                graded_at=graded_at,
            ))
        items.sort(key=lambda i: i.graded_at or datetime.min, reverse=True)
        self._grade_items_cache[course_id] = (now, items)
        return items

    def grades(self) -> list["CourseGrade"]:
        """One row per course, even when Canvas lists several sections of it."""
        data = self.courses()
        merged: dict[str, CourseGrade] = {}
        ids_by_key: dict[str, list[int]] = {}

        for course in data:
            cid = course.get("id")
            if not cid:
                continue
            name = str(course.get("name") or course.get("course_code") or cid)
            key = name.strip().lower()
            enrollment = (course.get("enrollments") or [{}])[0] or {}
            current = enrollment.get("computed_current_score")
            final = enrollment.get("computed_final_score")

            ids_by_key.setdefault(key, [])
            if int(cid) not in ids_by_key[key]:
                ids_by_key[key].append(int(cid))

            existing = merged.get(key)
            if existing is None:
                merged[key] = CourseGrade(course_id=int(cid), name=name,
                                          current=current, final=final)
            else:
                if existing.current is None or (
                        current is not None and current > existing.current):
                    existing.current = current
                if existing.final is None or (
                        final is not None and final > existing.final):
                    existing.final = final

        def one(key: str) -> tuple[str, list]:
            with self._pool_scope():
                collected: list[GradeItem] = []
                for cid in ids_by_key.get(key, [])[:3]:
                    collected.extend(self._graded_items(cid))
                collected.sort(key=lambda i: i.graded_at or datetime.min, reverse=True)
                return key, collected[:12]

        if merged:
            with ThreadPoolExecutor(max_workers=6) as pool:
                for key, items in pool.map(one, list(merged)):
                    merged[key].items = items

        return sorted(merged.values(), key=lambda g: g.name)

    def announcements(self, limit: int = 30, ttl: float = 300) -> list["Notice"]:
        cached = self._announce_cache.get("all")
        # 缓存的是「按当次 limit 取到的」结果：先要 10 条再要 50 条时必须重取，
        # 否则只会拿到 10 条。
        if cached and time.time() - cached[0] < ttl and len(cached[1]) >= limit:
            return cached[1][:limit]
        result = self._announcements_uncached(limit)
        self._announce_cache["all"] = (time.time(), result)
        return result[:limit]

    def _announcements_uncached(self, limit: int = 30) -> list["Notice"]:
        courses = self.courses()
        codes = ["course_%d" % c["id"] for c in courses if c.get("id")]
        if not codes:
            return []
        names = {"course_%d" % c["id"]: str(c.get("name") or "") for c in courses if c.get("id")}
        data = self._paginate(
            "/api/v1/announcements",
            {"context_codes[]": codes, "per_page": 50, "active_only": True},
        )
        out: list[Notice] = []
        for item in data[:limit]:
            if not item.get("id"):
                continue
            out.append(Notice(
                uid="canvas-%s" % item["id"],
                title=str(item.get("title") or "(无标题公告)"),
                posted_at=to_local(_parse_time(item.get("posted_at"))),
                url=str(item.get("html_url") or ""),
                source="canvas",
                course=names.get(str(item.get("context_code") or ""), ""),
                body=html_to_text(item.get("message") or "")[:3000],
            ))
        out.sort(key=lambda n: (n.posted_at is not None, n.posted_at or datetime.min),
                 reverse=True)
        return out

    # ----------------------------------------------------------------- detail
    def assignment_detail(self, assignment: Assignment, max_files: int = 8,
                          chars: int = 4000) -> AssignmentDetail:
        """Fetch the assignment body and whatever files it links to."""
        data = self._get_json(
            f"/api/v1/courses/{assignment.course_id}/assignments/{assignment.id}"
        )
        description_html = data.get("description") or ""
        detail = AssignmentDetail(
            assignment=assignment,
            description=html_to_text(description_html)[:chars],
        )
        detail.course_files = self.course_files(assignment.course_id)
        for fid in extract_file_ids(description_html)[:max_files]:
            attachment = self.file_info(fid)
            if attachment is not None:
                detail.attachments.append(attachment)
        return detail

    def course_files(self, course_id: int, limit: int = 12, ttl: float = 600) -> list[Attachment]:
        """Recent files of the course — where lab handouts and templates live."""
        now = time.time()
        hit = self._course_files_cache.get(course_id)
        if hit and now - hit[0] < ttl:
            return hit[1][:limit]
        try:
            data = self._paginate(
                "/api/v1/courses/%d/files" % course_id,
                {"per_page": 50, "sort": "created_at", "order": "desc"},
            )
        except CanvasError as exc:
            log.warning("课程 %s 的文件列表拉取失败，本次为空：%s", course_id, exc)
            return []
        files = [
            Attachment(
                id=int(item["id"]),
                name=str(item.get("display_name") or item.get("filename") or "文件"),
                size=int(item.get("size") or 0),
                content_type=str(item.get("content-type") or item.get("content_type") or ""),
                url=str(item.get("url") or ""),
            )
            for item in data
            if item.get("id")
        ]
        self._course_files_cache[course_id] = (now, files)
        return files[:limit]

    def file_info(self, file_id: int) -> Attachment | None:
        try:
            data = self._get_json(f"/api/v1/files/{file_id}")
        except CanvasError as exc:
            # 返回 None 会让作业详情里的附件列表静默变短，至少留下痕迹。
            log.warning("附件 %s 的元数据拉取失败：%s", file_id, exc)
            return None
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return Attachment(
            id=int(data["id"]),
            name=str(data.get("display_name") or data.get("filename") or f"文件 {file_id}"),
            size=int(data.get("size") or 0),
            content_type=str(data.get("content-type") or data.get("content_type") or ""),
            url=str(data.get("url") or ""),
        )

    def _transfer_get(self, session, url: str):
        """对象存储下载：手动跟重定向，每一跳都校验 https / 端口 / 公网地址。

        以前只要求 "https://" 开头，附件服务器（或它返回的重定向）可以把
        桌面应用引向用户内网的 HTTPS 服务（客户端 SSRF）。这里逐跳校验。
        """
        current = url
        for _ in range(4):
            _require_public_https(current)
            resp = session.get(current, stream=True, timeout=self.timeout,
                               allow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                resp.close()
                if not location:
                    raise CanvasError("下载重定向缺少 Location")
                current = urljoin(current, location)
                continue
            return resp
        raise CanvasError("下载重定向次数过多")

    def download(self, attachment: Attachment, target_dir: Path,
                 target_path: Path | None = None) -> Path:
        """下载附件。给了 `target_path` 就写到用户选的位置（含改名），
        否则落到 `target_dir` 下按附件名保存。"""
        safe = _safe_filename(attachment.name, f"file-{attachment.id}")
        if target_path is not None:
            target = Path(target_path)
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / safe
        url = attachment.url or f"/api/v1/files/{attachment.id}/download"
        url = url if url.startswith("http") else f"{self.base}{url}"
        if not url.lower().startswith("https://"):
            # 签名在 query 里，走明文等于把附件白送给链路上的人
            raise CanvasError("附件地址不是 https，已拒绝")

        # 附件元数据里的 size 是硬上限；没给就按全局上限。下载量必须受限，
        # 否则一个不可信地址可以用超大响应把磁盘/内存占满。
        limit = MAX_DOWNLOAD_BYTES
        if 0 < int(getattr(attachment, "size", 0) or 0) <= MAX_DOWNLOAD_BYTES:
            limit = int(attachment.size)

        transfer = None
        resp = None
        try:
            if self._trusted(url):
                resp = self._request("GET", url, stream=True)
            else:
                # 文件可能放在对象存储上：那里靠 URL 里的签名，不需要也不该拿到登录态。
                # 创建会话必须在 try 里面：_transfer_get 的私网/端口/DNS 校验会
                # 抛 CanvasError，放在 try 外面就永远不会 close。
                transfer = TransferSession(USER_AGENT)
                resp = self._transfer_get(transfer, url)
            if resp.status_code >= 400:
                raise CanvasError(f"下载失败：HTTP {resp.status_code}")
            headers = getattr(resp, "headers", {}) or {}
            declared = headers.get("Content-Length")
            if declared is not None:
                try:
                    if int(declared) > limit:
                        raise CanvasError("附件大小超过允许的上限，已拒绝下载")
                except (TypeError, ValueError):
                    pass
            written = 0
            # 先写 .part 再原子替换：失败不会毁掉用户已有的同名文件，
            # 也不会留下半截下载。
            tmp = target.with_name(target.name + ".part")
            try:
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > limit:
                            raise CanvasError("附件超过允许的大小，已中止下载")
                        fh.write(chunk)
                os.replace(tmp, target)
            except Exception:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
        finally:
            if resp is not None:
                resp.close()
            if transfer is not None:
                transfer.close()
        return target

    # ----------------------------------------------------------------- submit
    def _upload_one(self, assignment: Assignment, path: Path) -> int:
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        # 学生没有「课程文件」的写权限（/courses/:id/files 回 401），
        # 作业上传要走 submissions 专用的建上传接口。
        start = self._request(
            "POST",
            f"/api/v1/courses/{assignment.course_id}/assignments/{assignment.id}"
            f"/submissions/self/files",
            json={"name": path.name, "size": size, "content_type": ctype,
                  "submit_assignment": False},
        )
        if start.status_code >= 400:
            raise CanvasError("创建上传失败：%s" % _error_text(start))
        info = start.json()
        upload_url = info.get("upload_url")
        params = info.get("upload_params") or {}
        file_param = info.get("file_param") or "file"
        if not upload_url:
            raise CanvasError("Canvas 未返回上传地址")
        if not str(upload_url).lower().startswith("https://"):
            raise CanvasError("Canvas 返回的上传地址不是 https，已拒绝")
        # Canvas 的响应也是输入：上传地址不能把应用引向内网/本机。
        _require_public_https(str(upload_url))

        # 上传地址可能在对象存储上。用干净的 Session：不带 Authorization，
        # 也不带 Canvas 的会话 cookie——Instructure 的文档同样要求第二步不要带令牌。
        transfer = TransferSession(USER_AGENT)
        try:
            with path.open("rb") as fh:
                up = transfer.post(
                    upload_url,
                    data=params,
                    files={file_param: (path.name, fh, ctype)},
                    timeout=300,
                    allow_redirects=False,
                )
        finally:
            transfer.close()

        file_id = None
        if up.status_code in (200, 201):
            try:
                file_id = up.json().get("id")
            except ValueError:
                file_id = None

        loc = up.headers.get("Location") or up.headers.get("location") or ""
        if file_id is None and loc:
            # 上传成功后 Canvas 会 302 到 .../files/:id/create_success。
            # 这一步必须带着登录 cookie 跟过去，附件才会被标记成可用；
            # 只从 URL 里抠出 id 而不访问它，提交时会报
            # "No valid file ids given"。
            url = loc if loc.startswith("http") else f"{self.base}{loc}"
            if not self._trusted(url):
                raise CanvasError(
                    "上传成功后 Canvas 返回了外部回调地址，已拒绝携带登录凭据访问")
            follow = self._request("GET", url, timeout=120)
            # 这个响应可能是 text/html 的 Content-Type 但正文其实是 JSON，
            # 所以不看头，直接试着解析。
            try:
                file_id = follow.json().get("id")
            except ValueError:
                file_id = None
            if file_id is None:
                m = re.search(r"/files/(\d+)", loc)
                if m:
                    file_id = int(m.group(1))

        if file_id is None:
            raise CanvasError(f"文件上传失败：HTTP {up.status_code}")
        return int(file_id)

    def _submission_now(self, assignment: Assignment) -> dict | None:
        """重新查询 Canvas 上的提交状态；拉不到时返回 None。"""
        try:
            data = self._get_json(
                f"/api/v1/courses/{assignment.course_id}/assignments/"
                f"{assignment.id}/submissions/self")
        except (CanvasError, requests.RequestException) as exc:
            log.warning("回查课程 %s 作业 %s 的提交状态失败：%s",
                        assignment.course_id, assignment.id, exc)
            return None
        return data if isinstance(data, dict) else None

    def _submitted_since(self, assignment: Assignment, started: float,
                         expected: set[int]) -> dict | None:
        """只认这次请求（``started`` 之后）产生的提交。

        以前只要查到「有提交」就当成功。但作业以前交过的话 `submitted_at`
        必然非空、状态也必然是 submitted/graded —— 于是一次失败的重新提交
        会被报成「已提交（N 个文件）」，而文件其实只进了文件库、没挂到这次
        submission 上。用户要等成绩出来才发现交错了。
        """
        existing = self._submission_now(assignment)
        if not existing or not existing.get("submitted_at"):
            return None
        state = str(existing.get("workflow_state") or "")
        if state not in _SUBMITTED_STATES:
            return None
        when = _parse_time(existing.get("submitted_at"))
        if when is not None:
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when.timestamp() < started - 5:      # 留 5 秒时钟偏差
                log.warning("回查到的是更早的提交（%s），不当作本次成功",
                            existing.get("submitted_at"))
                return None
        attached = {
            int(item["id"])
            for item in (existing.get("attachments") or [])
            if isinstance(item, dict) and item.get("id") is not None
        }
        if attached and expected and not expected <= attached:
            log.warning("回查到的提交没有包含本次上传的文件（缺 %s），不当作成功",
                        sorted(expected - attached))
            return None
        return existing

    def submit_files(self, assignment: Assignment, paths) -> dict:
        """Upload every file, then hand them to Canvas in one submission."""
        files = [Path(p) for p in paths]
        if not files:
            raise CanvasError("没有选择文件")
        file_ids = [self._upload_one(assignment, path) for path in files]
        expected = {int(fid) for fid in file_ids}

        payload = [("submission[submission_type]", "online_upload")]
        for file_id in file_ids:
            payload.append(("submission[file_ids][]", str(file_id)))
        started = time.time()
        try:
            resp = self._request(
                "POST",
                f"/api/v1/courses/{assignment.course_id}/assignments/{assignment.id}/submissions",
                data=payload,
            )
        except CanvasError as exc:
            # 写请求不自动重试之后，这里补一步「先查状态再决定」：
            # 服务器可能已经收下了提交，只是响应没回来。但只认本次的提交。
            existing = self._submitted_since(assignment, started, expected)
            if existing is not None:
                log.warning("提交请求异常但服务端已生效，按成功处理：%s", exc)
                return existing
            raise
        if resp.status_code >= 400:
            # 5xx 有可能是「服务器已经收下提交，但响应没回来」；先回查状态，
            # 避免用户重试造成重复提交。4xx 是明确拒绝，不回查。
            if resp.status_code >= 500:
                existing = self._submitted_since(assignment, started, expected)
                if existing is not None:
                    return existing
            raise CanvasError(f"提交失败：{_error_text(resp)}")
        return resp.json()

    def submit_file(self, assignment: Assignment, path) -> dict:
        return self.submit_files(assignment, [path])
