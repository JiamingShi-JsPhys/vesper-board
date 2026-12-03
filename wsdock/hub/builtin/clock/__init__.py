"""内置示例插件：今天。

它同时是插件的模板：声明视图、实现 read_view、用宿主 API 的存储。
"""

from __future__ import annotations

import time
from datetime import datetime

_api = None


def activate(api) -> None:
    global _api
    _api = api


def read_view(view_id: str) -> dict:
    if view_id != "today":
        raise KeyError(view_id)
    now = datetime.now()
    weekday = "一二三四五六日"[now.weekday()]
    items = [
        {"title": "今天是 %s 月 %s 日 · 周%s" % (now.month, now.day, weekday),
         "subtitle": now.strftime("%H:%M"), "badge": "日期"},
    ]
    # 教学周不在离线数据里，这里只给「距今天结束」；接上校历后由别的插件补周次
    left = 24 * 3600 - (now.hour * 3600 + now.minute * 60 + now.second)
    items.append({"title": "今天还剩 %d 小时 %d 分" % (left // 3600, left % 3600 // 60),
                  "subtitle": "本地时间，无网络请求", "badge": "倒计时"})
    if _api is not None:
        _api.store_set("last_read", time.time())
    return {"title": "今天", "kind": "list", "items": items,
            "empty": "没有内容", "updated": time.time()}


def run_command(command_id: str) -> dict:
    if command_id != "refresh":
        raise KeyError(command_id)
    return read_view("today")
