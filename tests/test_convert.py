"""转换子进程：用一个 .cmd 垫片模拟 filee-cli 的 `--json` 契约。

Windows 专用：垫片靠 `%*` 转参数，其它平台走 `start_new_session` 分支，
这套断言不适用。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from wsdock.convert import runner

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="垫片只在 Windows 上可用")

SUCCESS = """
import json, pathlib, sys
args = sys.argv[1:]
src = pathlib.Path(args[1])
out = pathlib.Path(args[args.index("-o") + 1])
target = args[args.index("--to") + 1]
dest = out / (src.stem + "." + target)
dest.write_text("converted", encoding="utf-8")
print(json.dumps({"files": [{"source": str(src), "state": "done",
                            "outputs": [str(dest)]}]}))
"""

FAILED = """
import json, sys
print(json.dumps({"files": [{"source": sys.argv[1], "state": "failed",
                            "outputs": [], "error": "坏文件"}]}))
"""

BAD_ARGS = """
import sys
sys.stderr.write("unknown format")
sys.exit(2)
"""

NOTHING = "import sys\nsys.exit(3)\n"

GARBAGE = "print('not json')\n"

OUTSIDE = """
import json, pathlib, sys
src = pathlib.Path(sys.argv[1])
print(json.dumps({"files": [{"source": str(src), "state": "done",
                            "outputs": [str(pathlib.Path.home() / "x.pdf")]}]}))
"""

MISSING_OUTPUT = """
import json, sys
print(json.dumps({"files": [{"source": sys.argv[1], "state": "done",
                            "outputs": []}]}))
"""

SLEEP = "import time\ntime.sleep(30)\n"

ALWAYS_OK = "import sys\nsys.exit(0)\n"


def _tool(tmp_path: Path, body: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "fake_filee.py"
    script.write_text(body, encoding="utf-8")
    shim = tmp_path / "fake_filee.cmd"
    shim.write_bytes(
        ('@echo off\r\n"%s" "%%~dp0fake_filee.py" %%*\r\n' % sys.executable)
        .encode("mbcs"))
    return shim


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "课堂笔记.docx"
    path.write_text("x", encoding="utf-8")
    return path


def test_success_returns_checked_output(tmp_path):
    tool = _tool(tmp_path, SUCCESS)
    out = tmp_path / "out"
    outputs = runner.convert_one(
        tool, runner.Job(source=_source(tmp_path), target="pdf"), out)
    assert outputs and outputs[0].is_file()
    assert outputs[0].suffix == ".pdf"


def test_failed_file_raises(tmp_path):
    tool = _tool(tmp_path, FAILED)
    with pytest.raises(runner.ConvertError) as exc:
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")
    assert "坏文件" in str(exc.value)


def test_bad_arguments_reuse_stderr(tmp_path):
    tool = _tool(tmp_path, BAD_ARGS)
    with pytest.raises(runner.ConvertError) as exc:
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")
    assert "unknown format" in str(exc.value)


def test_nothing_to_convert(tmp_path):
    tool = _tool(tmp_path, NOTHING)
    with pytest.raises(runner.ConvertError):
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")


def test_garbage_output_is_an_error(tmp_path):
    tool = _tool(tmp_path, GARBAGE)
    with pytest.raises(runner.ConvertError):
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")


def test_output_outside_target_dir_is_refused(tmp_path):
    tool = _tool(tmp_path, OUTSIDE)
    with pytest.raises(runner.ConvertError) as exc:
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")
    assert "之外" in str(exc.value)


def test_missing_output_is_an_error(tmp_path):
    tool = _tool(tmp_path, MISSING_OUTPUT)
    with pytest.raises(runner.ConvertError):
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out")


def test_cancel_stops_the_queue(tmp_path):
    tool = _tool(tmp_path, SLEEP)
    cancel = threading.Event()
    cancel.set()
    results = runner.convert_many(
        tool, [runner.Job(_source(tmp_path), "pdf")], tmp_path / "out",
        cancel=cancel)
    assert results and results[0]["state"] == "cancelled"


def test_cancel_during_run_marks_the_rest(tmp_path):
    """跑到一半按「停止」：正在跑的那个和后面没轮到的都要有结论。"""
    tool = _tool(tmp_path, SLEEP)
    cancel = threading.Event()
    jobs = [runner.Job(_source(tmp_path), "pdf"),
            runner.Job(_source(tmp_path), "pdf")]
    timer = threading.Timer(0.6, cancel.set)
    timer.start()
    try:
        results = runner.convert_many(tool, jobs, tmp_path / "out",
                                      cancel=cancel)
    finally:
        timer.cancel()
    assert len(results) == len(jobs)
    assert [item["state"] for item in results] == ["cancelled", "cancelled"]


def test_one_failure_does_not_stop_the_queue(tmp_path):
    """成败混在一队里：每个文件都要落到 done/failed，不能卡在「等待」。"""
    tool = _tool(tmp_path, SUCCESS)
    good = _source(tmp_path)
    missing = tmp_path / "gone.docx"
    results = runner.convert_many(
        tool, [runner.Job(good, "pdf"), runner.Job(missing, "pdf")],
        tmp_path / "out")
    assert len(results) == 2
    assert results[0]["state"] == "done"
    assert results[1]["state"] == "failed"


def test_timeout_terminates_the_process(tmp_path):
    tool = _tool(tmp_path, SLEEP)
    with pytest.raises(runner.ConvertError) as exc:
        runner.convert_one(tool, runner.Job(_source(tmp_path), "pdf"),
                           tmp_path / "out", timeout=0.6)
    assert "秒" in str(exc.value)


def test_progress_callback_reports_each_file(tmp_path):
    tool = _tool(tmp_path, SUCCESS)
    seen = []
    results = runner.convert_many(
        tool, [runner.Job(_source(tmp_path), "pdf")], tmp_path / "out",
        on_done=seen.append)
    assert len(results) == 1 and seen == results


def test_supports_uses_formats_command(tmp_path):
    assert runner.supports(_tool(tmp_path / "ok", ALWAYS_OK), "pdf")
    assert not runner.supports(_tool(tmp_path / "bad", BAD_ARGS), "pdf")


def test_missing_source_is_refused(tmp_path):
    tool = _tool(tmp_path, SUCCESS)
    with pytest.raises(runner.ConvertError):
        runner.convert_one(tool, runner.Job(tmp_path / "nope.docx", "pdf"),
                           tmp_path / "out")
