"""Westlake Drawer 知识库插件。

只读、离线优先：缓存由宿主加密 KV 管理；首次打开没有缓存时才访问
``drawer.westlakehive.com``（旧静态站作为兜底）。不持有任何认证凭据，
不需要文件权限。

视图返回的是「列表 + 详情 + 分类」的结构：

* 每项带 ``detail``（描述、字段、链接、PDF 下载、编译配置），宿主点开卡片后展示；
* 每项带 ``facets``，宿主据此做类型/学科/课程的逐级筛选；
* ``note`` 里带 PDF 数量、作者与 Star（Star 由 GitHub 仓库页抓取并缓存）。
"""

from __future__ import annotations

import logging
import re

from . import catalog, resolver, search, stars
from .models import Catalog, Entry

log = logging.getLogger("wsdock.hub.westlake_drawer")

_api = None
_catalog: Catalog | None = None
_error = ""

_KIND_LABEL = {
    "notes": "笔记",
    "course": "课程",
    "tool": "工具",
    "paper": "论文",
    "slides": "讲义",
    "book": "书",
    "path": "学习路径",
}
_BAD_SLUG = re.compile(r"[^0-9a-z一-鿿-]+")
_TERM = re.compile(
    r"^(\d{4})-(fall|spring|summer|winter)"
    r"(?:-(\d{4})-(fall|spring|summer|winter))?$", re.I)

_SUBJECT_ZH = {
    "mathematics": "数学", "physics": "物理", "chemistry": "化学",
    "biology": "生物", "computer science": "计算机科学",
    "clinical medicine": "临床医学", "materials science": "材料科学",
    "electronic information": "电子信息",
    "general education": "通识", "language": "语言",
    "artificial intelligence": "人工智能",
}


def _targets(cat: Catalog | None) -> list[tuple[str, str, str]]:
    if cat is None:
        return []
    return [(entry.repo.strip(), entry.path.strip(), entry.kind or "")
            for entry in cat.entries if entry.repo.strip()]


def _repo_ok(repo: str) -> bool:
    return repo.count("/") == 1 and all(repo.split("/"))


def _author(entry: Entry) -> str:
    repo = (entry.repo or "").strip()
    return repo.split("/")[0] if _repo_ok(repo) else ""


def _github_url(entry: Entry) -> str:
    repo = (entry.repo or "").strip()
    return "https://github.com/" + repo if _repo_ok(repo) else ""


def _subject_label(label: str) -> str:
    return _SUBJECT_ZH.get((label or "").strip().lower(), label)


def _format_term(term: str) -> str:
    """``2025-fall-2026-spring`` → ``2025 Fall – 2026 Spring``，与站点一致。"""
    probe = (term or "").strip()
    match = _TERM.match(probe)
    if not match:
        if probe.lower() == "undated":
            return "Undated"
        return probe
    first = "%s %s" % (match.group(1), match.group(2).capitalize())
    if match.group(3):
        return "%s – %s %s" % (first, match.group(3), match.group(4).capitalize())
    return first


def _slugify(text: str) -> str:
    probe = (text or "").strip().lower().replace(" ", "-").replace("_", "-")
    probe = _BAD_SLUG.sub("-", probe).strip("-")
    return probe or "other"


def _subject_slugs(cat: Catalog) -> dict[str, str]:
    out: dict[str, str] = {}
    for subject in cat.subjects:
        for label in (subject.slug, subject.label, subject.label_zh):
            if label:
                out[label.strip().lower()] = subject.slug
    # 旧版 search-index 没有 subjects 数组，从条目里的学科名补出来。
    for entry in cat.entries:
        label = (entry.subject or "").strip()
        if not label:
            continue
        if entry.subject_slug:
            out.setdefault(label.lower(), entry.subject_slug)
        else:
            out.setdefault(label.lower(), _slugify(label))
    return out


def _pdf_name(entry: Entry, label: str) -> str:
    stem = "%s - %s" % (entry.title, label or "PDF")
    return stem[:110].rstrip(" .") + ".pdf"


def _downloads(entry: Entry) -> list[dict]:
    """笔记集自带的 PDF：站内镜像优先（校园网内快），GitHub 原文兜底。"""
    out: list[dict] = []
    for pdf in entry.pdfs:
        if pdf.status and pdf.status != "ready":
            continue
        mirror = pdf.absolute_preview
        if not mirror and not pdf.url:
            continue
        out.append({
            "label": pdf.label,
            "url": mirror or pdf.url,
            "fallback": pdf.url if mirror else "",
            "name": _pdf_name(entry, pdf.label),
        })
    return out[:8]


def _entry_item(entry: Entry, info_map: dict[str, dict],
                subject_slugs: dict[str, str]) -> dict:
    repo = (entry.repo or "").strip()
    info = info_map.get(repo) or {}
    author = str(info.get("author") or "").strip() or _author(entry)
    kind_label = _KIND_LABEL.get(entry.kind, entry.kind or "资料")
    stars_count = info.get("stars") if repo else None

    subject_label = _subject_label(entry.subject)
    subject_slug = (entry.subject_slug
                    or subject_slugs.get((entry.subject or "").strip().lower(), ""))
    course_title = (entry.course or "").strip()
    if entry.kind and entry.kind != "notes":
        # 工具不是课程资源，站点也只把它们挂在「Tools」下面。
        course_title = ""
    course_slug = (entry.course_slug
                   or (_slugify(course_title) if course_title else ""))
    course = course_title
    if course and course.casefold() == (entry.title or "").strip().casefold():
        course = ""                     # 标题已经写了课程名，副标题不再重复
    term = _format_term(entry.term)
    # 副标题按 Drawer 的字段顺序：学期 · 作者；学科由分组标题承担，不再重复。
    if entry.kind == "notes":
        bits = [course, term, author]
    else:
        bits = [entry.description, author]
    subtitle = " · ".join(dict.fromkeys(bit for bit in bits if bit))
    subtitle = subtitle or entry.description or repo

    note_bits = [kind_label]
    ready = [pdf for pdf in entry.pdfs
             if not pdf.status or pdf.status == "ready"]
    if ready:
        note_bits.append("%d PDF" % len(ready))
    if stars_count is not None:
        note_bits.append("★ %d" % stars_count)
    note = " · ".join(note_bits)

    fields: list[list[str]] = []
    if subject_label:
        fields.append(["学科", subject_label])
    if course:
        fields.append(["所属课程", course])
    if term:
        fields.append(["学期", term])
    if author:
        fields.append(["作者", author])
    if stars_count is not None:
        fields.append(["Star", str(stars_count)])
    if repo:
        fields.append(["仓库", repo])

    drawer_url = resolver.external_url(entry.url)
    links = []
    github = _github_url(entry)
    if github:
        links.append({"label": "在 GitHub 打开", "url": github})
    if drawer_url:
        links.append({"label": "在 Drawer 打开", "url": drawer_url})

    docs = info.get("docs") or {}
    tabs = []
    if entry.kind == "notes" and info.get("repoOk") is not False:
        # 公开仓库按 Drawer 的四个页签排列；上游缺文件时明确写出来，
        # 不拿别的仓库内容顶替。私有仓库只有 notes-index 的概览。
        tabs = [
            {"id": "overview", "label": "概览",
             "markdown": docs.get("overview") or entry.description
                         or "（没有概览）"},
            {"id": "readme", "label": "README",
             "markdown": docs.get("readme")
                         or "上游仓库没有提供 README。"},
            {"id": "contributing", "label": "Contributing",
             "markdown": docs.get("contributing")
                         or "上游仓库没有提供 Contributing。"},
            {"id": "license", "label": "License",
             "markdown": docs.get("license")
                         or "上游仓库没有提供 License。"},
        ]
    elif entry.kind == "notes" and docs.get("overview"):
        tabs = [{"id": "overview", "label": "概览",
                 "markdown": docs["overview"]}]

    detail: dict = {
        "description": entry.description,
        "fields": fields,
        "links": links,
    }
    downloads = _downloads(entry)
    if downloads:
        detail["downloads"] = downloads
    if tabs:
        detail["tabs"] = tabs
    if entry.kind == "notes":
        if info_map.get(repo) is None:
            detail["notice"] = (
                "作者、README 等仍在后台读取；稍后点「刷新」查看。")
        elif info.get("repoOk") is False:
            detail["notice"] = (
                "这个仓库不是公开仓库，README / Contributing / License 无法读取。")

    item = {
        "title": entry.title,
        "subtitle": subtitle,
        "note": note,
        "stars": stars_count,
        "badge": kind_label,
        "url": drawer_url,
        "detail": detail,
        "search": " ".join(bit for bit in (
            entry.title, entry.subject, entry.course, term, entry.description,
            entry.description_zh, repo, author) if bit),
        "facets": {
            "kind": entry.kind or "other",
            "subject": subject_slug,
            "course": course_slug,
        },
    }
    if not drawer_url:
        item["subtitle"] = (subtitle + " · 链接不可用").strip(" ·")
    return item


def _path_item(path) -> dict:
    step = path.steps[0] if path.steps else None
    drawer_url = resolver.external_url(step.url) if step is not None else ""
    fields = [["类型", "学习路径"]]
    if path.keywords:
        fields.append(["关键词", " · ".join(path.keywords[:8])])
    links = ([{"label": "在 Drawer 打开", "url": drawer_url}]
             if drawer_url else [])
    return {
        "title": path.title_zh or path.title,
        "subtitle": path.summary or path.title,
        "note": "学习路径",
        "stars": None,
        "badge": "学习路径",
        "url": drawer_url,
        "detail": {
            "description": path.summary or path.title,
            "fields": fields,
            "links": links,
        },
        "facets": {"kind": "path", "subject": ""},
    }


def activate(api) -> None:
    global _api, _catalog, _error
    _api = api
    _catalog = catalog.peek(api)
    _error = ""
    if _catalog is not None:
        stars.start(api, _targets(_catalog))


def _ensure(api) -> Catalog | None:
    """取数据：缓存优先；没有/过期才联网。失败返回旧缓存或 None。"""
    global _catalog, _error
    try:
        _catalog = catalog.load(api)
        _error = ""
        stars.start(api, _targets(_catalog))
        return _catalog
    except Exception as exc:
        _error = str(exc) or type(exc).__name__
        log.warning("Drawer 同步失败：%s", _error)
        return _catalog


def _facets(cat: Catalog, items: list[dict]) -> list[dict]:
    kinds = []
    seen = set()
    for item in items:
        kind = (item.get("facets") or {}).get("kind")
        if kind and kind not in seen:
            seen.add(kind)
            kinds.append(kind)
    kinds.sort(key=lambda value: (value != "path", value))
    kind_options = [{"value": kind,
                     "label": _KIND_LABEL.get(kind, kind)}
                    for kind in kinds]
    # 学科选项按条目实际使用的 slug 生成：平台给了 subjectSlug 时，按学科名
    # slugify 会得到 mathematics，而条目里是 math，选中就变成 0 条。
    labels_by_slug = {subject.slug: (subject.label_zh or subject.label)
                      for subject in cat.subjects}
    subjects_seen: dict[str, str] = {}
    for entry in cat.entries:
        label = (entry.subject or "").strip()
        slug = entry.subject_slug or (_slugify(label) if label else "")
        if not slug:
            continue
        subjects_seen.setdefault(
            slug, labels_by_slug.get(slug) or _subject_label(label) or slug)
    subject_options = [{"value": slug, "label": title}
                       for slug, title in sorted(subjects_seen.items(),
                                                 key=lambda pair: pair[1])]
    # 课程是第二层：选了学科之后，宿主按 depends 只留下该学科的课程。
    courses: dict[str, str] = {}
    for entry in cat.entries:
        if entry.kind and entry.kind != "notes":
            continue
        title = (entry.course or "").strip()
        if not title:
            continue
        slug = entry.course_slug or _slugify(title)
        courses.setdefault(slug, title)
    course_options = [{"value": slug, "label": title}
                      for slug, title in sorted(courses.items(),
                                                key=lambda pair: pair[1])]
    facets = [
        {"id": "kind", "label": "类型", "options": kind_options},
        {"id": "subject", "label": "学科", "options": subject_options},
    ]
    if course_options:
        facets.append({"id": "course", "label": "所属课程",
                       "options": course_options, "depends": ["subject"]})
    return facets


def read_view(view_id: str) -> dict:
    if view_id not in ("catalog", "paths"):
        raise KeyError(view_id)
    if _api is None:
        return {"title": "知识库", "kind": "list", "items": [],
                "empty": "插件还没初始化"}
    cat = _ensure(_api)
    if cat is None:
        return {
            "title": "知识库",
            "kind": "list",
            "items": [],
            "empty": _error or "Drawer 暂时不可用；联网后重试",
        }
    stars.wait(2.0)                     # 首次打开给后台抓取一点时间
    info_map = stars.snapshot(_api)
    slugs = _subject_slugs(cat)
    if view_id == "paths":
        items = [_path_item(path) for path in cat.learning_paths]
        title = "学习路径"
    else:
        items = [_entry_item(entry, info_map, slugs) for entry in cat.entries]
        # 学习路径放在资料前面，用户不必先知道 Drawer 有这个概念。
        items = [_path_item(path) for path in cat.learning_paths] + items
        title = "知识库"
    if not items:
        empty = "Drawer 里还没有可显示的条目"
        if cat.legacy:
            empty += " · 正在使用 search-index 兼容数据"
        return {"title": title, "kind": "list", "items": [], "empty": empty}
    facets = _facets(cat, items) if view_id == "catalog" else []
    return {
        "title": title,
        "subtitle": "共 %d 项" % len(items),
        "kind": "list",
        "search": "搜索课程、笔记或作者…",
        "facets": facets,
        "items": items[:200],
        "updated": cat.generated_at or None,
    }


def run_command(command_id: str):
    if command_id != "refresh":
        raise KeyError(command_id)
    if _api is None:
        return {"ok": False, "message": "插件还没初始化"}
    try:
        cat = catalog.sync(_api)
    except Exception as exc:
        return {"ok": False, "message": "刷新失败：%s" % exc}
    stars.start(_api, _targets(cat))
    return {"ok": True, "message": "已刷新 %d 条资料" % len(cat.entries),
            "source": cat.source_url, "legacy": cat.legacy}


# ---------------------------------------------------------------- 供未来
# Host Service Registry 或其它消费者调用的纯数据接口；不返回模块/对象。
def search_resources(api, query: str, limit: int = 10) -> list[dict]:
    cat = catalog.load(api)
    info_map = stars.snapshot(api)
    slugs = _subject_slugs(cat)
    return [_entry_item(entry, info_map, slugs)
            for entry in search.search(cat, query, limit)]


def get_resource(api, resource_id: str) -> dict | None:
    cat = catalog.load(api)
    entry = resolver.resolve(cat, resource_id)
    if entry is None:
        return None
    return _entry_item(entry, stars.snapshot(api), _subject_slugs(cat))


def list_subjects(api) -> list[dict]:
    cat = catalog.load(api)
    return [{"slug": s.slug, "label": s.label, "labelZh": s.label_zh}
            for s in cat.subjects]


def learning_paths(api, goal: str | None = None, limit: int = 10) -> list[dict]:
    cat = catalog.load(api)
    return [_path_item(path) for path in search.match_paths(cat, goal, limit)]
