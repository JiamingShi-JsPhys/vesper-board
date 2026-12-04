"""Westlake Drawer 知识库插件。

只读、离线优先：缓存由宿主加密 KV 管理；首次打开没有缓存时才访问
``westlake-drawer.github.io``。不持有任何认证凭据，不需要文件权限。

视图返回的是「列表 + 详情 + 分类」的结构：

* 每项带 ``detail``（描述、字段、链接、编译配置），宿主点开卡片后展示；
* 每项带 ``facets``，宿主据此做类型/学科筛选；
* ``note`` 里带作者与 Star（Star 由 GitHub 仓库页抓取并缓存）。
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
        if label:
            out.setdefault(label.lower(), _slugify(label))
    return out


def _entry_item(entry: Entry, info_map: dict[str, dict],
                subject_slugs: dict[str, str]) -> dict:
    repo = (entry.repo or "").strip()
    info = info_map.get(repo) or {}
    author = str(info.get("author") or "").strip() or _author(entry)
    kind_label = _KIND_LABEL.get(entry.kind, entry.kind or "资料")
    stars_count = info.get("stars") if repo else None

    subject_label = _subject_label(entry.subject)
    course = (entry.course or "").strip()
    if course.casefold() == (entry.title or "").strip().casefold():
        course = ""                     # 标题已经写了课程名，副标题不再重复
    bits = [subject_label, course, author]
    subtitle = " · ".join(dict.fromkeys(bit for bit in bits if bit))
    subtitle = subtitle or entry.description or repo

    note_bits = [kind_label]
    if stars_count is not None:
        note_bits.append("★ %d" % stars_count)
    note = " · ".join(note_bits)

    fields: list[list[str]] = []
    if author:
        fields.append(["作者", author])
    if stars_count is not None:
        fields.append(["Star", str(stars_count)])
    if repo:
        fields.append(["仓库", repo])
    if subject_label:
        fields.append(["学科", subject_label])
    if course:
        fields.append(["课程", course])
    if entry.term:
        fields.append(["学期", entry.term])
    if entry.path:
        fields.append(["路径", entry.path])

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
    if tabs:
        detail["tabs"] = tabs
    if entry.kind == "notes":
        if info_map.get(repo) is None:
            detail["notice"] = (
                "作者、README 等仍在后台读取；稍后点「刷新」查看。")
        elif info.get("repoOk") is False:
            detail["notice"] = (
                "这个仓库不是公开仓库，README / Contributing / License 无法读取。")
    if entry.kind == "notes" and _repo_ok(repo):
        # 笔记仓库大多只提交 LaTeX 源码；宿主据此下载源码并在本机编译 PDF。
        detail["compile"] = {"repo": repo, "name": entry.title}

    item = {
        "title": entry.title,
        "subtitle": subtitle,
        "note": note,
        "stars": stars_count,
        "badge": kind_label,
        "url": drawer_url,
        "detail": detail,
        "search": " ".join(bit for bit in (
            entry.title, entry.subject, entry.course, entry.description,
            repo, author) if bit),
        "facets": {
            "kind": entry.kind or "other",
            "subject": subject_slugs.get(entry.subject.strip().lower(), ""),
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
    if cat.subjects:
        subject_options = [{"value": subject.slug,
                            "label": subject.label_zh or subject.label}
                           for subject in cat.subjects]
    else:
        labels: dict[str, str] = {}
        for entry in cat.entries:
            label = (entry.subject or "").strip()
            if label:
                labels.setdefault(label.lower(), label)
        subject_options = [{"value": _slugify(label),
                            "label": _subject_label(label)}
                           for _, label in sorted(labels.items(),
                                                  key=lambda pair: pair[1])]
    return [
        {"id": "kind", "label": "类型", "options": kind_options},
        {"id": "subject", "label": "学科", "options": subject_options},
    ]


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
            empty += "（正在使用 search-index 兼容数据）"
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
