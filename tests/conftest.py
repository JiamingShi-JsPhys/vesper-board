"""测试全局默认：不碰真实桌面，也不对临时目录跑 icacls。"""

from __future__ import annotations

import ipaddress
import os
import socket

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("VESPER_SKIP_ACL", "1")

from wsdock import security  # noqa: E402  - 必须在环境变量之后导入

# 所有「域名」在测试里都解析到这个公网地址；想验证内网拦截的用例自己覆盖。
PUBLIC_TEST_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def _clean_clipboard():
    """每个用例跑完清一次剪贴板。

    剪贴板是全局单例，`setMimeData` 之后那份数据归 Qt 所有。测试塞进去的
    那份在解释器退出时会被「Qt 删一次、Python 再删一次」，CI 上的表现是
    **测试全绿、进程退出码 139**（Windows 上被折成 1），红叉只在收尾出现。
    在进程还活着的时候交还所有权就不会走到那一步。
    """
    yield
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.clipboard().clear()
    except Exception:       # 没装 Qt / 没有 QApplication 时不必管
        pass


@pytest.fixture(autouse=True)
def _no_os_keychain(monkeypatch):
    """测试不碰真实钥匙串。

    macOS 的 `security` 命令在 CI 里存在但写不进去；不隔离的话，
    「钥匙串写失败」在本地退化成明文、在 macOS CI 上变成抛错，同一个用例
    两种行为。这里统一按「本机没有凭据服务」处理，DPAPI 分支不受影响。
    """
    monkeypatch.setattr(security, "_kc_available", lambda: False)


@pytest.fixture(autouse=True)
def _offline_dns(monkeypatch):
    """测试不做真实 DNS。

    `net.resolve_public()` 会给每个外发目标解析一次地址；不隔离的话，测试
    要么依赖网络（CI 里挂掉），要么因为代理/内网 DNS 拿到 10.x 而误报。
    这里只替换「域名 → 地址」，IP 字面量仍走真实解析，所以
    `0x7f.1`、`2130706433` 这类变形该怎么判还是怎么判。
    """
    real = socket.getaddrinfo

    def fake(host, port, *args, **kwargs):
        try:
            ipaddress.ip_address(str(host).split("%", 1)[0])
        except ValueError:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     (PUBLIC_TEST_IP, 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
