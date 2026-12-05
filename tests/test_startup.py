"""启动可靠性：阶段留痕、失败可见、清理不挡窗口。

这些用例只碰临时目录里的 boot-trace.log / startup-error.log，不会读真实
数据目录，也不会弹出任何窗口。
"""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture()
def boot(tmp_path, monkeypatch):
    """把 paths.root_dir() 指到临时目录。

    诊断目录是 root 的兄弟（``VesperBoard-diag``），所以只要改这一处，
    boot-trace / startup-error 就都落在 tmp_path 里——平台上一样，
    也不会写到开发机真实目录。
    """
    import main as app_main
    from wsdock import paths

    root = tmp_path / paths.APP_NAME
    monkeypatch.setattr(paths, "root_dir", lambda: root)
    monkeypatch.setenv("VESPER_SKIP_ACL", "1")
    monkeypatch.setattr(app_main, "_BOOT_FILE_OPENED", False)
    monkeypatch.setattr(app_main, "_BOOT_TRACE", [])
    return app_main, root


def test_boot_mark_records_stage_without_paths(boot):
    app_main, root = boot

    app_main._boot_mark("单元测试阶段")

    log = root.with_name(root.name + "-diag") / "boot-trace.log"
    assert log.is_file()
    text = log.read_text(encoding="utf-8")
    assert "单元测试阶段" in text
    # 只记阶段名与毫秒，不把安装/数据目录写进去。
    assert str(root) not in text


def test_boot_mark_does_not_create_the_data_dir(boot):
    """写留痕不能把数据目录建出来。

    ``data_dir()`` 靠「root 是否存在」决定要不要从改名前的旧目录迁移。
    诊断文件以前就写在 root 里，启动第一行把 root 建好，迁移被永久跳过，
    随后旧目录被当作残留删掉——升级用户的设置和令牌全丢。
    """
    app_main, root = boot

    app_main._boot_mark("进程启动")

    assert not root.exists()


def test_purge_legacy_dir_keeps_it_when_migration_fell_back(boot):
    """迁移失败时 data_dir() 会继续用旧目录，清理就不能删它。"""
    from wsdock import paths

    _, root = boot
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir(parents=True)
    (legacy / "canvas_token.bin").write_bytes(b"token")

    assert paths.purge_legacy_dir() is None
    assert (legacy / "canvas_token.bin").is_file()


def test_purge_legacy_dir_requires_evidence_of_migration(boot):
    """旧目录里还有新目录没有的东西时，一律不许删。

    ``dock.log`` 是程序自己刚写出来的，不能当「迁移成功」的证据——否则新目录
    只剩一个日志文件时，旧目录里的令牌就被当残留删掉了。
    """
    from wsdock import paths

    _, root = boot
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir(parents=True)
    (legacy / "canvas_token.bin").write_bytes(b"token")
    root.mkdir(parents=True)
    (root / "boot-trace.log").write_text("trace", encoding="utf-8")

    assert paths.purge_legacy_dir() is None
    assert legacy.is_dir()

    (root / "dock.log").write_text("log", encoding="utf-8")
    assert paths.purge_legacy_dir() is None          # 日志不是凭据
    assert legacy.is_dir()

    (root / "settings.json").write_text("{}", encoding="utf-8")
    assert paths.purge_legacy_dir() is None          # 令牌还没搬过来
    assert legacy.is_dir()

    (root / "canvas_token.bin").write_bytes(b"token")
    assert paths.purge_legacy_dir() == legacy        # 每一项都在了
    assert not legacy.exists()


def test_purge_legacy_dir_accepts_the_migration_marker(boot):
    from wsdock import paths

    _, root = boot
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir(parents=True)
    (legacy / "settings.json").write_text("{}", encoding="utf-8")
    root.mkdir(parents=True)
    (root / "settings.json").write_text("{}", encoding="utf-8")
    (root / paths.MIGRATED_MARK).write_text("", encoding="utf-8")

    assert paths.purge_legacy_dir() == legacy
    assert not legacy.exists()


def test_data_dir_takes_over_a_shell_root(boot):
    """空壳 root 要让位给旧目录里的真数据，而不是把旧目录当残留。"""
    from wsdock import paths

    _, root = boot
    root.mkdir(parents=True)
    (root / "boot-trace.log").write_text("x", encoding="utf-8")
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir()
    (legacy / "canvas_token.bin").write_bytes(b"token")

    assert paths.data_dir() == root
    assert (root / "canvas_token.bin").is_file()


def test_data_dir_merges_legacy_when_the_shell_cannot_be_removed(boot):
    """空壳里有空的子目录（rmdir 失败）时，必须把旧数据补进来。"""
    from wsdock import paths

    _, root = boot
    root.mkdir(parents=True)
    (root / "web-profile").mkdir()                   # 空目录：rmdir 不会成功
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir()
    (legacy / "canvas_token.bin").write_bytes(b"token")

    assert paths.data_dir() == root
    assert (root / "canvas_token.bin").is_file()     # 令牌没丢
    assert legacy.is_dir()                           # 旧目录仍在，等确认后再清


def test_data_dir_keeps_root_when_it_holds_other_files(boot):
    from wsdock import paths

    _, root = boot
    root.mkdir(parents=True)
    (root / "keep.txt").write_text("k", encoding="utf-8")
    legacy = root.parent / paths.LEGACY_NAME
    legacy.mkdir()
    (legacy / "canvas_token.bin").write_bytes(b"token")

    assert paths.data_dir() == root
    assert legacy.is_dir()             # 没敢撤 root，旧目录也不能丢


def test_boot_mark_keeps_stages_of_the_same_run(boot):
    app_main, root = boot

    app_main._boot_mark("第一步")
    app_main._boot_mark("第二步")

    text = (root.with_name(root.name + "-diag") / "boot-trace.log").read_text(encoding="utf-8")
    assert text.index("第一步") < text.index("第二步")


def test_second_instance_does_not_erase_the_first_trace(boot):
    """双击两次时，第二个实例被单实例检查挡回，但不能抹掉第一份轨迹。"""
    app_main, root = boot

    app_main._boot_mark("第一个实例进行中")
    app_main._BOOT_FILE_OPENED = False          # 模拟另一个进程刚启动

    app_main._boot_mark("第二个实例启动")

    text = (root.with_name(root.name + "-diag") / "boot-trace.log").read_text(encoding="utf-8")
    assert "第一个实例进行中" in text
    assert "第二个实例启动" in text


def test_startup_crash_writes_diagnostic_and_notifies(boot, monkeypatch):
    app_main, root = boot
    shown: list[str] = []
    monkeypatch.setattr(app_main, "_notify_startup_failure", shown.append)

    try:
        raise RuntimeError("磁盘读不出来")
    except RuntimeError as exc:
        app_main._startup_crash(exc)

    error = root.with_name(root.name + "-diag") / "startup-error.log"
    assert error.is_file()
    text = error.read_text(encoding="utf-8")
    assert "RuntimeError: 磁盘读不出来" in text
    assert "启动轨迹" in text
    assert shown and "RuntimeError" in shown[0]


def test_startup_crash_stays_silent_when_self_checking(boot, monkeypatch):
    """自检脚本不能被模态框挂住。"""
    app_main, _ = boot
    shown: list[str] = []
    monkeypatch.setattr(app_main, "_notify_startup_failure", shown.append)
    monkeypatch.setattr(app_main.sys, "argv", ["VesperBoard.exe", "--login-check"])

    try:
        raise RuntimeError("自检里出错")
    except RuntimeError as exc:
        app_main._startup_crash(exc)

    assert shown == []


def test_main_returns_one_and_reports_when_startup_raises(boot, monkeypatch):
    app_main, _ = boot
    seen: list[BaseException] = []

    def boom() -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(app_main, "_main", boom)
    monkeypatch.setattr(app_main, "_startup_crash", seen.append)

    assert app_main.main() == 1
    assert isinstance(seen[0], RuntimeError)


def test_main_lets_keyboard_interrupt_through(boot, monkeypatch):
    app_main, _ = boot

    def interrupted() -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(app_main, "_main", interrupted)
    seen: list[BaseException] = []
    monkeypatch.setattr(app_main, "_startup_crash", seen.append)

    with pytest.raises(KeyboardInterrupt):
        app_main.main()
    assert seen == []


def test_already_running_warns_when_activation_fails(boot, monkeypatch):
    app_main, _ = boot
    warned: list[bool] = []

    # 不要把真的 QCoreApplication 建到 pytest 进程里：之后任何 UI 用例拿到
    # 的都是 core app，QWidget 一建整个进程就 abort，连 traceback 都没有。
    monkeypatch.setattr(app_main, "_ensure_core_app", lambda: None)
    monkeypatch.setattr(app_main, "already_running", lambda: True)
    monkeypatch.setattr(app_main, "_activate_existing", lambda: False)
    monkeypatch.setattr(app_main, "_warn_unreachable", lambda: warned.append(True))

    # 2 而不是 0：脚本要能区分「已唤起」和「叫不出来」。
    assert app_main._main() == 2
    # 以前这里是静默 return 0，用户只看到「点了快捷方式什么也没发生」。
    assert warned == [True]


def test_successful_activation_exits_zero(boot, monkeypatch):
    app_main, _ = boot

    monkeypatch.setattr(app_main, "_ensure_core_app", lambda: None)
    monkeypatch.setattr(app_main, "already_running", lambda: True)
    monkeypatch.setattr(app_main, "_activate_existing", lambda: True)
    monkeypatch.setattr(app_main, "_warn_unreachable",
                        lambda: pytest.fail("已经唤起就不该再提示"))

    assert app_main._main() == 0


def test_deferred_cleanup_still_marks_the_trace(boot, monkeypatch):
    app_main, root = boot
    from wsdock import paths

    monkeypatch.setattr(paths, "purge_web_dirs", lambda: [])
    monkeypatch.setattr(paths, "purge_legacy_dir", lambda: None)

    app_main._deferred_cleanup()

    text = (root.with_name(root.name + "-diag") / "boot-trace.log").read_text(encoding="utf-8")
    assert "后台清理完成" in text


def test_hardening_principal_needs_no_subprocess(monkeypatch):
    """目录加固不能再靠 `whoami`：冷启动时那个子进程能耗掉好几秒。"""
    from wsdock import paths

    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setenv("USERNAME", "alice")

    assert paths._windows_user_sid() == "PC\\alice"

    # 拿不到主体时不能装作「已收紧」——那会让下一次也不再重试。
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.delenv("USERNAME", raising=False)
    assert paths._windows_user_sid() == ""


def test_hardening_marks_failure_when_principal_is_missing(monkeypatch, tmp_path):
    from wsdock import paths

    monkeypatch.delenv("VESPER_SKIP_ACL", raising=False)
    monkeypatch.delenv("USERDOMAIN", raising=False)
    monkeypatch.delenv("USERNAME", raising=False)
    monkeypatch.setattr(paths, "_HARDENED", set())
    monkeypatch.setattr(paths, "_HARDEN_FAILED", set())
    monkeypatch.setattr(paths, "_HARDENING", set())
    monkeypatch.setattr(paths.os, "name", "nt")      # 假装在 Windows 上

    paths._harden_dir(tmp_path)

    assert str(tmp_path) in paths._HARDEN_FAILED


def test_hardening_runs_in_background(monkeypatch, tmp_path):
    from wsdock import paths

    monkeypatch.setenv("VESPER_SKIP_ACL", "1")
    monkeypatch.setattr(paths, "_HARDENED", set())
    monkeypatch.setattr(paths, "_HARDEN_FAILED", set())
    monkeypatch.setattr(paths, "_HARDENING", set())

    paths._harden_async(tmp_path)

    for _ in range(200):
        if str(tmp_path) in paths._HARDENED:
            break
        time.sleep(0.01)
    assert str(tmp_path) in paths._HARDENED


def test_purge_web_dirs_never_leaves_half_a_profile(boot, monkeypatch):
    """删不掉的 profile 必须原样留着，不能删一半。"""
    from wsdock import paths

    _, root = boot
    profile = root / "web-profile"
    profile.mkdir(parents=True)
    (profile / "Cache").write_bytes(b"cache")

    removed = paths.purge_web_dirs()

    assert removed == [profile]
    assert not profile.exists()
    assert not profile.with_name("web-profile.stale").exists()


def test_unreachable_instance_tells_the_user(monkeypatch):
    import main as app_main

    boxes: list[str] = []
    monkeypatch.setattr(app_main, "_message_box",
                        lambda title, text, flags=0: boxes.append(text))

    app_main._warn_unreachable()

    assert boxes
    assert "任务管理器" in boxes[0]
