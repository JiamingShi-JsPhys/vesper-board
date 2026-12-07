"""All on-disk locations the app uses, in one place.

Windows: %LOCALAPPDATA%\\VesperBoard
macOS:   ~/Library/Application Support/VesperBoard
Linux:   $XDG_DATA_HOME/VesperBoard（默认 ~/.local/share/VesperBoard）
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

APP_NAME = "VesperBoard"
LEGACY_NAME = "WestlakeDock"      # 改名前的数据目录，首次启动时整目录搬过来
# 启动诊断文件：只有这些内容的目录不算「有用户数据」。
DIAG_NAMES = ("boot-trace.log", "startup-error.log")


def _is_reparse_point(path: Path) -> bool:
    """Windows 的 junction / 符号链接，POSIX 的符号链接。"""
    try:
        return bool(os.lstat(path).st_file_attributes
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except (OSError, AttributeError):
        return path.is_symlink()


def _unlink_reparse(path: Path) -> bool:
    """只摘掉链接本身，不跟进去。返回是否真的摘掉。"""
    for fn in (os.rmdir, os.unlink):    # 先 rmdir：对 junction/目录符号链接语义正确
        try:
            fn(path)
            return True
        except OSError:
            continue
    return False


def _rmtree_no_follow(path: Path) -> bool:
    """递归删除，但绝不穿过链接/junction。返回是否整个删干净。

    ``shutil.rmtree`` 会把 junction 当普通目录走进去，删掉一个和本应用毫无
    关系的目录；这里遇到重解析点只摘链接。
    """
    if _is_reparse_point(path):
        return _unlink_reparse(path)
    if not path.is_dir():
        try:
            os.unlink(path)                 # 同名残留是个文件（例如 *.stale）
            return True
        except FileNotFoundError:
            return True
        except OSError:
            return False
    try:
        entries = list(os.scandir(path))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    ok = True
    for entry in entries:
        child = Path(entry.path)
        if _is_reparse_point(child):
            ok = _unlink_reparse(child) and ok
            continue
        if entry.is_dir(follow_symlinks=False):
            ok = _rmtree_no_follow(child) and ok
            continue
        try:
            os.unlink(child)
        except OSError:
            try:                            # 只读（或被杀软占着）再试一次
                os.chmod(child, stat.S_IRUSR | stat.S_IWUSR)
                os.unlink(child)
            except OSError:
                ok = False
    try:
        os.rmdir(path)
    except OSError:
        try:
            os.chmod(path, stat.S_IRWXU)
            os.rmdir(path)
        except OSError:
            ok = False
    return ok


def has_user_data(root: Path) -> bool:
    """``root`` 里有没有真正的用户数据（而不是空目录/诊断文件）。

    ``data_dir()`` 用它判断 root 是不是个空壳：空壳就该让位给旧目录的迁移。
    """
    try:
        entries = list(os.scandir(root))
    except OSError:
        entries = None                     # 读不了：下面按「有数据」处理
    if entries is None:
        # 读不了就别当空壳。判断的用途是「能不能让位给旧目录的迁移」，
        # 猜错一边的代价不对称：当成有数据只是少迁一次，当成空的会丢东西。
        return True
    for entry in entries:
        if entry.name in DIAG_NAMES:
            continue
        if entry.is_dir(follow_symlinks=False):
            try:
                filled = any(True for _ in os.scandir(entry.path))
            except OSError:
                filled = True              # 子目录读不了，同样按「有内容」算
            if filled:
                return True
            continue
        return True
    return False


# 应用真正会写的数据文件。注意**不含 dock.log**：日志是程序自己刚写出来的，
# 不能拿它当「迁移成功」的证据。删旧目录前必须看到迁移标记，或者旧目录里的
# 每一项都已经出现在新目录里——只凭「目录非空」不够。
DATA_MARKERS = (
    "settings.json", "events.json", "archived.json", "reminders.json",
    "msg_read.json", "convert_history.json",
    "key.bin", "key.plain", "canvas_token.bin", "ams_token.bin",
    "canvas_session.bin", "ams_session.bin", "cookies.bin",
)
DATA_DIRS = ("cache", "pet", "hub", "runtime", "plugins", "web-profile")
MIGRATED_MARK = ".migrated"


def has_app_data(root: Path) -> bool:
    """``root`` 里有没有可辨认的应用数据（文件或非空子目录）。"""
    if (root / MIGRATED_MARK).is_file():
        return True                        # 迁移成功时自己写的凭据
    if any((root / name).is_file() for name in DATA_MARKERS):
        return True
    for name in DATA_DIRS:
        try:
            if any(True for _ in os.scandir(root / name)):
                return True
        except OSError:
            continue
    return False


def migration_complete(root: Path, legacy: Path) -> bool:
    """旧目录里的每一项是不是都已经在新目录里了。

    比 ``has_app_data`` 更贴近「数据真的接过来了」：迁移是一次 copytree，
    内容会一一对应；只要旧目录里还有新目录没有的条目，就不能删。
    """
    if (root / MIGRATED_MARK).is_file():
        return True
    try:
        want = {entry.name for entry in os.scandir(legacy)}
        have = {entry.name for entry in os.scandir(root)}
    except OSError:
        return False
    return want <= have


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def _migrate_legacy(root: Path, legacy: Path) -> bool:
    """把改名前的数据目录搬过来，成功后再删掉旧的。

    先复制到临时目录再改名，复制到一半失败时不会留下半份 ``root``；
    只有完整复制成功才删除旧目录——否则旧令牌和会话会以第二份的形式
    留在磁盘上，卸载程序也管不到。
    """
    if root.exists() or not legacy.is_dir():
        return False
    staging = root.with_name(root.name + ".migrating")
    if staging.exists():
        _rmtree_no_follow(staging)
    try:
        shutil.copytree(legacy, staging)
        staging.rename(root)
    except OSError:
        _rmtree_no_follow(staging)
        return False
    try:
        # 迁移成功的凭据：下面删旧目录时，看到它才敢动手。
        (root / MIGRATED_MARK).write_text("", encoding="utf-8")
    except OSError:
        pass
    _rmtree_no_follow(legacy)
    return True


def root_dir() -> Path:
    """数据目录的路径——只计算，不迁移、不创建。

    给单实例锁这类「还没决定能不能动磁盘」的场合用。
    """
    if is_windows():
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base) / APP_NAME if base else Path.home() / APP_NAME
    if is_macos():
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def boot_dir() -> Path:
    """启动诊断文件（boot-trace.log / startup-error.log）的目录。

    必须是数据目录的**兄弟**，不能是数据目录本身：``data_dir()`` 靠
    「root 存在与否」决定要不要从改名前的旧目录迁移，诊断文件若写进 root，
    就等于在迁移之前先把 root 建出来——迁移会被永久跳过，随后
    ``purge_legacy_dir()`` 把旧目录连令牌一起删掉。
    """
    path = root_dir().with_name(APP_NAME + "-diag")
    try:
        path.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            # 里面有 traceback，可能带家目录路径；POSIX 上和数据目录一样 0700。
            os.chmod(path, 0o700)
    except OSError:
        pass
    _harden_async(path)                # Windows：收紧到当前用户（后台，不挡启动）
    return path


_HARDENED: set[str] = set()
_HARDEN_FAILED: set[str] = set()
_HARDENING: set[str] = set()
_HARDEN_LOCK = threading.Lock()


def _windows_user_sid() -> str:
    """给 icacls 用的当前用户主体。

    以前跑 `whoami /user` 读 SID：冷启动时这个子进程要等系统与杀软把
    `whoami.exe` 扫一遍，实测能把「窗口出现」推迟四五秒。`DOMAIN\\user`
    对 icacls 与 SID 等价，直接读环境变量，零子进程。
    """
    domain = os.environ.get("USERDOMAIN") or ""
    user = os.environ.get("USERNAME") or ""
    if domain and user:
        return "%s\\%s" % (domain, user)
    return ""


def _icacls() -> str:
    """绝对路径：别让 cwd/PATH 里的同名程序替我们改 ACL。"""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", "icacls.exe")


def _harden_dir(path: Path) -> None:
    """把数据目录收紧到「只有当前用户和 SYSTEM」。

    POSIX 是 0700；Windows 上继承来的 ACL 常常让 Users / Everyone 也能读，
    里面虽然有加密，但课程名、作业标题这类元数据不该给同机其他账户看。
    用 icacls 去掉继承并只保留当前用户 + SYSTEM；失败就算了，不能因为
    权限设置失败让程序起不来。
    """
    key = str(path)
    with _HARDEN_LOCK:
        if key in _HARDENED or key in _HARDEN_FAILED:
            return
    ok = False
    try:
        if os.name == "nt":
            user = _windows_user_sid()
            if os.environ.get("VESPER_SKIP_ACL") == "1":
                ok = True               # 主动跳过（测试用），不再重复
            elif not user:
                # 环境变量缺失不等于「已收紧」：记成失败，下次再试。
                logging.getLogger("wsdock.privacy").warning(
                    "拿不到当前用户主体，跳过数据目录 ACL 收紧")
                ok = False
            else:
                ok = True
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                for sid in (user, "SYSTEM"):
                    try:
                        out = subprocess.run(
                            [_icacls(), str(path), "/inheritance:r",
                             "/grant:r", "%s:(OI)(CI)F" % sid],
                            check=False, capture_output=True, timeout=5,
                            creationflags=flags)
                        if out.returncode != 0:
                            ok = False
                    except (OSError, subprocess.SubprocessError):
                        ok = False
                        break
        else:
            try:
                os.chmod(path, 0o700)
                ok = True
            except OSError:
                ok = False
    finally:
        with _HARDEN_LOCK:
            _HARDENING.discard(key)
            (_HARDENED if ok else _HARDEN_FAILED).add(key)


def _harden_async(path: Path) -> None:
    """ACL 收紧丢到后台：icacls 冷启动要几百毫秒到几秒，不能挡着出窗口。

    数据本身是加密的，ACL 是纵深防御；晚几百毫秒收紧可以接受，用户不必
    为此盯着没有窗口的屏幕。
    """
    key = str(path)
    with _HARDEN_LOCK:
        if key in _HARDENED or key in _HARDEN_FAILED or key in _HARDENING:
            return
        _HARDENING.add(key)
    threading.Thread(target=_harden_dir, args=(path,), name="harden",
                     daemon=True).start()


def download_dir() -> Path:
    """系统下载目录；Windows 上它可能被重定向到别的盘，不能写死 ~/Downloads。"""
    try:
        from PySide6.QtCore import QStandardPaths
        location = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DownloadLocation)
        if location:
            return Path(location)
    except Exception:
        pass
    return Path.home() / "Downloads"


def _merge_legacy(root: Path, legacy: Path) -> bool:
    """把旧目录里缺的条目补进新目录（同名不覆盖，新目录优先）。

    用于「新目录是个空壳、却又删不掉（里面留着空的子目录）」的场合：直接
    用它就永远跳过迁移，接着清理会把旧目录连同令牌一起删掉。补进去比删安全。
    """
    moved = False
    try:
        entries = list(os.scandir(legacy))
    except OSError:
        return False
    for entry in entries:
        target = root / entry.name
        if os.path.lexists(target):
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                shutil.copytree(entry.path, target, symlinks=True)
            else:
                shutil.copy2(entry.path, target)
            moved = True
        except OSError:
            continue
    if moved:
        try:
            (root / MIGRATED_MARK).write_text("", encoding="utf-8")
        except OSError:
            pass
    return moved


def data_dir() -> Path:
    root = root_dir()
    legacy = root.parent / LEGACY_NAME
    if root.exists():
        if not legacy.is_dir() or has_user_data(root):
            _harden_async(root)
            return root
        # root 是个空壳（只有空目录/诊断文件）而旧目录里有数据：说明上次迁移
        # 没成，或者历史版本先建了空目录。清掉诊断文件再撤目录；撤不掉就把
        # 旧目录补进来——绝不能用空壳顶替，那等于把旧数据判成残留。
        try:
            entries = list(os.scandir(root))
        except OSError:
            entries = []
        if all(entry.name in DIAG_NAMES for entry in entries):
            for entry in entries:
                try:
                    os.unlink(entry.path)
                except OSError:
                    pass
        try:
            root.rmdir()
        except OSError:
            _merge_legacy(root, legacy)     # 撤不掉：补齐旧数据，保住令牌
            _harden_async(root)
            return root

    if legacy.is_dir():
        if _migrate_legacy(root, legacy):
            _harden_async(root)
            return root
        # 迁移失败（磁盘满、杀软锁文件……）：本次继续用旧目录，下次启动再试。
        # 这里绝不能建一个空的 root——否则下次 root.exists() 成立，迁移被永久跳过，
        # 旧目录里的令牌就成了没人用的孤儿。
        _harden_async(legacy)
        return legacy

    root.mkdir(parents=True, exist_ok=True)
    _harden_async(root)
    return root


def settings_file() -> Path:
    return data_dir() / "settings.json"


def events_file() -> Path:
    """用户自建日程（与 AMS 课程表分开存，刷新课表不会覆盖）。"""
    return data_dir() / "events.json"


def hub_dir() -> Path:
    """插件子系统（审计、启用状态、完整性、命名空间存储）的根目录。

    这四处原各自拼 `data_dir() / "hub"`；改目录结构时漏改一处就会让审计
    写到别处，所以收成一个入口。
    """
    d = data_dir() / "hub"
    d.mkdir(parents=True, exist_ok=True)
    return d


def canvas_token_file() -> Path:
    return data_dir() / "canvas_token.bin"


def ams_token_file() -> Path:
    return data_dir() / "ams_token.bin"


def canvas_session_file() -> Path:
    return data_dir() / "canvas_session.bin"


def ams_session_file() -> Path:
    return data_dir() / "ams_session.bin"


def cookie_map_file() -> Path:
    return data_dir() / "cookies.bin"


def pet_user_dir() -> Path:
    """用户自己导入的形象，放在这里；升级/重装不会丢。"""
    d = data_dir() / "pet"
    d.mkdir(parents=True, exist_ok=True)
    return d


def web_profile_dir() -> Path:
    d = data_dir() / "web-profile"
    d.mkdir(parents=True, exist_ok=True)
    return d


def web_cache_dir() -> Path:
    d = data_dir() / "web-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_file() -> Path:
    return data_dir() / "dock.log"


def write_text_atomic(path: Path, text: str) -> None:
    """先写同目录临时文件再 os.replace：写到一半被杀也不会留下半个 JSON。

    临时名带 pid，并用 `"x"`（O_EXCL）打开——别人预先放好的同名符号链接
    不会被跟随，避免覆写到同用户可写的其它文件。
    """
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    try:
        tmp.unlink()
    except OSError:
        pass
    with open(tmp, "x", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def debug_dir() -> Path:
    d = data_dir() / "debug"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundle_dir() -> Path:
    """Where read-only assets live.

    Running from source: the repo root. Frozen: PyInstaller 6 puts data under
    `_internal/`, but `sys._MEIPASS` has pointed at either the bundle root or
    that folder depending on version — so probe for the one that actually has
    `assets/` instead of assuming.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    exe_dir = Path(sys.executable).resolve().parent
    candidates = []
    if meipass:
        candidates += [Path(meipass), Path(meipass) / "_internal"]
    candidates += [exe_dir, exe_dir / "_internal", Path(__file__).resolve().parent.parent]
    for cand in candidates:
        if (cand / "assets").is_dir():
            return cand
    return Path(meipass) if meipass else Path(__file__).resolve().parent.parent

def purge_web_dirs() -> list[Path]:
    """登录窗的 Chromium 目录里会留 favicon、页面缓存、GPU 缓存。

    cookie 本来就不落盘（NoPersistentCookies），但这些缓存里可能有页面内容，
    所以在启动和退出时都整目录删掉，下次用再建。

    先 ``os.replace`` 改名成 ``*.stale`` 再删：直接 rmtree 一个 QWebEngine
    正在用的 profile，在 Windows 上会撞上被占用的文件，而 rmtree 是逐文件
    删的——于是只删掉一半，profile 坏了、缓存也没清干净。改名是一次原子
    操作，成不成都不留半份；``*.stale`` 下次启动再扫掉。
    """
    removed: list[Path] = []
    for name in ("web-profile", "web-cache"):
        path = data_dir() / name
        stale = path.with_name(path.name + ".stale")
        if os.path.lexists(stale):
            _rmtree_no_follow(stale)                     # 上次留下的（可能是文件）
        if not path.is_dir():
            continue
        try:
            os.replace(path, stale)
        except OSError:
            continue                  # 还在用（文件被占用）：原样留着，不动它
        _rmtree_no_follow(stale)
        removed.append(path)
    return removed


def purge_legacy_dir() -> Path | None:
    """改名前的数据目录：新目录已经接住数据时，旧目录只是第二份残留。

    迁移只在「新目录不存在」时发生；但如果新目录存在、却只有空目录或诊断
    文件，那说明它根本没接住数据——这时候删旧目录就是丢数据。所以必须先确认
    迁移标记在，或者旧目录里的每一项都已经出现在新目录里。
    """
    root = root_dir()
    legacy = root.parent / LEGACY_NAME
    if not (root.is_dir() and legacy.is_dir()):
        return None
    if not migration_complete(root, legacy):
        return None
    if _rmtree_no_follow(legacy):
        return legacy
    return None


def purge_plain_cookies() -> list[Path]:
    """旧版本把登录窗的 cookie 明文留在 web-profile 里。

    现在这个 profile 只放内存（NoPersistentCookies），但升级上来的机器上
    还留着旧的 Cookies 库——启动时清掉，避免继续摊在磁盘上。
    """
    removed: list[Path] = []
    profile = web_profile_dir()
    for rel in ("Cookies", "Cookies-journal", "Network/Cookies", "Network/Cookies-journal"):
        path = profile / rel
        if path.exists():
            try:
                path.unlink()
                removed.append(path)
            except OSError:
                pass
    return removed
