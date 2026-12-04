"""GitHub 仓库的作者/Star 与 Drawer 四个页签的内容。

Drawer 的 ``search-index.json`` 只有仓库名，没有 Star 数、作者，也没有详情页
四个页签的正文。这里按需抓取并缓存 24 小时：

* Star：公开 GitHub 仓库页里的 ``stargazerCount``；
* 概览：notes-index 里该笔记 ``index.md`` 的正文，以及 ``sidebar_label``；
* README / Contributing / License：链接仓库默认分支的对应文件。

只读、匿名、走 ``HostAPI.get`` 的白名单；失败一律当作「没有这个文件」，
不会伪造内容。单篇正文上限 150 KB。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

log = logging.getLogger("wsdock.hub.westlake_drawer")

CACHE_KEY = "meta.v2"
NOTES_RAW = ("https://raw.githubusercontent.com/"
             "westlake-drawer/notes-index/main/")
REPO_RAW = "https://raw.githubusercontent.com/%s/HEAD/%s"
FRESH = 24 * 3600
FAIL_FRESH = 3600
MAX_WORKERS = 4
TIMEOUT = 8
MAX_DOC = 150_000
_STARS = re.compile(r'"stargazerCount":(\d+)')
_AUTHOR = re.compile(r"^sidebar_label:\s*(.+?)\s*$", re.M)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MDX_BI_ZH = re.compile(r'<Bi\b[^>]*\bzh="([^"]*)"[^>]*/>', re.I)
_MDX_BI_EN = re.compile(r'<Bi\b[^>]*\ben="([^"]*)"[^>]*/>', re.I)
_MDX_LINE = re.compile(r"^\s*<[A-Z][A-Za-z0-9.]*\b[^>]*/>\s*$", re.M)
_MDX_TAG = re.compile(r"</?[A-Z][A-Za-z0-9.]*\b[^>]*/?>")

_LOCK = threading.Lock()
_MEMORY: dict[str, dict] | None = None
_WORKER: threading.Thread | None = None
_WORKER_KEYS: frozenset[str] = frozenset()


def parse_stars(text: str) -> int | None:
    match = _STARS.search(text or "")
    return int(match.group(1)) if match else None


def parse_author(text: str) -> str:
    """从 notes-index 的 frontmatter 里取 sidebar_label。"""
    probe = (text or "").lstrip("﻿")
    if not probe.startswith("---"):
        return ""
    end = probe.find("\n---", 3)
    head = probe[3:end] if end != -1 else probe[:4000]
    match = _AUTHOR.search(head)
    if not match:
        return ""
    value = match.group(1).strip().strip('"').strip("'")
    value = _CONTROL.sub(" ", value)
    return value[:80]


def strip_frontmatter(text: str) -> str:
    probe = (text or "").lstrip("﻿")
    if not probe.startswith("---"):
        return probe
    end = probe.find("\n---", 3)
    if end == -1:
        return probe
    return probe[end + 4:].lstrip("\n")


def clean_markdown(text: str) -> str:
    """去掉 MDX 组件，保留普通 Markdown；限制单篇大小。"""
    value = text or ""
    value = _MDX_BI_ZH.sub(lambda m: m.group(1), value)
    value = _MDX_BI_EN.sub(lambda m: m.group(1), value)
    value = _MDX_LINE.sub("", value)
    value = _MDX_TAG.sub("", value)
    return value[:MAX_DOC]


def _fresh(entry, now: float) -> bool:
    if not isinstance(entry, dict):
        return False
    try:
        checked = float(entry.get("checkedAt") or 0)
    except (TypeError, ValueError):
        return False
    age = now - checked
    limit = FRESH if entry.get("ok") else FAIL_FRESH
    return 0 <= age < limit


def _load(api) -> dict[str, dict]:
    global _MEMORY
    with _LOCK:
        if _MEMORY is not None:
            return _MEMORY
    raw = None
    try:
        raw = api.store_get(CACHE_KEY)
    except Exception as exc:            # 存储坏了按空缓存处理
        log.warning("读取作者/Star 缓存失败：%s", type(exc).__name__)
    data = raw if isinstance(raw, dict) else {}
    with _LOCK:
        if _MEMORY is None:
            _MEMORY = {str(k): v for k, v in data.items() if isinstance(v, dict)}
        return _MEMORY


def _save(api, data: dict[str, dict]) -> None:
    global _MEMORY
    with _LOCK:
        _MEMORY = data
    try:
        api.store_set(CACHE_KEY, data)
    except Exception as exc:
        log.warning("写入作者/Star 缓存失败：%s", type(exc).__name__)


def snapshot(api) -> dict[str, dict]:
    """repo -> {"stars", "author", "docs"}；没有的仓库不出现。"""
    data = _load(api)
    with _LOCK:
        out = {}
        for repo, value in data.items():
            if not isinstance(value, dict):
                continue
            docs = value.get("docs")
            out[repo] = {
                "stars": value.get("stars"),
                "author": str(value.get("author") or ""),
                "docs": {str(k): str(v) for k, v in docs.items()}
                        if isinstance(docs, dict) else {},
                "repoOk": value.get("repoOk"),
            }
        return out


def _fetch_stars(api, repo: str) -> tuple[int | None, bool]:
    try:
        resp = api.get("https://github.com/" + repo,
                       headers={"Accept": "text/html"}, timeout=TIMEOUT)
    except Exception as exc:
        log.debug("抓取 %s 的 Star 失败：%s", repo, exc)
        return None, False
    if not resp.ok:
        return None, False
    return parse_stars(resp.text), True


def _fetch_overview(api, path: str) -> tuple[str, str, bool]:
    """返回 (sidebar_label, 正文, 是否成功)。"""
    if not path:
        return "", "", True
    rel = path.lstrip("/")
    if not rel.startswith("docs/"):        # notes-index 的内容在 docs/ 下
        rel = "docs/" + rel
    url = NOTES_RAW + quote(rel, safe="/")
    try:
        resp = api.get(url, timeout=TIMEOUT)
    except Exception as exc:
        log.debug("抓取 %s 的概览失败：%s", path, exc)
        return "", "", False
    if not resp.ok:
        return "", "", False
    text = resp.text
    return parse_author(text), clean_markdown(strip_frontmatter(text)), True


def _fetch_first(api, repo: str, names: tuple[str, ...]) -> str:
    """依次尝试几个文件名，返回第一个存在的正文。"""
    for name in names:
        try:
            resp = api.get(REPO_RAW % (repo, name), timeout=TIMEOUT)
        except Exception:
            continue
        if resp.ok and resp.text.strip():
            return clean_markdown(resp.text)
    return ""


def _fetch_docs(api, repo: str, kind: str) -> dict[str, str]:
    docs: dict[str, str] = {}
    if kind == "notes":
        docs["readme"] = _fetch_first(
            api, repo, ("README.md", "README_zh.md", "readme.md"))
        docs["contributing"] = _fetch_first(
            api, repo, ("CONTRIBUTING.md", "CONTRIBUTING_zh.md"))
        docs["license"] = _fetch_first(
            api, repo, ("LICENSE", "LICENSE.md", "LICENSE.txt"))
    return docs


def refresh(api, targets: list[tuple[str, str, str]]) -> dict[str, dict]:
    """同步刷新过期项；targets 是 (repo, notes-index path, kind)。"""
    data = _load(api)
    now = time.time()
    todo = []
    seen = set()
    for repo, path, kind in targets:
        if not repo or repo in seen:
            continue
        seen.add(repo)
        entry = data.get(repo)
        if not _fresh(entry, now):
            todo.append((repo, path, kind))
    if not todo:
        return snapshot(api)
    updates: dict[str, dict] = {}

    def work(pair):
        repo, path, kind = pair
        stars, stars_ok = _fetch_stars(api, repo)
        author, overview, _overview_ok = _fetch_overview(api, path)
        docs = _fetch_docs(api, repo, kind)
        if overview:
            docs["overview"] = overview
        return repo, stars, author, docs, stars_ok

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        for repo, stars, author, docs, ok in pool.map(work, todo):
            updates[repo] = {"stars": stars, "author": author, "docs": docs,
                             "repoOk": ok, "ok": ok, "checkedAt": now}
    data = {**data, **updates}
    _save(api, data)
    return snapshot(api)


def start(api, targets: list[tuple[str, str, str]]) -> None:
    """后台刷新，不阻塞插件视图；同一批仓库只跑一个线程。"""
    global _WORKER, _WORKER_KEYS
    wanted = list({(repo, path, kind)
                   for repo, path, kind in targets if repo})
    if not wanted:
        return
    keys = frozenset(repo for repo, _path, _kind in wanted)
    with _LOCK:
        if (_WORKER is not None and _WORKER.is_alive()
                and keys <= _WORKER_KEYS):
            return
        _WORKER_KEYS = keys
        _WORKER = threading.Thread(
            target=_run, args=(api, sorted(wanted)),
            name="drawer-meta", daemon=True)
        _WORKER.start()


def _run(api, targets: list[tuple[str, str, str]]) -> None:
    try:
        refresh(api, targets)
    except Exception:                   # noqa: BLE001 - 后台线程不能把插件带崩
        log.warning("刷新作者/Star 失败", exc_info=True)


def wait(seconds: float = 1.2) -> None:
    """给首次打开一点时间等后台结果；不等待也不会错。"""
    worker = _WORKER
    if worker is not None and worker.is_alive():
        worker.join(seconds)
