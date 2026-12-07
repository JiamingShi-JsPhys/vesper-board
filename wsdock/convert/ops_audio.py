"""音频转格式与音量归一。

只用系统里的 `ffmpeg` 子进程，不引入 soundfile / pydub / numpy。原因很直接：
那几个包加起来一百多 MB，还有平台相关的二进制，为了转几个音频不值。找不到
ffmpeg 就**跳过并说明**，不是失败——用户机器上装不装 ffmpeg 是他自己的选择。

音量归一有两种口径：

* `peak`（默认）：先量一遍最大峰值，再按差值提音量，让最响的采样点落在目标 dB。
  跑两遍，但结果可预测。
* `loudnorm`：EBU R128 整体响度，一遍完成，符合播出规范。适合一批素材听起来
  忽大忽小的情况。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .errors import Cancelled, FileProcError
from .model import human_size
from .ops_general import Context, OpResult, _fail, _ok, _skip, sanitize

AUDIO_EXTS = frozenset({"wav", "flac", "mp3", "ogg", "m4a", "aac", "wma",
                        "aiff", "aif", "opus"})
OUTPUT_FORMATS = frozenset({"wav", "flac", "mp3", "ogg", "m4a"})

_TIMEOUT = 600
_POLL = 0.15
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_PEAK = re.compile(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")
_MEAN = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")

_ffmpeg_path: str | None = None
_ffmpeg_checked = False


def locate() -> str | None:
    """找得到 ffmpeg 就返回路径；结果缓存一次，别每个文件都翻一遍 PATH。"""
    global _ffmpeg_path, _ffmpeg_checked
    if not _ffmpeg_checked:
        _ffmpeg_checked = True
        _ffmpeg_path = shutil.which("ffmpeg")
    return _ffmpeg_path


def is_audio(path: Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in AUDIO_EXTS


def _run(exe: str, args: list[str], cancel=None,
         loglevel: str = "error") -> tuple[int, str]:
    """跑一次 ffmpeg，边跑边看取消标志；超时或取消都杀掉子进程。

    用轮询而不是 `communicate(timeout=...)`，是为了让「停止」按钮在长音频上也能
    立刻生效。配合 `-loglevel error`（测音量时才放到 info），输出只有几行，
    管道不会写满，所以不用单独开线程读。
    """
    command = [exe, "-hide_banner", "-nostdin", "-y", "-loglevel", loglevel, *args]
    try:
        proc = subprocess.Popen(  # noqa: S603 - 参数是列表，不经 shell
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW)
    except OSError as exc:
        raise FileProcError("启动 ffmpeg 失败：%s" % exc) from exc

    deadline = time.monotonic() + _TIMEOUT
    while proc.poll() is None:
        if cancel is not None and cancel.is_set():
            proc.kill()
            proc.communicate()
            raise Cancelled("已取消")
        if time.monotonic() > deadline:
            proc.kill()
            proc.communicate()
            raise FileProcError("ffmpeg 超过 %d 秒没有结束，已终止" % _TIMEOUT)
        time.sleep(_POLL)
    output = b""
    if proc.stdout is not None:
        try:
            output = proc.stdout.read() or b""
        finally:
            proc.stdout.close()
    return proc.returncode or 0, output.decode("utf-8", errors="replace")


def _codec_args(fmt: str) -> list[str]:
    if fmt == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", "192k"]
    if fmt == "m4a":
        return ["-c:a", "aac", "-b:a", "192k"]
    if fmt == "ogg":
        return ["-c:a", "libvorbis", "-b:a", "160k"]
    if fmt == "flac":
        return ["-c:a", "flac"]
    return ["-c:a", "pcm_s16le", "-ar", "48000"]


def _target_db(params: dict) -> float:
    raw = params.get("target_dbfs")
    if raw in (None, ""):
        return -1.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return -1.0


def _measure(exe: str, src: Path, cancel=None) -> float:
    """量出峰值 dB。解析不出来就报错——宁可这一步失败，也不要「假装归一好了」。"""
    code, output = _run(exe, ["-i", str(src), "-af", "volumedetect",
                              "-f", "null", "-"], cancel, loglevel="info")
    peak = _PEAK.search(output)
    if code != 0 or peak is None:
        raise FileProcError("读不出这段音频的音量：%s" % src.name)
    return float(peak.group(1))


def _db_detail(params: dict) -> str:
    if str(params.get("mode") or "peak") == "loudnorm":
        return "整体响度 -16 LUFS"
    return "峰值 → %.1f dB" % _target_db(params)


def _drop(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 步骤入口
# ---------------------------------------------------------------------------
def convert(ctx: Context, src: Path, params: dict, step_id: str = "") -> OpResult:
    return _transcode(ctx, src, params, step_id, "audio_convert")


def normalize(ctx: Context, src: Path, params: dict,
              step_id: str = "") -> OpResult:
    """音量归一。给了 `target_format` 就顺手转格式，否则保持原格式。"""
    return _transcode(ctx, src, params, step_id, "audio_normalize")


def _transcode(ctx: Context, src: Path, params: dict, step_id: str,
               action: str) -> OpResult:
    src = Path(src)
    if not ctx.exists(src):
        return _skip(src, action, "不是普通文件", step_id)
    if not is_audio(src):
        return _skip(src, action, "不是音频格式", step_id)

    want = str(params.get("target_format") or "").lower().strip()
    fmt = want if want in OUTPUT_FORMATS else src.suffix.lower().lstrip(".")
    if fmt not in OUTPUT_FORMATS:
        return _skip(src, action, "不支持的目标格式：%s" % (want or fmt or "?"),
                     step_id)

    exe = locate()
    if exe is None:
        return _skip(src, action, "没找到 ffmpeg，跳过（装上 ffmpeg 后可用）",
                     step_id)

    dest = ctx.unique(ctx.out_dir / sanitize("%s.%s" % (src.stem, fmt)))
    if ctx.dry_run:
        detail = "→ %s" % dest.name
        if action == "audio_normalize":
            detail = "%s %s" % (_db_detail(params), detail)
        return _ok(src, action, detail, dest, step_id)

    args = ["-i", str(src), "-vn"]
    if action == "audio_normalize":
        if str(params.get("mode") or "peak") == "loudnorm":
            # -16 LUFS 是播客/视频常用的舒适区，真峰 -1.5 dB 留余量。
            args += ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]
        else:
            try:
                gain = _target_db(params) - _measure(exe, src, ctx.cancel)
            except FileProcError as exc:
                return _fail(src, action, str(exc), step_id)
            if abs(gain) >= 0.1:
                args += ["-af", "volume=%.2fdB" % gain]
    args += _codec_args(fmt)
    args.append(str(dest))

    try:
        ctx.out_dir.mkdir(parents=True, exist_ok=True)
        code, output = _run(exe, args, ctx.cancel)
    except Cancelled:
        _drop(dest)
        raise
    except (FileProcError, OSError) as exc:
        _drop(dest)
        return _fail(src, action, str(exc), step_id)
    if code != 0 or not dest.is_file():
        _drop(dest)
        tail = "\n".join(output.strip().splitlines()[-3:]) or "未知错误"
        return _fail(src, action, "ffmpeg 失败：%s" % tail, step_id)

    ctx.journal.record("write", dst=dest, note="audio")
    detail = "→ %s（%s）" % (dest.name, human_size(dest.stat().st_size))
    if action == "audio_normalize":
        detail = "%s %s" % (_db_detail(params), detail)
    return _ok(src, action, detail, dest, step_id)
