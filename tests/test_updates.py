"""更新下载的离线测试：资产选择、URL 白名单、sha256 校验、取消。"""

from __future__ import annotations

import hashlib

import pytest

from wsdock.ui import updates


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _asset(data: bytes, name: str = "VesperBoard-1.1.0-beta.8-setup.exe"):
    return updates.UpdateAsset(
        name=name,
        url="https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/"
            "v1.1.0-beta.8/" + name,
        size=len(data), sha256=hashlib.sha256(data).hexdigest(),
        tag="v1.1.0-beta.8")


def test_pick_windows_asset_prefers_exact_installer():
    assets = [
        {"name": "VesperBoard-1.1.0-beta.8-setup.exe"},
        {"name": "VesperBoard-1.1.0-beta.8-win-x64.zip"},
    ]
    assert updates._pick_windows_asset(assets, "v1.1.0-beta.8") is assets[0]


def test_pick_windows_asset_refuses_ambiguous_set():
    assets = [{"name": "A-setup.exe"}, {"name": "B-setup.exe"}]
    assert updates._pick_windows_asset(assets, "1.0.0") is None


def test_pick_windows_asset_refuses_a_different_version():
    """只剩一个安装包也不行：名字里的版本对不上就是别的版本的包。"""
    assets = [{"name": "VesperBoard-1.0.1-setup.exe"}]
    assert updates._pick_windows_asset(assets, "1.1.0-beta.8") is None


def test_trusted_asset_url_pins_tag_and_name():
    url = ("https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/"
           "v1.1.0-beta.8/VesperBoard-1.1.0-beta.8-setup.exe")
    assert updates._trusted_asset_url(
        url, "v1.1.0-beta.8", "VesperBoard-1.1.0-beta.8-setup.exe")
    assert updates._trusted_asset_url(url)
    # 旧发布的同名资产：路径看着没问题，tag 不对就是降级重放。
    assert not updates._trusted_asset_url(url, "v1.0.1")
    assert not updates._trusted_asset_url(
        url, "", "VesperBoard-1.0.1-setup.exe")
    # 多出来的路径层级也算换了位置。
    assert not updates._trusted_asset_url(url + "/x", "v1.1.0-beta.8")


def test_trusted_urls_reject_lookalikes():
    good = ("https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/"
            "v1/setup.exe")
    assert updates._trusted_asset_url(good)
    for bad in (
        good.replace("https://", "http://"),
        good.replace("github.com", "github.com.evil.example"),
        good.replace("github.com", "user@github.com"),
        good.replace("JiamingShi-JsPhys/vesper-board", "attacker/repo"),
    ):
        assert not updates._trusted_asset_url(bad)
    assert updates._trusted_redirect_url(
        "https://objects.githubusercontent.com/x/y?sig=1")
    assert not updates._trusted_redirect_url("https://evil.example/setup.exe")
    # 端口也是边界：同一台机器的另一个服务同样能过证书校验。
    assert not updates._trusted_asset_url(good.replace("github.com", "github.com:8443"))
    assert not updates._trusted_redirect_url(
        "https://objects.githubusercontent.com:8443/x")
    # 畸形 IPv6 不该把线程带崩，只当不可信。
    assert not updates._trusted_asset_url("https://[::1")


def test_checksums_parse_digest_and_sums_file():
    digest = "A" * 64
    assert updates._digest_hex("sha256:" + digest) == digest.lower()
    assert updates._digest_hex("not-a-digest") == ""
    text = "%s  VesperBoard-1.0.0-setup.exe\n%s *other.exe\n" % (
        digest, "b" * 64)
    assert updates._parse_checksums(text, "VesperBoard-1.0.0-setup.exe") == digest.lower()
    assert updates._parse_checksums(text, "missing.exe") == ""


class _Resp:
    def __init__(self, data: bytes, url: str, status: int = 200) -> None:
        self._data = data
        self.url = url
        self.status_code = status
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size: int):
        for index in range(0, len(self._data), chunk_size):
            yield self._data[index:index + chunk_size]


class _Session:
    """替身会话：记录请求过的地址，按 handler 返回预置响应。"""

    def __init__(self, handler) -> None:
        self.headers = {}
        self.calls = []
        self._handler = handler

    def get(self, url, **kwargs):
        self.calls.append(url)
        return self._handler(url, **kwargs)

    def request(self, method, url, **kwargs):
        # `_get` 取安装包大小时走 HEAD，测试替身也要认这一支。
        self.calls.append((method, url))
        return self._handler(url, **kwargs)


def _fake_requests(monkeypatch, response):
    def get(url, **kwargs):
        return response

    session = _Session(get)
    monkeypatch.setattr(updates, "_session", lambda: session)
    return session


def _routed(monkeypatch, routes):
    def get(url, **kwargs):
        for suffix, resp in routes:
            if url.endswith(suffix):
                return resp
        return _JsonResp({}, 404)

    session = _Session(get)
    monkeypatch.setattr(updates, "_session", lambda: session)
    return session


def test_download_verifies_hash_and_writes_file(app, tmp_path, monkeypatch):
    data = b"installer-bytes" * 100
    asset = _asset(data)
    _fake_requests(monkeypatch, _Resp(data, asset.url))
    target = tmp_path / "setup.exe"
    thread = updates._DownloadUpdate(asset, target)
    results = []
    thread.done.connect(lambda ok, payload: results.append((ok, payload)))
    thread.run()
    assert results and results[-1][0] is True
    assert target.read_bytes() == data
    assert not (tmp_path / "setup.exe.part").exists()


def test_download_refuses_without_sha256(app, tmp_path, monkeypatch):
    data = b"x"
    asset = updates.UpdateAsset("setup.exe", "https://github.com/x", 1, "")
    _fake_requests(monkeypatch, _Resp(data, asset.url))
    thread = updates._DownloadUpdate(asset, tmp_path / "setup.exe")
    results = []
    thread.done.connect(lambda ok, payload: results.append((ok, payload)))
    thread.run()
    assert results and results[-1][0] is False
    assert "sha256" in results[-1][1]
    assert not (tmp_path / "setup.exe").exists()


def test_download_cancel_closes_handle_before_deleting_part(app, tmp_path, monkeypatch):
    """取消要留下干净的目录：Windows 上删一个还开着的文件会失败。"""
    data = b"installer-bytes" * 100
    asset = _asset(data)
    _fake_requests(monkeypatch, _Resp(data, asset.url))
    thread = updates._DownloadUpdate(asset, tmp_path / "setup.exe")
    thread.cancel()                     # 第一个分片就会看到取消标记
    results = []
    thread.done.connect(lambda ok, payload: results.append((ok, payload)))
    thread.run()
    assert results == [(False, "已取消")]
    assert not (tmp_path / "setup.exe").exists()
    assert not (tmp_path / "setup.exe.part").exists()


def test_download_deletes_file_on_hash_mismatch(app, tmp_path, monkeypatch):
    data = b"installer"
    asset = updates.UpdateAsset(
        "setup.exe",
        "https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/"
        "v1/setup.exe",
        len(data), "0" * 64)
    _fake_requests(monkeypatch, _Resp(data, asset.url))
    thread = updates._DownloadUpdate(asset, tmp_path / "setup.exe")
    results = []
    thread.done.connect(lambda ok, payload: results.append((ok, payload)))
    thread.run()
    assert results and results[-1][0] is False
    assert "校验失败" in results[-1][1]
    assert not (tmp_path / "setup.exe").exists()
    assert not (tmp_path / "setup.exe.part").exists()


class _JsonResp:
    def __init__(self, payload, status=200, body: bytes = b"{}") -> None:
        self._payload = payload
        self.status_code = status
        self.content = body
        self.text = body.decode("utf-8", "replace")
        self.headers = {}

    def json(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size: int):
        for index in range(0, len(self.content), chunk_size):
            yield self.content[index:index + chunk_size]


def test_release_assets_asks_for_the_v_prefixed_tag_first(app, monkeypatch):
    """仓库里的 tag 带 `v`，version.json 里不带：先按 `v` 拼一次。"""
    calls = []
    sha = "c" * 64
    release = {
        "tag_name": "v1.1.0-beta.8",
        "html_url": "https://github.com/JiamingShi-JsPhys/vesper-board/releases/tag/v1.1.0-beta.8",
        "assets": [{
            "name": "VesperBoard-1.1.0-beta.8-setup.exe",
            "size": 123,
            "digest": "sha256:" + sha,
            "browser_download_url": "https://github.com/JiamingShi-JsPhys/"
                                    "vesper-board/releases/download/v1.1.0-beta.8/"
                                    "VesperBoard-1.1.0-beta.8-setup.exe",
        }],
    }

    def get(url, *args, **kwargs):
        calls.append(url)
        return _JsonResp(release)

    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    monkeypatch.setattr(updates, "_session", lambda: _Session(get))
    thread = updates._ReleaseAssets("1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert calls == [updates.RELEASE_TAG_API + "v1.1.0-beta.8"]
    assert results and results[-1][0] is True
    info = results[-1][1]
    assert info.asset.sha256 == sha
    assert info.asset.size == 123
    assert info.asset.tag == "v1.1.0-beta.8"


def test_release_assets_falls_back_to_the_bare_tag(app, monkeypatch):
    """没有 `v` 前缀的仓库同样要能用：两个写法各试一次。"""
    calls = []
    release = {
        "tag_name": "1.1.0-beta.8",
        "html_url": "https://github.com/JiamingShi-JsPhys/vesper-board/releases/tag/1.1.0-beta.8",
        "assets": [{
            "name": "VesperBoard-1.1.0-beta.8-setup.exe",
            "size": 9,
            "digest": "sha256:" + "c" * 64,
            "browser_download_url": "https://github.com/JiamingShi-JsPhys/"
                                    "vesper-board/releases/download/1.1.0-beta.8/"
                                    "VesperBoard-1.1.0-beta.8-setup.exe",
        }],
    }

    def get(url, *args, **kwargs):
        calls.append(url)
        return _JsonResp({}, 404) if url.endswith("/v1.1.0-beta.8") else _JsonResp(release)

    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    monkeypatch.setattr(updates, "_session", lambda: _Session(get))
    thread = updates._ReleaseAssets("1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert calls[0].endswith("/v1.1.0-beta.8")
    assert calls[1].endswith("/1.1.0-beta.8")
    assert results and results[-1][0] is True
    assert results[-1][1].asset.tag == "1.1.0-beta.8"


def test_release_assets_reports_error_instead_of_staying_silent(app, monkeypatch):
    """响应结构不对时也必须发一次 done，否则按钮永远停在「正在准备下载…」。"""
    # 顶层是数组而不是对象：显式判类型拦下来，别让 `data.get` 抛。
    release = []
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    monkeypatch.setattr(updates, "_session",
                        lambda: _Session(lambda *a, **k: _JsonResp(release)))
    thread = updates._ReleaseAssets("1.1.0")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert len(results) == 1
    assert results[0][0] is False and results[0][1] is None
    assert "格式不对" in results[0][2]


def test_release_assets_survives_an_unexpected_exception(app, monkeypatch):
    """兜底那一层：`_lookup` 里任何没预料到的异常都要变成一次 done。"""

    def boom(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(updates._ReleaseAssets, "_lookup", boom)
    thread = updates._ReleaseAssets("1.1.0")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert len(results) == 1
    assert results[0][0] is False and results[0][1] is None
    assert "读取发布信息时出错" in results[0][2]


def test_release_assets_rejects_a_download_from_another_release(app, monkeypatch):
    """降级重放：地址指向旧发布的同名安装包，旧签名自洽，只能靠 tag 拦住。"""
    release = {
        "html_url": "https://github.com/JiamingShi-JsPhys/vesper-board/releases/tag/v1.1.0-beta.8",
        "assets": [{
            "name": "VesperBoard-1.1.0-beta.8-setup.exe",
            "size": 123,
            "digest": "sha256:" + "a" * 64,
            "browser_download_url": ("https://github.com/JiamingShi-JsPhys/"
                                     "vesper-board/releases/download/v1.0.1/"
                                     "VesperBoard-1.1.0-beta.8-setup.exe"),
        }],
    }
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    monkeypatch.setattr(updates, "_session",
                        lambda: _Session(lambda *a, **k: _JsonResp(release)))
    thread = updates._ReleaseAssets("1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is False
    assert "不可信" in results[-1][2]


def test_release_assets_rejects_a_tag_name_that_disagrees(app, monkeypatch):
    """按 tag 路径查、按响应体判：响应体里的标签对不上就不能用它的资产。"""
    release = {"tag_name": "v1.0.1", "assets": []}
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    monkeypatch.setattr(updates, "_session",
                        lambda: _Session(lambda *a, **k: _JsonResp(release)))
    thread = updates._ReleaseAssets("1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is False
    assert "不一致" in results[-1][2]


class _Redirect:
    def __init__(self, location: str) -> None:
        self.status_code = 302
        self.headers = {"Location": location}

    def close(self) -> None:
        pass


def test_get_rejects_redirect_to_unlisted_host(monkeypatch):
    """逐跳校验：302 到别的主机立刻失败，不能悄悄跟过去。"""
    session = _Session(lambda url, **k: _Redirect("https://evil.example/x.exe"))
    with pytest.raises(ValueError):
        updates._get(session, "https://github.com/a", timeout=1,
                     allowed=updates.DOWNLOAD_HOSTS)


def test_get_follows_redirect_inside_the_allowlist(monkeypatch):
    good = "https://objects.githubusercontent.com/x.exe"
    session = _Session(lambda url, **k: (
        _Redirect(good) if url.startswith("https://github.com/")
        else _Resp(b"ok", good)))
    resp = updates._get(session, "https://github.com/a", timeout=1,
                        allowed=updates.DOWNLOAD_HOSTS)
    assert resp.status_code == 200
    assert session.calls == ["https://github.com/a", good]


def test_read_capped_refuses_oversized_body():
    resp = _Resp(b"x" * 5000, "https://github.com/x")
    with pytest.raises(ValueError):
        updates._read_capped(resp, 4096)


def test_get_gives_up_after_too_many_redirects():
    """跳转链再长也不能无限跟：上限到了就报错，别在环里转。"""
    session = _Session(lambda url, **k: _Redirect("https://github.com/loop"))
    with pytest.raises(ValueError):
        updates._get(session, "https://github.com/a", timeout=1,
                     allowed=updates.DOWNLOAD_HOSTS)


def test_update_check_accepts_a_relative_redirect(app, monkeypatch):
    """GitHub 换成相对 `Location` 时同样要认出来，否则这条候选源静默失效。"""

    def get(url, **kwargs):
        if url.endswith("/releases/latest"):
            return _Redirect("/JiamingShi-JsPhys/vesper-board/releases/tag/v9.9.9")
        return _JsonResp({}, 404)

    monkeypatch.setattr(updates, "_session", lambda: _Session(get))
    thread = updates._UpdateCheck()
    results = []
    thread.done.connect(lambda ok, ver, url: results.append((ok, ver, url)))
    thread.run()
    assert results and results[0][0] is True
    assert results[0][1] == "9.9.9"


def _signing_key(monkeypatch):
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(updates.update_sign, "UPDATE_PUBKEY",
                        base64.b64encode(pub).decode())
    return key


def _signed_release(key, digest: str, *, name: str = "VesperBoard-1.1.0-beta.8-setup.exe",
                    api_digest: str | None = None):
    import base64

    payload = ("%s  %s\n" % (digest, name)).encode()
    sums_url = ("https://github.com/JiamingShi-JsPhys/vesper-board/releases/"
                "download/v1.1.0-beta.8/SHA256SUMS.txt")
    release = {
        "html_url": "https://github.com/JiamingShi-JsPhys/vesper-board/releases/tag/v1.1.0-beta.8",
        "assets": [
            {"name": name, "size": 123,
             "digest": "sha256:" + (api_digest if api_digest is not None else digest),
             "browser_download_url": ("https://github.com/JiamingShi-JsPhys/"
                                      "vesper-board/releases/download/v1.1.0-beta.8/" + name)},
            {"name": "SHA256SUMS.txt",
             "browser_download_url": sums_url},
        ],
    }
    routes = [
        # `.sig` 必须排在 `.txt` 前面：`endswith` 会被后者先吃掉。
        ("SHA256SUMS.txt.sig",
         _JsonResp({}, 200, base64.b64encode(key.sign(payload)))),
        ("SHA256SUMS.txt", _JsonResp({}, 200, payload)),
        ("/v1.1.0-beta.8", _JsonResp(release)),
        ("/1.1.0-beta.8", _JsonResp({}, 404)),
    ]
    return release, routes


def test_release_assets_accepts_verified_signature(app, monkeypatch):
    key = _signing_key(monkeypatch)
    digest = "d" * 64
    _release, routes = _signed_release(key, digest)
    _routed(monkeypatch, routes)
    thread = updates._ReleaseAssets("v1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is True, results
    assert results[-1][1].asset.sha256 == digest


def test_release_assets_rejects_signature_from_another_key(app, monkeypatch):
    _signing_key(monkeypatch)              # 程序信任的公钥
    other = _signing_key_pair()            # 攻击者手里的另一把钥匙
    digest = "d" * 64
    _release, routes = _signed_release(other, digest)
    _routed(monkeypatch, routes)
    thread = updates._ReleaseAssets("v1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is False
    assert "签名" in results[-1][2]


def test_release_assets_rejects_digest_disagreement(app, monkeypatch):
    key = _signing_key(monkeypatch)
    _release, routes = _signed_release(key, "d" * 64, api_digest="e" * 64)
    _routed(monkeypatch, routes)
    thread = updates._ReleaseAssets("v1.1.0-beta.8")
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is False
    assert "不一致" in results[-1][2]


def _signing_key_pair():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.generate()


# ---------------------------------------------------------------- API 限流回退
def _sums(*lines: str) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_release_assets_falls_back_to_direct_urls_when_the_api_is_limited(
        app, monkeypatch):
    """未认证 API 每小时只有 60 次，国内还常被 403。

    资产名字由版本号就能推出来，因此哪怕 API 完全用不了，也应该能凭
    「直连地址 + 签名清单」把安装包找出来。
    """
    version = "1.1.0"
    name = "VesperBoard-1.1.0-setup.exe"
    digest = "a" * 64
    sums = _sums("%s  %s" % (digest, name))

    def handler(url, **kwargs):
        if "/releases/tags/" in url:
            return _JsonResp({}, 403)
        if url.endswith("/SHA256SUMS.txt"):
            return _Resp(sums, url)
        if url.endswith(name):
            return _Resp(b"x" * 123, url)     # HEAD 只读 Content-Length
        return _JsonResp({}, 404)

    session = _Session(handler)
    monkeypatch.setattr(updates, "_session", lambda: session)
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    thread = updates._ReleaseAssets(version)
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()

    assert results and results[-1][0] is True, results
    info = results[-1][1]
    assert info.asset.name == name
    assert info.asset.sha256 == digest
    assert info.asset.size == 123
    assert info.asset.tag == "v1.1.0"
    assert info.asset.url.endswith("v1.1.0/" + name)
    assert any(isinstance(call, tuple) and call[0] == "HEAD"
               for call in session.calls)


def test_release_assets_falls_back_when_the_api_request_raises(app, monkeypatch):
    """连不上 api.github.com（超时/代理拒绝）时同样走直连。"""
    version = "1.1.0"
    name = "VesperBoard-1.1.0-setup.exe"
    digest = "b" * 64
    sums = _sums("%s  %s" % (digest, name))

    def handler(url, **kwargs):
        if "/releases/tags/" in url:
            raise TimeoutError("api unreachable")
        if url.endswith("/SHA256SUMS.txt"):
            return _Resp(sums, url)
        if url.endswith(name):
            return _Resp(b"x" * 9, url)
        return _JsonResp({}, 404)

    monkeypatch.setattr(updates, "_session", lambda: _Session(handler))
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    thread = updates._ReleaseAssets(version)
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is True, results
    assert results[-1][1].asset.size == 9


def test_direct_fallback_still_requires_a_signed_manifest(app, monkeypatch):
    """直连只是换一条路，不降低信任：清单验不过签名就不装。"""
    version = "1.1.0"
    name = "VesperBoard-1.1.0-setup.exe"
    sums = _sums("%s  %s" % ("c" * 64, name))

    def handler(url, **kwargs):
        if "/releases/tags/" in url:
            return _JsonResp({}, 403)
        if url.endswith("/SHA256SUMS.txt"):
            return _Resp(sums, url)
        if url.endswith(".sig"):
            return _Resp(b"", url, 404)
        if url.endswith(name):
            return _Resp(b"x" * 9, url)
        return _JsonResp({}, 404)

    monkeypatch.setattr(updates, "_session", lambda: _Session(handler))
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: True)
    thread = updates._ReleaseAssets(version)
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is False
    assert "签名" in results[-1][2]


def test_direct_fallback_accepts_an_unknown_size(app, monkeypatch):
    """HEAD 拿不到 Content-Length 时也要能装：sha256 才是完整性判据。"""
    version = "1.1.0"
    name = "VesperBoard-1.1.0-setup.exe"
    digest = "d" * 64
    sums = _sums("%s  %s" % (digest, name))

    class _NoLength(_Resp):
        def __init__(self, url):
            super().__init__(b"", url)
            self.headers = {}                 # 没有 Content-Length

    def handler(url, **kwargs):
        if "/releases/tags/" in url:
            return _JsonResp({}, 403)
        if url.endswith("/SHA256SUMS.txt"):
            return _Resp(sums, url)
        if url.endswith(name):
            return _NoLength(url)
        return _JsonResp({}, 404)

    monkeypatch.setattr(updates, "_session", lambda: _Session(handler))
    monkeypatch.setattr(updates.update_sign, "enabled", lambda: False)
    thread = updates._ReleaseAssets(version)
    results = []
    thread.done.connect(lambda ok, info, err: results.append((ok, info, err)))
    thread.run()
    assert results and results[-1][0] is True, results
    assert results[-1][1].asset.size == 0


def test_download_accepts_an_unknown_size_when_the_hash_matches(app, tmp_path,
                                                               monkeypatch):
    data = b"installer-bytes" * 100
    asset = updates.UpdateAsset(
        "VesperBoard-1.1.0-setup.exe",
        "https://github.com/JiamingShi-JsPhys/vesper-board/releases/download/"
        "v1.1.0/VesperBoard-1.1.0-setup.exe",
        0, hashlib.sha256(data).hexdigest(), "v1.1.0")
    _fake_requests(monkeypatch, _Resp(data, asset.url))
    target = tmp_path / "setup.exe"
    thread = updates._DownloadUpdate(asset, target)
    results = []
    thread.done.connect(lambda ok, payload: results.append((ok, payload)))
    thread.run()
    assert results and results[-1][0] is True, results
    assert target.read_bytes() == data
