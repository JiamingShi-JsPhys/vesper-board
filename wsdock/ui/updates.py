"""更新检查与连通性测试。

从旧 `settings_page.py` 里抽出来的复用组件；旧设置页与 `panel.py` 已删除。
"""

from __future__ import annotations

import re

from PySide6.QtCore import QThread, Signal

from .. import paths, security, session as session_store
from ..ams import AmsClient, AmsError
from ..canvas import CanvasClient, CanvasError
from ..version import VERSION

RELEASES_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases"
RELEASES_PREFIX = "https://github.com/JiamingShi-JsPhys/vesper-board/"
UPDATE_API = "https://api.github.com/repos/JiamingShi-JsPhys/vesper-board/releases/latest"


def safe_release_url(url: str) -> str:
    """更新检查返回的下载地址只认本仓库的 GitHub 前缀。

    version.json 由远端提供，jsDelivr 缓存或仓库被接管时可能把用户导到
    钓鱼页；拿不到可信地址就退回固定的 releases 页。
    """
    value = str(url or "").strip()
    if value.startswith(RELEASES_PREFIX) and not any(ch in value for ch in "\r\n\t "):
        return value
    return RELEASES_URL


class _UpdateCheck(QThread):
    """点「检查更新」时查一次版本号（不后台常驻）。

    国内网络下 api.github.com 经常 403/限流，所以按这个顺序试：
    1. raw.githubusercontent 上的 version.json（发版时写入，最权威）
    2. jsDelivr 镜像
    3. github.com/releases/latest 的 302 跳转（Location 里带 tag，不限流）
    4. releases.atom 的条目标题
    5. GitHub API 只做最后兜底
    """

    done = Signal(bool, str, str)      # ok, version, url

    ENDPOINTS = (
        "https://raw.githubusercontent.com/JiamingShi-JsPhys/vesper-board/main/version.json",
        "https://cdn.jsdelivr.net/gh/JiamingShi-JsPhys/vesper-board@main/version.json",
    )
    LATEST_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases/latest"
    ATOM_URL = "https://github.com/JiamingShi-JsPhys/vesper-board/releases.atom"

    def run(self) -> None:             # noqa: D102 - QThread entry
        import requests
        headers = {"User-Agent": "VesperBoard/" + VERSION}
        for url in self.ENDPOINTS:
            try:
                resp = requests.get(url, timeout=6, headers=headers)
                if resp.status_code != 200:
                    continue
                data = resp.json() if resp.content else {}
                tag = str(data.get("version") or "").lstrip("vV")
                if tag:
                    self.done.emit(True, tag, str(data.get("url") or RELEASES_URL))
                    return
            except Exception:
                continue
        # releases/latest 会 302 到 /releases/tag/vX.Y.Z
        try:
            resp = requests.get(self.LATEST_URL, timeout=8, headers=headers,
                                allow_redirects=False)
            loc = resp.headers.get("Location") or resp.url or ""
            m = re.search(r"/tag/([^/?#]+)", loc)
            if m:
                self.done.emit(True, m.group(1).lstrip("vV"), RELEASES_URL)
                return
        except Exception:
            pass
        try:
            resp = requests.get(self.ATOM_URL, timeout=8, headers=headers)
            m = re.search(r"<entry>.*?<title>([^<]+)</title>", resp.text or "", re.S)
            if m:
                nums = re.search(r"\d+\.\d+(?:\.\d+)?", m.group(1))
                if nums:
                    self.done.emit(True, nums.group(0), RELEASES_URL)
                    return
        except Exception:
            pass
        try:
            resp = requests.get(UPDATE_API, timeout=6, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "VesperBoard/" + VERSION,
            })
            data = resp.json() if resp.content else {}
            tag = str(data.get("tag_name") or "").lstrip("vV")
            url = str(data.get("html_url") or RELEASES_URL)
            self.done.emit(bool(tag), tag, url)
        except Exception:
            self.done.emit(False, "", RELEASES_URL)


class _ConnectionCheck(QThread):
    """「测试」按钮的连通性检查：网络请求全部在后台线程里跑。"""

    done = Signal(bool, bool, str, str)    # canvas_ok, ams_ok, canvas_text, ams_text

    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings

    def run(self) -> None:             # noqa: D102 - QThread entry
        ok_canvas, canvas_text = check_canvas(self._settings)
        ok_ams, ams_text = check_ams(self._settings)
        self.done.emit(ok_canvas, ok_ams, canvas_text, ams_text)


def check_canvas(settings) -> tuple[bool, str]:
    cookies = session_store.load_cookies()
    token = security.load_secret(paths.canvas_token_file())
    if not cookies and not token:
        return False, "Canvas：未登录"
    try:
        client = CanvasClient(settings.canvas_url,
                              token="" if cookies else token,
                              cookies=cookies or None, timeout=10)
        me = client.whoami()
        return True, "Canvas：%s" % (me.get("name") or me.get("login_id") or "正常")
    except CanvasError as exc:
        return False, "Canvas：%s" % exc


def check_ams(settings) -> tuple[bool, str]:
    cookies = session_store.load_ams_cookies()
    if not cookies:
        return False, "AMS：未登录"
    try:
        client = AmsClient(settings.ams_url, cookies=cookies, timeout=10)
        today, _tomorrow, _meta = client.lessons_today()
        return True, "AMS：今天 %d 节" % len(today)
    except AmsError as exc:
        return False, "AMS：%s" % exc
