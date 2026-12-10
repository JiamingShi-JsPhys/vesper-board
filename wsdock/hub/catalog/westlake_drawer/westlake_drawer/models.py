"""Drawer Catalog 的数据结构与校验。

Drawer 目前有两代出口：

* 新的 ``/api/v1/catalog.json``：entries + subjects + learningPaths；
* 旧的 ``/search-index.json``：只有 entries（字段与新的 entries 基本一致）。

两代都归一化成同一份 ``Catalog``，这样插件、测试和未来的 Host Service
看到的是同一个形状。所有字段都当作不可信输入处理。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

BASE_URL = "https://drawer.westlakehive.com"
MAX_ENTRIES = 5000
MAX_TEXT = 4000
MAX_PATH = 500

# PDF 只允许来自 GitHub 的发布资源：站点接口给的是这几类主机。
_PDF_HOSTS = frozenset({
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
})


_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# C0/C1、行内换行和双向控制字符：标题/描述里出现它们会把界面排版弄乱，
# 也会让「x.exe」在对话框里看起来像「x.pdf」。
_CONTROL = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


class CatalogError(ValueError):
    """Catalog 内容不合法；消息可以直接展示给用户。"""


def _text(value, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    text = _CONTROL.sub(" ", text)
    return text[:limit]


def _when(value) -> str:
    text = _text(value, 64)
    if not text:
        return ""
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return text


def _relative_url(value) -> str:
    """只接受 Drawer 站内的绝对路径：``/notes/...``。

    拒绝 ``//host``、``http(s)://``、反斜杠、``..``、控制字符和 query/fragment，
    避免条目里的 URL 把用户带到站外，或利用路径穿越跳到别的资源。
    """
    url = _text(value, MAX_PATH)
    if not url:
        return ""
    if _BAD_CHARS.search(url) or "\\" in url:
        return ""
    if re.search(r"%(?:2e|2f|5c)", url, re.I):
        # %2e%2e / %2f / %5c 是 `..` 和斜杠的等价写法，浏览器会解码。
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme or parsed.netloc:
        return ""
    if not url.startswith("/") or url.startswith("//"):
        return ""
    if parsed.query or parsed.fragment:
        return ""
    path = parsed.path
    if any(part in ("..", ".") for part in path.split("/")):
        return ""
    return path


def _pdf_url(value) -> str:
    """PDF 下载地址：只收 GitHub 发布资源的 https 绝对地址。"""
    url = _text(value, MAX_PATH)
    if not url:
        return ""
    if _BAD_CHARS.search(url) or _CONTROL.search(url):
        return ""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.username is not None:
        return ""
    if port not in (None, 443):
        return ""
    host = (parsed.hostname or "").lower()
    if host not in _PDF_HOSTS:
        return ""
    return url


def _pdfs(raw, limit: int = 12) -> tuple["PdfFile", ...]:
    out: list[PdfFile] = []
    if not isinstance(raw, list):
        return ()
    for item in raw[:limit]:
        if not isinstance(item, dict):
            continue
        url = _pdf_url(item.get("url"))
        if not url:
            continue
        out.append(PdfFile(
            label=_text(item.get("label"), 200) or "PDF",
            url=url,
            status=_text(item.get("status"), 20),
            preview_url=_relative_url(item.get("previewUrl")),
        ))
    return tuple(out)


def absolute_url(relative: str) -> str:
    path = _relative_url(relative)
    if not path:
        return ""
    return BASE_URL.rstrip("/") + quote(path, safe="/%:@-._~!$&'()*+,;=")


def _derive_id(entry: dict) -> str:
    raw = _text(entry.get("id"), 300)
    if raw:
        return raw
    path = _relative_url(entry.get("url")) or _text(entry.get("path"), MAX_PATH)
    path = path.strip("/")
    if path:
        path = re.sub(r"\.(md|mdx|markdown)$", "", path, flags=re.I)
        return path
    return ""


@dataclass(frozen=True)
class PdfFile:
    """一条 PDF：地址来自 GitHub 发布资源，站内镜像只作为备用展示。"""

    label: str
    url: str
    status: str = ""
    preview_url: str = ""

    @property
    def absolute_preview(self) -> str:
        return absolute_url(self.preview_url) if self.preview_url else ""


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    description: str
    kind: str = ""
    group: str = ""
    subject: str = ""
    course: str = ""
    term: str = ""
    note_set: str = ""
    repo: str = ""
    path: str = ""
    url: str = ""
    subject_slug: str = ""
    course_slug: str = ""
    description_zh: str = ""
    pdfs: tuple[PdfFile, ...] = ()


    @property
    def absolute_url(self) -> str:
        return absolute_url(self.url)


@dataclass(frozen=True)
class Subject:
    slug: str
    label: str
    label_zh: str = ""


@dataclass(frozen=True)
class LearningPathStep:
    url: str
    why: str = ""

    @property
    def absolute_url(self) -> str:
        return absolute_url(self.url)


@dataclass(frozen=True)
class LearningPath:
    id: str
    title: str
    title_zh: str = ""
    summary: str = ""
    keywords: tuple[str, ...] = ()
    steps: tuple[LearningPathStep, ...] = ()


@dataclass(frozen=True)
class Catalog:
    entries: tuple[Entry, ...] = ()
    subjects: tuple[Subject, ...] = ()
    learning_paths: tuple[LearningPath, ...] = ()
    generated_at: str = ""
    source_url: str = ""
    legacy: bool = False

    def to_dict(self) -> dict:
        return {
            "schemaVersion": 1,
            "generatedAt": self.generated_at,
            "sourceUrl": self.source_url,
            "legacy": self.legacy,
            "entries": [{
                "id": e.id, "title": e.title, "description": e.description,
                "descriptionZh": e.description_zh,
                "kind": e.kind, "group": e.group, "subject": e.subject,
                "course": e.course, "term": e.term, "noteSet": e.note_set,
                "subjectSlug": e.subject_slug, "courseSlug": e.course_slug,
                "repo": e.repo, "path": e.path, "url": e.url,
                "pdfs": [{"label": p.label, "url": p.url, "status": p.status,
                          "previewUrl": p.preview_url} for p in e.pdfs],
            } for e in self.entries],
            "subjects": [{
                "slug": s.slug, "label": s.label, "labelZh": s.label_zh,
            } for s in self.subjects],
            "learningPaths": [{
                "id": p.id, "title": p.title, "titleZh": p.title_zh,
                "summary": p.summary, "keywords": list(p.keywords),
                "steps": [{"url": x.url, "why": x.why} for x in p.steps],
            } for p in self.learning_paths],
        }

    @classmethod
    def from_dict(cls, data) -> "Catalog":
        if not isinstance(data, dict):
            raise CatalogError("Catalog 必须是对象")
        return parse_catalog(data, source_url=_text(data.get("sourceUrl"), 500),
                             legacy=bool(data.get("legacy")))


def _entry(raw, index: int) -> Entry | None:
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), 300)
    url = _relative_url(raw.get("url"))
    rid = _derive_id(raw)
    if not title or not rid or not url:
        return None
    return Entry(
        id=rid,
        title=title,
        description=_text(raw.get("description"), 1200),
        kind=_text(raw.get("kind"), 40),
        group=_text(raw.get("group"), 80),
        subject=_text(raw.get("subject"), 120),
        course=_text(raw.get("course"), 200),
        term=_text(raw.get("term"), 40),
        note_set=_text(raw.get("noteSet") or raw.get("note_set"), 80),
        repo=_text(raw.get("repo"), 200),
        path=_text(raw.get("path"), MAX_PATH),
        url=url,
        subject_slug=_text(raw.get("subjectSlug") or raw.get("subject_slug"), 80),
        course_slug=_text(raw.get("courseSlug") or raw.get("course_slug"), 120),
        description_zh=_text(raw.get("descriptionZh"), 1200),
        pdfs=_pdfs(raw.get("pdfs")),
    )


def parse_catalog(data, source_url: str = "", legacy: bool = False) -> Catalog:
    if not isinstance(data, dict):
        raise CatalogError("Catalog 必须是对象")
    version = data.get("schemaVersion", 1)
    if version != 1:
        raise CatalogError("不支持的 Catalog 版本：%r" % (version,))

    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise CatalogError("Catalog.entries 必须是数组")
    if len(raw_entries) > MAX_ENTRIES:
        raise CatalogError("Catalog 条目过多（%d）" % len(raw_entries))

    entries: list[Entry] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_entries):
        item = _entry(raw, index)
        if item is None:
            continue
        if item.id in seen:
            # 重复 ID 不静默去重：那会让搜索/收藏指向不确定的条目。
            raise CatalogError("重复的资源 ID：%s" % item.id)
        seen.add(item.id)
        entries.append(item)

    subjects: list[Subject] = []
    raw_subjects = data.get("subjects")
    if isinstance(raw_subjects, list):
        for raw in raw_subjects:
            if not isinstance(raw, dict):
                continue
            slug = _text(raw.get("slug"), 80)
            label = _text(raw.get("label"), 120)
            if slug and label:
                subjects.append(Subject(slug, label,
                                        _text(raw.get("labelZh"), 120)))

    paths: list[LearningPath] = []
    raw_paths = data.get("learningPaths")
    if isinstance(raw_paths, list):
        for raw in raw_paths:
            if not isinstance(raw, dict):
                continue
            pid = _text(raw.get("id"), 120)
            title = _text(raw.get("title"), 300)
            if not pid or not title:
                continue
            steps = []
            raw_steps = raw.get("steps")
            if not isinstance(raw_steps, list):
                raw_steps = []
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                url = _relative_url(step.get("url"))
                if url:
                    steps.append(LearningPathStep(url, _text(step.get("why"), 500)))
            raw_keywords = raw.get("keywords")
            if not isinstance(raw_keywords, list):
                raw_keywords = []
            paths.append(LearningPath(
                id=pid, title=title,
                title_zh=_text(raw.get("titleZh"), 300),
                summary=_text(raw.get("summary"), 1200),
                keywords=tuple(_text(x, 80) for x in raw_keywords
                               if _text(x, 80)),
                steps=tuple(steps),
            ))

    return Catalog(
        entries=tuple(entries),
        subjects=tuple(subjects),
        learning_paths=tuple(paths),
        generated_at=_when(data.get("generatedAt")),
        source_url=_text(source_url, 500),
        legacy=legacy,
    )


def _subjects(raw) -> tuple[Subject, ...]:
    out: list[Subject] = []
    if not isinstance(raw, list):
        return ()
    for item in raw:
        if not isinstance(item, dict):
            continue
        slug = _text(item.get("slug"), 80)
        label = _text(item.get("label"), 120)
        if slug and label:
            out.append(Subject(slug, label, _text(item.get("labelZh"), 120)))
    return tuple(out)


def parse_resources(data, source_url: str = "",
                    subjects=None, note_sets=None) -> Catalog:
    """平台接口的 ``/api/v1/resources``：裸数组，字段比旧索引多。

    PDF 与学期不在 resources 里，按 ``id``（退回 ``url``）从 ``/api/v1/note-sets``
    补进来；拿不到就只是没有 PDF，不影响条目本身。
    """
    if not isinstance(data, list):
        raise CatalogError("资源列表必须是数组")
    if len(data) > MAX_ENTRIES:
        raise CatalogError("资源过多（%d）" % len(data))

    extra: dict[str, dict] = {}
    for raw in note_sets or []:
        if not isinstance(raw, dict):
            continue
        for key in (_text(raw.get("id"), 200), _relative_url(raw.get("url"))):
            if key:
                extra.setdefault(key, raw)

    entries: list[Entry] = []
    seen: set[str] = set()
    for index, raw in enumerate(data):
        if not isinstance(raw, dict):
            continue
        merged = dict(raw)
        match = (extra.get(_text(raw.get("id"), 200))
                 or extra.get(_relative_url(raw.get("url"))) or {})
        if match:
            if not _text(merged.get("term"), 40):
                merged["term"] = match.get("term")
            if isinstance(match.get("pdfs"), list):
                merged["pdfs"] = match.get("pdfs")
            merged.setdefault("noteSet", match.get("id"))
        item = _entry(merged, index)
        if item is None:
            continue
        if item.id in seen:
            raise CatalogError("重复的资源 ID：%s" % item.id)
        seen.add(item.id)
        entries.append(item)

    return Catalog(
        entries=tuple(entries),
        subjects=_subjects(subjects),
        generated_at=now_iso(),
        source_url=_text(source_url, 500),
        legacy=False,
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
