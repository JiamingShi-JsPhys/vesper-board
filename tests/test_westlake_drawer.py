"""Westlake Drawer 插件：Catalog 校验、缓存、搜索与视图。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from wsdock.hub.manifest import load_file

FIXTURE = Path(__file__).parent / "fixtures" / "drawer" / "catalog.json"
PLUGIN_DIR = (Path(__file__).parents[1]
              / "wsdock" / "hub" / "catalog" / "westlake_drawer")
PACKAGE_DIR = PLUGIN_DIR / "westlake_drawer"


def _load_package():
    """catalog/ 是数据目录，不是 Python 包；按包方式加载插件做单元测试。"""
    import importlib
    import importlib.util
    import sys

    name = "westlake_drawer_test"
    spec = importlib.util.spec_from_file_location(
        name, PACKAGE_DIR / "__init__.py",
        submodule_search_locations=[str(PACKAGE_DIR)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_pkg = _load_package()
drawer_catalog = __import__(_pkg.__name__ + ".catalog", fromlist=["*"])
models = __import__(_pkg.__name__ + ".models", fromlist=["*"])
plugin = __import__(_pkg.__name__ + ".plugin", fromlist=["*"])
resolver = __import__(_pkg.__name__ + ".resolver", fromlist=["*"])
search = __import__(_pkg.__name__ + ".search", fromlist=["*"])
stars_mod = __import__(_pkg.__name__ + ".stars", fromlist=["*"])


@pytest.fixture(autouse=True)
def _no_star_network(monkeypatch):
    """Star 抓取走后台线程；测试里关掉，保持离线与确定性。"""
    monkeypatch.setattr(plugin.stars, "start", lambda *a, **k: None)
    monkeypatch.setattr(plugin.stars, "wait", lambda *a, **k: None)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, status: int, body: str = "", url: str = "") -> None:
        self.status = status
        self._body = body
        self.url = url
        self.truncated = False
        self.content_type = "application/json"

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        return json.loads(self._body)


class FakeAPI:
    def __init__(self, responses=None) -> None:
        self.responses = dict(responses or {})
        self.store = {}
        self.calls: list[str] = []
        self.logs: list[str] = []

    def get(self, url, params=None, headers=None, timeout=15):
        self.calls.append(url)
        if url in self.responses:
            value = self.responses[url]
            if isinstance(value, Exception):
                raise value
            if isinstance(value, FakeResponse):
                return value
            return FakeResponse(200, json.dumps(value), url)
        return FakeResponse(404, "", url)

    def store_get(self, key, default=None):
        return self.store.get(key, default)

    def store_set(self, key, value, ttl=None):
        self.store[key] = value

    def store_delete(self, key):
        self.store.pop(key, None)

    def log(self, message):
        self.logs.append(message)


def _cached(api: FakeAPI, cat: models.Catalog) -> None:
    api.store[drawer_catalog.CACHE_KEY] = cat.to_dict()
    api.store[drawer_catalog.SYNC_KEY] = {
        "lastSuccess": 2 ** 31 - 1,       # 永远新鲜
        "status": "success",
    }


def test_manifest_is_builtin_and_read_only():
    manifest = load_file(PLUGIN_DIR / "manifest.toml")
    assert manifest.id == "westlake.drawer"
    assert manifest.kind == "inproc"
    assert manifest.permissions.network == (
        "westlake-drawer.github.io", "github.com",
        "raw.githubusercontent.com")
    assert manifest.permissions.write == ()
    assert manifest.permissions.files == "none"
    assert [v.id for v in manifest.views] == ["catalog"]
    assert [c.id for c in manifest.commands] == ["refresh"]


def test_parse_catalog_normalizes_entries_and_paths():
    cat = models.parse_catalog(_fixture(), source_url="fixture")
    assert len(cat.entries) == 3
    assert len(cat.subjects) == 2
    assert len(cat.learning_paths) == 1
    entry = cat.entries[0]
    assert entry.id == "notes/physics/quantum-mechanics"
    assert entry.absolute_url == (
        "https://westlake-drawer.github.io/notes/physics/quantum-mechanics/")
    assert cat.learning_paths[0].steps[0].absolute_url.endswith(
        "/notes/math/linear-algebra/")


def test_legacy_search_index_is_accepted():
    data = {"generatedAt": "2026-12-04T00:00:00Z",
            "entries": _fixture()["entries"]}
    cat = models.parse_catalog(data, source_url="legacy", legacy=True)
    assert len(cat.entries) == 3
    assert cat.legacy is True
    assert cat.subjects == ()


def test_duplicate_ids_are_rejected():
    data = _fixture()
    data["entries"].append(dict(data["entries"][0]))
    with pytest.raises(models.CatalogError, match="重复"):
        models.parse_catalog(data)


def test_unsafe_urls_are_rejected():
    assert models._relative_url("https://evil.example/x") == ""
    assert models._relative_url("//evil.example/x") == ""
    assert models._relative_url("/notes/../secret") == ""
    assert models._relative_url("/notes/a?x=1") == ""
    data = _fixture()
    data["entries"][0]["url"] = "https://evil.example/x"
    cat = models.parse_catalog(data)
    assert all(entry.title != "Quantum Mechanics" for entry in cat.entries)


def test_search_prefers_title_and_course():
    cat = models.parse_catalog(_fixture())
    hits = search.search(cat, "quantum", 5)
    assert hits and hits[0].title == "Quantum Mechanics"
    assert search.search(cat, "linear algebra", 5)[0].title == "Linear Algebra"
    assert search.search(cat, "no-such-thing", 5) == []


def test_resolver_only_opens_drawer_urls():
    cat = models.parse_catalog(_fixture())
    entry = resolver.resolve(cat, "notes/physics/quantum-mechanics")
    assert entry is not None and entry.title == "Quantum Mechanics"
    assert resolver.resolve(cat, "/notes/math/linear-algebra/") is not None
    assert resolver.external_url("https://evil.example/x") == ""
    assert resolver.external_url("/notes/../secret") == ""
    assert resolver.is_drawer_url(entry.absolute_url)


def test_sync_uses_legacy_fallback_and_caches():
    api = FakeAPI({
        drawer_catalog.CATALOG_URL: FakeResponse(404),
        drawer_catalog.LEGACY_URL: FakeResponse(200, FIXTURE.read_text(encoding="utf-8")),
    })
    cat = drawer_catalog.sync(api)
    assert cat.legacy is True
    assert api.calls == [drawer_catalog.CATALOG_URL, drawer_catalog.LEGACY_URL]
    assert api.store[drawer_catalog.CACHE_KEY]["entries"][0]["title"] == "Quantum Mechanics"
    assert api.store[drawer_catalog.SYNC_KEY]["status"] == "success"


def test_fresh_cache_avoids_network():
    api = FakeAPI()
    _cached(api, models.parse_catalog(_fixture()))
    cat = drawer_catalog.load(api)
    assert len(cat.entries) == 3
    assert api.calls == []


def test_refresh_failure_keeps_old_cache():
    api = FakeAPI({
        drawer_catalog.CATALOG_URL: FakeResponse(503),
        drawer_catalog.LEGACY_URL: FakeResponse(503),
    })
    _cached(api, models.parse_catalog(_fixture()))
    api.store[drawer_catalog.SYNC_KEY]["lastSuccess"] = 0   # 过期
    cat = drawer_catalog.load(api)
    assert len(cat.entries) == 3
    assert api.store[drawer_catalog.SYNC_KEY]["status"] == "failed"


def test_read_view_lists_paths_then_resources():
    api = FakeAPI()
    _cached(api, models.parse_catalog(_fixture()))
    plugin.activate(api)
    payload = plugin.read_view("catalog")
    titles = [item["title"] for item in payload["items"]]
    assert titles[0] == "量子力学"
    assert "Quantum Mechanics" in titles
    assert all(item["url"].startswith("https://westlake-drawer.github.io/")
               for item in payload["items"] if item["url"])
    assert api.calls == []


def test_notes_items_offer_a_compile_action():
    """笔记详情的 compile.repo 指向仓库；工具不该出现编译按钮。"""
    api = FakeAPI()
    _cached(api, models.parse_catalog(_fixture()))
    plugin.activate(api)
    items = plugin.read_view("catalog")["items"]
    notes = [item for item in items if item["badge"] == "笔记"]
    tools = [item for item in items if item["badge"] == "工具"]
    assert notes and tools
    for item in notes:
        assert item["detail"]["compile"]["repo"].count("/") == 1
    for item in tools:
        assert "compile" not in item["detail"]


def test_items_carry_detail_author_stars_and_facets():
    api = FakeAPI()
    _cached(api, models.parse_catalog(_fixture()))
    plugin.activate(api)
    payload = plugin.read_view("catalog")
    item = next(one for one in payload["items"]
                if one["title"] == "Quantum Mechanics")
    detail = item["detail"]
    fields = dict(detail["fields"])
    assert fields["作者"] == "JieteXue"
    assert fields["仓库"] == "JieteXue/quantum-mechanics-notes"
    assert detail["links"][0]["label"] == "在 GitHub 打开"
    assert detail["links"][0]["url"] == (
        "https://github.com/JieteXue/quantum-mechanics-notes")
    assert item["facets"] == {"kind": "notes", "subject": "physics"}
    assert item["note"].startswith("笔记")
    assert item["subtitle"] == "物理 · JieteXue"   # 课程名与标题重复时不重复
    assert "notice" in detail                      # 元数据还没加载
    assert [facet["id"] for facet in payload["facets"]] == ["kind", "subject"]


def test_stars_parser_reads_github_counter():
    assert stars_mod.parse_stars('{"stargazerCount":42}') == 42
    assert stars_mod.parse_stars("nothing") is None


def test_frontmatter_and_mdx_cleanup():
    raw = """---
title: X
---
<ResourceFacts />
"""
    body = stars_mod.strip_frontmatter(raw)
    assert body.startswith("<ResourceFacts")
    cleaned = stars_mod.clean_markdown(
        """<Bi en="English" zh="中文" />
<ResourceFacts />
""")
    assert "中文" in cleaned
    assert "<Bi" not in cleaned and "<ResourceFacts" not in cleaned


def test_author_parser_reads_notes_index_label():
    text = """---
title: Quantum Mechanics
sidebar_label: 薛杰特
---
# X
"""
    assert stars_mod.parse_author(text) == "薛杰特"
    assert stars_mod.parse_author("no front matter") == ""


def test_read_view_syncs_when_no_cache():
    api = FakeAPI({
        drawer_catalog.CATALOG_URL: FakeResponse(404),
        drawer_catalog.LEGACY_URL: FakeResponse(200, FIXTURE.read_text(encoding="utf-8")),
    })
    plugin.activate(api)
    payload = plugin.read_view("catalog")
    assert len(payload["items"]) >= 4
    assert api.calls
    assert plugin.run_command("refresh")["ok"] is True


def test_service_helpers_return_json_data():
    api = FakeAPI()
    _cached(api, models.parse_catalog(_fixture()))
    assert plugin.search_resources(api, "quantum", 3)[0]["title"] == "Quantum Mechanics"
    assert plugin.get_resource(api, "tools/git")["title"] == "Git Handbook"
    assert plugin.list_subjects(api)[0]["slug"] == "physics"
    assert plugin.learning_paths(api, "quantum")[0]["title"] == "量子力学"
