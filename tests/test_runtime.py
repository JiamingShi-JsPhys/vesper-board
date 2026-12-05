"""插件运行时：清单声明、下载校验、安全解压与登记。"""

from __future__ import annotations

import hashlib
import io
import threading
import zipfile
from pathlib import Path

import pytest
import requests

from wsdock import paths, vault
from wsdock.hub import runtime
from wsdock.hub.manifest import ManifestError, Requirement, parse

API = "https://api.github.com/repos/example/tool/releases/latest"
DL = "https://github.com/x/Tool-2.5.0-win-Portable.zip"
DL_ARM = "https://github.com/x/Tool-2.5.0-win-arm64-Portable.zip"
SUMS = "https://github.com/x/Tool-2.5.0-SHA256SUMS.txt"


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "root_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def _req(**kw) -> Requirement:
    raw = {"id": "tool", "provider": "github", "repo": "example/tool",
           "asset": "Tool-*-win-Portable.zip",
           "checksums": "Tool-*-SHA256SUMS.txt",
           "exe": "tool-cli.exe"}
    raw.update(kw)
    return parse({"id": "demo.convert", "requires": [raw]}).requires[0]


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    return buf.getvalue()


class _Resp:
    def __init__(self, *, status: int = 200, data=None, content: bytes = b"",
                 text: str = "", url: str = "", headers=None) -> None:
        self.status_code = status
        self._json = data
        self._content = content or text.encode("utf-8")
        self._text = text
        self.url = url
        self.headers = dict(headers or {})
        if self._content:
            self.headers.setdefault("Content-Length", str(len(self._content)))
        self.closed = False

    @property
    def is_redirect(self) -> bool:
        return self.status_code in (301, 302, 303, 307, 308)

    def close(self) -> None:
        self.closed = True

    def json(self):
        if self._json is None:
            raise ValueError("不是 JSON")
        return self._json

    @property
    def text(self) -> str:
        return self._text

    def iter_content(self, size: int):
        for start in range(0, len(self._content), size):
            yield self._content[start:start + size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Session:
    def __init__(self, routes: dict[str, _Resp]) -> None:
        self.routes = routes
        self.headers: dict[str, str] = {}

    def get(self, url: str, **_kw):
        if url not in self.routes:
            raise requests.RequestException("没有这条路由：%s" % url)
        return self.routes[url]


def _wire(monkeypatch, payload: bytes, *, digest: str = "",
          extra_assets: list[dict] | None = None) -> list[tuple[int, int]]:
    """把 GitHub API、下载、校验清单三条请求都换成内存响应。"""
    digest = digest or hashlib.sha256(payload).hexdigest()
    assets = [
        {"name": "Tool-2.5.0-win-Portable.zip",
         "browser_download_url": DL},
        {"name": "Tool-2.5.0-SHA256SUMS.txt",
         "browser_download_url": SUMS},
    ] + list(extra_assets or [])
    routes = {
        API: _Resp(data={"assets": assets}),
        DL: _Resp(content=payload),
        SUMS: _Resp(text="%s  Tool-2.5.0-win-Portable.zip\n" % digest),
    }
    events: list[tuple[int, int]] = []
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))
    return events


def test_prepare_installs_and_records(data, monkeypatch):
    payload = _zip({"tool-cli.exe": b"MZ", "lib.dll": b"x"})
    events = _wire(monkeypatch, payload, extra_assets=[
        {"name": "Tool-2.5.0-win-arm64-Portable.zip",
         "browser_download_url": DL_ARM},
    ])
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    path = runtime.prepare(_req(),
                           on_progress=lambda d, t: events.append((d, t)))

    assert path.is_file() and path.read_bytes() == b"MZ"
    assert path.parent.name == "tool"
    assert runtime.record("tool")["version"] == "2.5.0"
    # 记录里的声明者是 demo.convert；不报自己的身份就取不到文件（fail-closed）。
    assert runtime.executable("tool", owner="demo.convert") == path
    assert runtime.executable("tool") is None
    assert runtime.version_of("tool") == "2.5.0"
    # 下载的压缩包用完就删，不在用户目录里留 170 MB 垃圾。
    assert not list((runtime.base_dir() / ".cache").glob("*.zip"))
    # 命中了 arm64 与 x64 两个资源，必须选名字更短的 x64 包。
    assert events[0] == (0, len(payload))
    assert events[-1] == (len(payload), len(payload))


def test_prepare_rejects_bad_digest(data, monkeypatch):
    payload = _zip({"tool-cli.exe": b"MZ"})
    _wire(monkeypatch, payload, digest="0" * 64)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="校验不通过"):
        runtime.prepare(_req())
    assert not (runtime.base_dir() / "tool").exists()
    assert not list((runtime.base_dir() / ".staging").glob("tool"))


def test_prepare_rejects_zip_slip(data, monkeypatch):
    payload = _zip({"tool-cli.exe": b"MZ", "../evil.txt": b"x"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="不安全的路径"):
        runtime.prepare(_req())
    assert not (runtime.base_dir() / "evil.txt").exists()
    assert not (runtime.base_dir() / "tool").exists()


def test_prepare_rejects_symlink(data, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as bundle:
        bundle.writestr("tool-cli.exe", b"MZ")
        link = zipfile.ZipInfo("link")
        link.external_attr = 0o120777 << 16
        bundle.writestr(link, "")
    _wire(monkeypatch, buf.getvalue())
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="符号链接"):
        runtime.prepare(_req())


def test_prepare_rolls_back_when_probe_fails(data, monkeypatch):
    payload = _zip({"tool-cli.exe": b"MZ"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "")

    with pytest.raises(runtime.PrepareError, match="没有回应"):
        runtime.prepare(_req())
    assert not (runtime.base_dir() / "tool").exists()
    assert runtime.executable("tool") is None


def test_prepare_reports_missing_exe(data, monkeypatch):
    payload = _zip({"other.exe": b"MZ"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="没有找到"):
        runtime.prepare(_req())


def test_prepare_falls_back_to_release_page(data, monkeypatch):
    """API 被限流（共享出口 IP 常见）时，改从发布页拿资源列表。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    digest = hashlib.sha256(payload).hexdigest()
    tag_page = "https://github.com/example/tool/releases/tag/v2.5.0"
    assets_page = ("https://github.com/example/tool/"
                   "releases/expanded_assets/v2.5.0")
    html = (
        '<a href="/example/tool/releases/download/v2.5.0/'
        'Tool-2.5.0-win-Portable.zip">x</a>'
        '<a href="/example/tool/releases/download/v2.5.0/'
        'Tool-2.5.0-SHA256SUMS.txt">y</a>'
    )
    routes = {
        API: _Resp(status=403),
        "https://github.com/example/tool/releases/latest":
            _Resp(url=tag_page),
        assets_page: _Resp(text=html),
        "https://github.com/example/tool/releases/download/v2.5.0/"
        "Tool-2.5.0-win-Portable.zip": _Resp(content=payload),
        "https://github.com/example/tool/releases/download/v2.5.0/"
        "Tool-2.5.0-SHA256SUMS.txt":
            _Resp(text="%s  Tool-2.5.0-win-Portable.zip\n" % digest),
    }
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    path = runtime.prepare(_req())
    assert path.is_file()
    assert runtime.record("tool")["source"].endswith(
        "/v2.5.0/Tool-2.5.0-win-Portable.zip")


def test_prepare_reports_unreachable_api(data, monkeypatch):
    class _Broken:
        headers: dict[str, str] = {}

        def get(self, url, **_kw):
            raise requests.RequestException("接不上")

    monkeypatch.setattr(runtime, "_session", lambda: _Broken())
    with pytest.raises(runtime.PrepareError, match="连不上 GitHub"):
        runtime.prepare(_req())


def test_executable_ignores_escape(data):
    root = runtime.base_dir() / "tool"
    root.mkdir(parents=True)
    (root / "installed.json").write_text(
        '{"exe": "../../outside.exe"}', encoding="utf-8")
    assert runtime.executable("tool") is None


def test_record_survives_broken_json(data):
    root = runtime.base_dir() / "tool"
    root.mkdir(parents=True)
    (root / "installed.json").write_text("{oops", encoding="utf-8")
    assert runtime.record("tool") == {}
    assert runtime.executable("tool") is None


# ------------------------------------------------------------------ 供应链
def test_prepare_requires_digest_when_manifest_has_no_checksums(data, monkeypatch):
    """没有独立摘要就不该解压并执行——缺省不是「跳过校验」。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="校验摘要"):
        runtime.prepare(_req(checksums=""))
    assert not (runtime.base_dir() / "tool").exists()


def test_prepare_prefers_pinned_digest(data, monkeypatch):
    """清单钉死的 sha256 优先：发布页的清单被换掉也照旧按钉的值校验。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    digest = hashlib.sha256(payload).hexdigest()
    _wire(monkeypatch, payload, digest="0" * 64)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    path = runtime.prepare(_req(sha256=digest))
    assert path.is_file()


def test_prepare_refuses_redirect_off_github(data, monkeypatch):
    """下载 302 到第三方主机必须拒绝，不能跟着过去。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    digest = hashlib.sha256(payload).hexdigest()
    routes = {
        API: _Resp(data={"assets": [
            {"name": "Tool-2.5.0-win-Portable.zip",
             "browser_download_url": DL},
            {"name": "Tool-2.5.0-SHA256SUMS.txt",
             "browser_download_url": SUMS},
        ]}),
        DL: _Resp(status=302, headers={
            "Location": "https://evil.example/Tool-2.5.0-win-Portable.zip"}),
        SUMS: _Resp(text="%s  Tool-2.5.0-win-Portable.zip\n" % digest),
    }
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))

    with pytest.raises(runtime.PrepareError, match="GitHub 之外的主机"):
        runtime.prepare(_req())
    assert not (runtime.base_dir() / "tool").exists()


def test_prepare_refuses_redirect_downgrade(data, monkeypatch):
    """302 到 http 等同于把「只走 https」作废。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    digest = hashlib.sha256(payload).hexdigest()
    routes = {
        API: _Resp(data={"assets": [
            {"name": "Tool-2.5.0-win-Portable.zip",
             "browser_download_url": DL},
            {"name": "Tool-2.5.0-SHA256SUMS.txt",
             "browser_download_url": SUMS},
        ]}),
        DL: _Resp(status=302, headers={
            "Location": "http://github.com/x/Tool-2.5.0-win-Portable.zip"}),
        SUMS: _Resp(text="%s  Tool-2.5.0-win-Portable.zip\n" % digest),
    }
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))

    with pytest.raises(runtime.PrepareError, match="不是 https"):
        runtime.prepare(_req())


def test_prepare_rejects_oversized_checksums(data, monkeypatch):
    """清单边读边限，不能先整份读进内存。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    routes = {
        API: _Resp(data={"assets": [
            {"name": "Tool-2.5.0-win-Portable.zip",
             "browser_download_url": DL},
            {"name": "Tool-2.5.0-SHA256SUMS.txt",
             "browser_download_url": SUMS},
        ]}),
        SUMS: _Resp(text="a" * (runtime.MAX_CHECKSUMS + 10)),
    }
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))

    with pytest.raises(runtime.PrepareError, match="校验清单太大"):
        runtime.prepare(_req())


def test_prepare_honours_exclude(data, monkeypatch):
    """arm64 包名更短；清单写了 exclude 就必须按清单排除。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    digest = hashlib.sha256(payload).hexdigest()
    arm = "https://github.com/x/Tool-arm64-Portable.zip"
    routes = {
        API: _Resp(data={"assets": [
            {"name": "Tool-arm64-Portable.zip", "browser_download_url": arm},
            {"name": "Tool-2.5.0-win-Portable.zip",
             "browser_download_url": DL},
            {"name": "Tool-2.5.0-SHA256SUMS.txt",
             "browser_download_url": SUMS},
        ]}),
        DL: _Resp(content=payload),
        SUMS: _Resp(text="%s  Tool-2.5.0-win-Portable.zip\n" % digest),
    }
    monkeypatch.setattr(runtime, "_session", lambda: _Session(routes))
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    path = runtime.prepare(_req(asset="Tool-*-Portable.zip",
                                exclude=["*arm64*"]))
    assert path.is_file()
    assert runtime.record("tool")["source"] == DL


def test_prepare_refuses_concurrent_run(data, monkeypatch):
    """同一个依赖不允许两路同时准备，否则会抢同一个暂存目录。"""
    requirement = _req()
    lock = runtime._lock_for(requirement.id)
    assert lock.acquire(blocking=False)
    try:
        with pytest.raises(runtime.PrepareError, match="正在准备中"):
            runtime.prepare(requirement)
    finally:
        lock.release()


def test_prepare_cancels_before_download(data, monkeypatch):
    payload = _zip({"tool-cli.exe": b"MZ"})
    _wire(monkeypatch, payload)
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(runtime.Cancelled):
        runtime.prepare(_req(), cancel=cancel)
    assert not (runtime.base_dir() / "tool").exists()
    assert not list((runtime.base_dir() / ".cache").glob("*.zip"))


def test_prepare_refuses_to_take_over_other_plugins_runtime(data, monkeypatch):
    """运行时目录按 id 全局共享：别的插件装过的东西不能被顶掉。"""
    payload = _zip({"tool-cli.exe": b"MZ"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")
    runtime.prepare(_req())

    other = parse({"id": "other.convert", "requires": [{
        "id": "tool", "repo": "a/b", "asset": "*.zip",
        "exe": "tool-cli.exe"}]}).requires[0]
    with pytest.raises(runtime.PrepareError, match="已被插件"):
        runtime.prepare(other)
    assert runtime.record("tool")["owner"] == "demo.convert"


def test_prepare_rejects_reserved_device_name(data, monkeypatch):
    """`CON.txt` 在 Windows 上同样打不开，只判整段会漏掉它。"""
    payload = _zip({"tool-cli.exe": b"MZ", "CON.txt": b"x"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    with pytest.raises(runtime.PrepareError, match="保留名"):
        runtime.prepare(_req())


def test_prepare_copies_when_rename_is_blocked(data, monkeypatch):
    """改名被安全软件拦下时要降级成复制，而不是整个安装失败（本机实况）。"""
    payload = _zip({"tool-cli.exe": b"MZ", "sub/lib.dll": b"x"})
    _wire(monkeypatch, payload)
    monkeypatch.setattr(runtime, "_probe", lambda exe, args: "2.5.0")

    real = Path.rename

    def blocked(self, target):
        if Path(target).name == "tool":
            raise PermissionError("被拦下了")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", blocked)

    path = runtime.prepare(_req())
    assert path.is_file()
    assert (path.parent / "sub" / "lib.dll").read_bytes() == b"x"
    assert runtime.record("tool")["version"] == "2.5.0"


# ------------------------------------------------------------------ 清单
def test_requires_parsed():
    manifest = parse({"id": "demo.convert", "requires": [{
        "id": "tool", "name": "Tool", "repo": "a/b", "asset": "*.zip",
        "exe": "**/tool-cli.exe", "platforms": ["win"],
    }]})
    req = manifest.requires[0]
    assert (req.id, req.name, req.provider) == ("tool", "Tool", "github")
    assert req.probe == ("version",)
    assert req.platforms == ("win",)
    # 记住是谁声明的：运行时目录是全局的，跨插件顶替要靠它挡。
    assert req.owner == "demo.convert"


@pytest.mark.parametrize("exe", [
    "../tool-cli.exe", "/usr/bin/tool", "C:/Tool/tool-cli.exe",
    "cli\\tool-cli.exe:payload", "",
])
def test_requires_rejects_bad_exe(exe):
    with pytest.raises(ManifestError):
        parse({"id": "demo.convert", "requires": [
            {"id": "tool", "repo": "a/b", "asset": "*.zip", "exe": exe}]})


@pytest.mark.parametrize("raw", [
    {"id": "tool", "repo": "no-slash", "asset": "*.zip",
     "exe": "tool-cli.exe"},
    {"id": "tool", "repo": "a/b", "exe": "tool-cli.exe"},
    {"id": "tool", "provider": "ftp", "url": "ftp://x/y.zip",
     "exe": "tool-cli.exe"},
    {"id": "tool", "provider": "url", "url": "http://x/y.zip",
     "exe": "tool-cli.exe"},
    {"id": "tool", "repo": "a/b", "asset": "*.zip",
     "exe": "tool-cli.exe", "platforms": ["beos"]},
    {"id": "tool", "repo": "a/b", "asset": "*.zip",
     "exe": "tool-cli.exe", "sha256": "xyz"},
    # Windows 会忽略末尾的点和空格：`tool.` 和 `tool` 是同一个目录。
    {"id": "tool.", "repo": "a/b", "asset": "*.zip",
     "exe": "tool-cli.exe"},
    # exclude 只能是文件名模式，不能带路径分隔符。
    {"id": "tool", "repo": "a/b", "asset": "*.zip",
     "exe": "tool-cli.exe", "exclude": ["../x"]},
])
def test_requires_rejects_bad_values(raw):
    with pytest.raises(ManifestError):
        parse({"id": "demo.convert", "requires": [raw]})


def test_requires_rejects_duplicate_id():
    item = {"id": "tool", "repo": "a/b", "asset": "*.zip",
            "exe": "tool-cli.exe"}
    with pytest.raises(ManifestError, match="重复"):
        parse({"id": "demo.convert", "requires": [item, dict(item)]})


def test_requires_defaults_to_empty():
    assert parse({"id": "demo.plugin"}).requires == ()


def test_executable_requires_declaring_owner(tmp_path, monkeypatch):
    """运行时目录可以共享，但只有声明它的插件能拿到可执行文件。"""
    exe = tmp_path / "demo" / "bin" / "tool.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(runtime, "base_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "record",
                        lambda rid: {"exe": "bin/tool.exe", "owner": "plugin.a"})

    assert runtime.executable("demo", owner="plugin.a") == exe
    assert runtime.executable("demo", owner="plugin.b") is None
    # 有声明者的目录不再「谁都能用」：不报身份一样拒绝。
    assert runtime.executable("demo") is None


def test_executable_accepts_record_without_owner(tmp_path, monkeypatch):
    """早期记录没有 owner：按「无人认领」处理，不该判成不可用。"""
    exe = tmp_path / "demo" / "bin" / "tool.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(runtime, "base_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "record",
                        lambda rid: {"exe": "bin/tool.exe"})

    assert runtime.executable("demo", owner="plugin.a") == exe