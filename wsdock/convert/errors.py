"""流水线的两种「非正常结束」。

分成两个类是为了让界面能区别对待：`Cancelled` 是用户自己按的停止，不该弹
警告；`FileProcError` 是操作失败，必须说明原因。两者都继承 `RuntimeError`，
调用方忘了区分也不会把异常吞掉。
"""

from __future__ import annotations


class FileProcError(RuntimeError):
    """某一步做不下去；消息可以直接展示给用户。"""


class ConvertError(FileProcError):
    """格式转换失败（源文件坏了、目标格式不支持、写出时磁盘满……）。"""


class Cancelled(FileProcError):
    """用户取消。"""
