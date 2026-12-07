"""文本类步骤：查找替换、格式归一、编码转换。

文本处理最容易毁数据的地方不是正则写错，而是**写回时编码不对**——GBK 的文件
被当成 UTF-8 读进来、再用 UTF-8 写回去，中文就永久变成问号。所以顺序是：先探
测一个能完整解码的编码，再用同一个编码写回；只有用户明确要求转码时才换编码。

默认**不就地改**：结果写到结果目录，原文件一个字节都不动。要就地改必须显式给
`in_place`，那时会先备份再覆盖；撤销按 `replace` 把原文拷回去（不是删掉）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .errors import FileProcError
from .model import human_size
from .ops_general import Context, OpResult, _fail, _ok, _skip

# 认为「当文本处理是安全的」扩展名。`model._TEXT_EXTS` 只是模板展示用的短名单，
# 这份才是判定口径——改名、加扩展名都改这里。
TEXT_EXTS = frozenset({
    "txt", "text", "md", "markdown", "rst", "log", "csv", "tsv",
    "json", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "conf", "properties",
    "xml", "html", "htm", "xhtml", "css", "scss", "less",
    "js", "mjs", "cjs", "ts", "tsx", "jsx", "vue", "svelte",
    "py", "pyi", "java", "kt", "kts", "scala", "c", "h", "cc", "cpp", "cxx",
    "hpp", "cs", "go", "rs", "rb", "php", "pl", "lua", "r", "jl", "dart",
    "swift", "m", "mm", "sql", "sh", "bash", "zsh", "fish", "ps1", "bat",
    "cmd", "tex", "bib", "srt", "vtt", "ass", "ssa", "gitignore",
    "editorconfig", "env", "gradle", "cmake", "mk", "dockerfile",
})

# 一次读进内存的上限。文本步骤是「读全文→改→写回」，超过这个大小的文件多半
# 不是给人看的，硬啃只会把内存吃满。
MAX_TEXT_BYTES = 32 * 1024 * 1024

# 依次尝试。utf-8-sig 放最前，因为带 BOM 的文件用 utf-8 解出来首字符是 \ufeff，
# 正则一匹配就露馅；utf-16 没有 BOM 时会解出乱码但也可能「成功」，所以它排第二
# 而不是第一。gb18030 是 GBK/GB2312 的超集，中文老文件基本都在这。
_ENCODINGS = ("utf-8-sig", "utf-16", "gb18030")

_LINE_ENDINGS = {"lf": "\n", "crlf": "\r\n", "cr": "\r"}

_TRAILING = re.compile(r"[ \t]+(?=\r?\n)")
_BLANK_RUN = re.compile(r"\n{3,}")


def is_text(path: Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in TEXT_EXTS


def detect(raw: bytes) -> tuple[str, str]:
    """猜编码并解出文本；全都不行时用 utf-8 兜底（替换非法字节，不抛异常）。"""
    for encoding in _ENCODINGS:
        try:
            return encoding, raw.decode(encoding)
        except (UnicodeError, LookupError):
            continue
    return "utf-8", raw.decode("utf-8", errors="replace")


def read_text(path: Path) -> tuple[str, str]:
    """返回 (编码, 文本)。二进制文件靠前 8 KB 里的 NUL 字节挡掉。"""
    raw = Path(path).read_bytes()
    if b"\x00" in raw[:8192] and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise FileProcError("看起来是二进制文件，不当文本处理")
    return detect(raw)


def write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """先写临时文件再原子替换：中途断电也不会留下半截文件。"""
    target = Path(path)
    temp = target.with_name(target.name + ".vbtmp")
    try:
        data = text.encode(encoding, errors="strict")
    except (UnicodeEncodeError, LookupError) as exc:
        raise FileProcError("用 %s 写不回去：%s" % (encoding, exc)) from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        temp.write_bytes(data)
        os.replace(temp, target)
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def _compile(pattern: str, ignore_case: bool) -> re.Pattern[str]:
    flags = re.MULTILINE | (re.IGNORECASE if ignore_case else 0)
    try:
        return re.compile(pattern, flags)
    except re.error as exc:
        raise FileProcError("正则表达式非法：%s" % exc) from exc


def _apply(ctx: Context, src: Path, params: dict, step_id: str, action: str,
           transform, encoding_out: str = "") -> OpResult:
    """三个步骤共用的骨架：读 → 变 → 写。预览与执行走的是同一条路。"""
    src = Path(src)
    if not ctx.exists(src):
        return _skip(src, action, "不是普通文件", step_id)
    if not is_text(src):
        return _skip(src, action, "不是文本格式", step_id)
    try:
        size = src.stat().st_size
    except OSError as exc:
        return _fail(src, action, str(exc), step_id)
    if size > MAX_TEXT_BYTES:
        return _skip(src, action, "文件太大（%s），不当文本处理" % human_size(size),
                     step_id)
    try:
        encoding, text = read_text(src)
        outcome = transform(text, encoding)
    except (FileProcError, OSError) as exc:
        return _fail(src, action, str(exc), step_id)
    if outcome is None:
        return _skip(src, action, "内容没有变化", step_id)

    new_text, detail = outcome
    target_encoding = encoding_out or encoding
    in_place = bool(params.get("in_place"))

    if in_place:
        dest = src
        if ctx.dry_run:
            return _ok(src, action, "%s（就地改写）" % detail, dest, step_id)
        try:
            backup = ctx.journal.backup_file(src)
        except OSError as exc:
            # 备份失败就不改：就地改写没有备份等于不可撤销。
            return _fail(src, action, "备份失败，已放弃改写：%s" % exc, step_id)
        try:
            write_text(src, new_text, target_encoding)
        except (FileProcError, OSError) as exc:
            return _fail(src, action, str(exc), step_id)
        ctx.journal.record("replace", src=src, backup=backup)
        return _ok(src, action, "%s（就地改写）" % detail, dest, step_id)

    dest = ctx.unique(ctx.out_dir / src.name)
    if ctx.dry_run:
        return _ok(src, action, "%s → %s" % (detail, dest.name), dest, step_id)
    try:
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        write_text(dest, new_text, target_encoding)
    except (FileProcError, OSError) as exc:
        return _fail(src, action, str(exc), step_id)
    ctx.journal.record("write", dst=dest, note="text")
    return _ok(src, action, "%s → %s" % (detail, dest.name), dest, step_id)


# ---------------------------------------------------------------------------
# 查找替换
# ---------------------------------------------------------------------------
def replace(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    find = str(params.get("find") or "")
    if not find:
        return _skip(Path(src), "text_replace", "没有填写要查找的内容", step_id)
    repl = str(params.get("replace") or "")
    use_regex = bool(params.get("use_regex"))
    ignore_case = bool(params.get("ignore_case"))
    if use_regex:
        pattern = _compile(find, ignore_case)
    else:
        # 普通查找默认区分大小写：用户写「Hello」时不想连带改「hello」。
        pattern = _compile(re.escape(find), ignore_case)

    def transform(text: str, _encoding: str):
        new_text, count = pattern.subn(repl, text)
        if not count:
            return None
        return new_text, "替换 %d 处" % count

    return _apply(ctx, Path(src), params, step_id, "text_replace", transform)


# ---------------------------------------------------------------------------
# 格式归一
# ---------------------------------------------------------------------------
def _normalize_text(text: str, params: dict) -> str:
    # 先统一成 \n 再处理，否则「去行尾空白」在 CRLF 文件上会漏掉 \r 前那一截。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if params.get("strip_trailing"):
        text = _TRAILING.sub("", text)
    if params.get("collapse_blank"):
        text = _BLANK_RUN.sub("\n\n", text)
    text = text.rstrip("\n")
    ending = _LINE_ENDINGS.get(str(params.get("line_ending") or "lf"), "\n")
    text = text.replace("\n", ending)
    return text + ending if text else ""


def normalize(ctx: Context, src: Path, params: dict,
              step_id: str = "") -> OpResult:
    def transform(text: str, _encoding: str):
        new_text = _normalize_text(text, params)
        if new_text == text:
            return None
        return new_text, "已规范化"

    return _apply(ctx, Path(src), params, step_id, "text_normalize", transform)


# ---------------------------------------------------------------------------
# 编码转换
# ---------------------------------------------------------------------------
def convert_encoding(ctx: Context, src: Path, params: dict,
                     step_id: str = "") -> OpResult:
    target = str(params.get("encoding") or "utf-8").lower().replace("_", "-")
    if target in ("utf8", "utf-8-sig"):
        target = "utf-8"
    if target not in ("utf-8", "utf-16-le", "utf-16-be", "gb18030", "big5",
                      "ascii", "latin-1"):
        return _skip(Path(src), "text_encoding",
                     "不支持的编码：%s" % target, step_id)
    # UTF-8 要不要带 BOM 是两件事：Windows 上有的编辑器（记事本老版本）靠 BOM
    # 才认得出 UTF-8。所以单独给一个开关，而不是让用户去选 "UTF-8-SIG" 这种名字。
    actual = "utf-8-sig" if target == "utf-8" and params.get("bom") else target

    def transform(text: str, encoding: str):
        try:
            text.encode(actual, errors="strict")
        except UnicodeEncodeError:
            raise FileProcError("有字符无法用 %s 表示，已跳过" % actual)
        if encoding == actual:
            return None
        return text, "编码 %s → %s" % (encoding, actual)

    return _apply(ctx, Path(src), params, step_id, "text_encoding",
                  transform, encoding_out=actual)
