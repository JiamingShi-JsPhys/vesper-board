"""测试全局默认：不碰真实桌面，也不对临时目录跑 icacls。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("VESPER_SKIP_ACL", "1")
