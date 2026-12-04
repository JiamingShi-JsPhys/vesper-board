"""这台机器上落盘的每一样用户数据，都用 AES-256-GCM 加密。

主密钥是 32 字节随机数，只以「操作系统能替我们解开」的形式保存：

  Windows   DPAPI —— 同一 Windows 账户、同一台机器才解得开，文件被拷走没用
  macOS     登录钥匙串（security add-generic-password）
  Linux     Secret Service（secret-tool）
  都没有     0600 的 key.plain —— 和旧令牌的降级路径一致，不假装安全

文件格式：``b"VBX1" + 12 字节 nonce + AESGCM 密文（含 16 字节 tag）``。
AAD 用逻辑名（settings / archived / reminders / log），把文件换名或对调都解不开。
GCM 的 tag 保证了篡改会被发现，而不是解出垃圾数据。

密钥丢了（换账户、重装系统、删了 key.bin）就等于这份数据丢了 —— 这是
「强加密」本身的代价，程序会退回默认设置，而不是解密出一堆乱码。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import struct
import sys
import threading
from pathlib import Path
from typing import Any

from . import paths, security

# append_log() 每次新建一个 LogSink，锁必须跨实例共享；否则 UI 与 Worker
# 同时写日志时，轮转和 append 会互相踩。
_LOG_LOCK = threading.Lock()

MAGIC = b"VBX1"
NONCE = 12
KEY_BYTES = 32
KEY_NAME = "vault-key"        # 钥匙串里的条目名
KEY_FILE = "key.bin"
KEY_PLAIN = "key.plain"
_KC_MARKER = b"KC\n"

log = logging.getLogger("wsdock.vault")

_KEY: bytes | None = None
_KEY_LOCK = threading.Lock()


class VaultError(RuntimeError):
    """密钥不可用或密文被改过。"""


# ------------------------------------------------------------------ 主密钥
def _key_path() -> Path:
    return paths.data_dir() / KEY_FILE


def _plain_key_path() -> Path:
    return paths.data_dir() / KEY_PLAIN


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _store_key(key: bytes) -> None:
    """把主密钥交给系统凭据服务；**绝不**因为 I/O 失败就降级成明文。

    以前这里把所有 `OSError` 都吞掉再写 `key.plain`：磁盘满、目录只读、
    甚至「删掉遗留 key.plain 失败」都会让已经用 DPAPI 保护好的密钥被改写成
    明文，并删掉密文。清理动作和加密动作必须分开。
    """
    path = _key_path()
    plain = _plain_key_path()
    _unlink_quiet(plain)          # 清理失败不该影响「用哪种保护」的判断

    if sys.platform.startswith("win"):
        blob = security.protect_bytes(key)      # 失败 → OSError，直接上抛
        _write_bytes_atomic(path, blob)         # 磁盘失败 → 直接上抛
        return

    if security.keychain_available():
        encoded = base64.b64encode(key).decode("ascii")
        if not security.keychain_put(KEY_NAME, encoded):
            raise VaultError("钥匙串写入失败，拒绝把主密钥降级为明文")
        _write_bytes_atomic(path, _KC_MARKER)
        return

    # 这台机器确实没有系统凭据服务：0600 的明文密钥。比不加密强，但它挡不住
    # 同一用户下的恶意程序，必须在日志/发行说明里明确说明。
    log.warning("本机没有系统凭据服务：主密钥将以明文保存在 %s（权限 0600）",
                plain.name)
    _write_bytes_atomic(plain, base64.b64encode(key))


def key_protection() -> str:
    """当前主密钥的保护方式：dpapi / keychain / plaintext / none / unreadable。"""
    path = _key_path()
    if path.exists():
        try:
            if path.read_bytes() == _KC_MARKER:
                return "keychain"
        except OSError:
            # 「读不出来」不是「没有保护」，启动告警要能区分这两件事。
            return "unreadable"
        if sys.platform.startswith("win"):
            return "dpapi"
    if _plain_key_path().exists():
        return "plaintext"
    return "none"


def _read_key() -> bytes | None:
    """读主密钥；返回 None 只表示「确实没有密钥」。

    文件存在但读不出来 / 解不开时**抛 VaultError**。以前这两种情况都返回
    None，`master_key()` 会以为首次运行、生成新密钥并覆盖 key.bin ——
    一次瞬时的 DPAPI 失败就能让设置、Cookie、审计全部永久解不开。
    """
    path = _key_path()
    if path.exists():
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise VaultError(
                "主密钥文件读不出来（%s），本次不重建密钥" % exc) from exc
        if data == _KC_MARKER:
            raw = security.keychain_get(KEY_NAME)
            if not raw:
                raise VaultError("钥匙串里没有主密钥，本次不重建密钥")
            try:
                key = base64.b64decode(raw)
            except (ValueError, TypeError) as exc:
                raise VaultError("钥匙串里的主密钥格式不对") from exc
            if len(key) != KEY_BYTES:
                raise VaultError("钥匙串里的主密钥长度不对")
            return key
        if sys.platform.startswith("win"):
            try:
                key = security.unprotect_bytes(data)
            except Exception as exc:          # noqa: BLE001 - DPAPI 抛什么都有可能
                raise VaultError(
                    "主密钥解不开（%s），本次不重建密钥" % exc) from exc
            if len(key) != KEY_BYTES:
                raise VaultError("主密钥长度不对")
            return key
        raise VaultError("主密钥格式与本平台不符，本次不重建密钥")

    plain = _plain_key_path()
    if plain.exists():
        try:
            raw = plain.read_bytes()
        except OSError as exc:
            raise VaultError(
                "明文主密钥读不出来（%s），本次不重建密钥" % exc) from exc
        try:
            key = base64.b64decode(raw)
        except (ValueError, TypeError) as exc:
            raise VaultError("明文主密钥格式不对") from exc
        if len(key) != KEY_BYTES:
            raise VaultError("明文主密钥长度不对")
        return key
    return None


def master_key() -> bytes:
    """取主密钥；没有就生成一把并存进系统凭据。

    加锁：日志 handler 在启动阶段就会调这里，与 worker 线程有真实重叠窗口；
    两个线程同时生成会写出两把密钥，后写的那把覆盖文件，先写的那把留在内存，
    结果本次运行加密的数据下次启动全部解不开。
    """
    global _KEY
    with _KEY_LOCK:
        if _KEY is None:
            key = _read_key()          # 读不出来会抛 VaultError，不会走到生成分支
            if key is None:
                key = os.urandom(KEY_BYTES)
                _store_key(key)        # 先落盘，再把密钥发布到 _KEY
                log.info("首次运行：已生成新的数据加密主密钥")
            _KEY = key
        return _KEY


def reset_cache() -> None:
    """测试用：忘掉内存里的密钥，也忘掉写保护。"""
    global _KEY
    with _KEY_LOCK:
        _KEY = None
        _BLOCKED.clear()


# ------------------------------------------------------------------ 加解密
def _aad(name: str) -> bytes:
    return ("VesperBoard/" + name).encode("utf-8")


def is_sealed(blob: bytes) -> bool:
    return blob[:len(MAGIC)] == MAGIC


def seal(name: str, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(NONCE)
    ct = AESGCM(master_key()).encrypt(nonce, data, _aad(name))
    return MAGIC + nonce + ct


def unseal(name: str, blob: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not is_sealed(blob) or len(blob) < len(MAGIC) + NONCE + 16:
        raise VaultError("不是本程序的密文")
    nonce = blob[len(MAGIC):len(MAGIC) + NONCE]
    ct = blob[len(MAGIC) + NONCE:]
    try:
        return AESGCM(master_key()).decrypt(nonce, ct, _aad(name))
    except InvalidTag as exc:
        raise VaultError("密文校验失败（被改过，或密钥不是这一把）") from exc


# ------------------------------------------------------------------ 文件读写
def _write_bytes_atomic(path: Path, data: bytes) -> None:
    """落盘一份只有本用户可读的文件；实现见 `security.write_private_file()`。

    以前这里和 `security._write_atomic()` 是两份各写各的实现：一份先建文件
    再 chmod（有权限窗口），一份连 chmod 都没有。合成一份之后不会再漂。
    """
    security.write_private_file(path, data)


def _scrub(path: Path) -> None:
    """覆盖一遍再删：旧明文不要以「已删除」的名义留在簇里。"""
    try:
        size = path.stat().st_size
        with open(path, "r+b") as fh:
            fh.write(b"\0" * size)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        path.unlink()
    except OSError:
        pass


# 本次运行里解不开的文件。读的时候按空处理（界面不能崩），但绝不允许写回去——
# 用默认值覆盖一份还有救的密文，等于把用户数据删掉。
_BLOCKED: set[str] = set()


def _key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def is_blocked(path: Path) -> bool:
    return _key(path) in _BLOCKED


def release(path: Path) -> None:
    """用户明确要求重建这一份（放弃旧内容）时调用，解除写保护。"""
    _BLOCKED.discard(_key(path))


def read_bytes(name: str, path: Path) -> bytes | None:
    """读密文；碰到旧版本的明文文件就原样返回（调用方下次写入时会转成密文）。"""
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    if not is_sealed(blob):
        return blob
    try:
        data = unseal(name, blob)
    except VaultError:
        _BLOCKED.add(_key(path))
        log.error("%s 解不开（%s），本次只读，不会覆盖", path.name, name)
        return None
    _BLOCKED.discard(_key(path))
    return data


def write_bytes(name: str, path: Path, data: bytes) -> None:
    if is_blocked(path):
        raise VaultError("%s 本次解不开，拒绝用新内容覆盖" % path.name)
    _write_bytes_atomic(path, seal(name, data))


def read_json(name: str, path: Path, default: Any) -> Any:
    raw = read_bytes(name, path)
    if raw is None:
        return default
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def write_json(name: str, path: Path, value: Any) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    write_bytes(name, path, payload)
    # 老版本留下的明文同名文件要清掉，免得成了第二份
    swap = path.with_suffix(path.suffix + ".plain")
    if swap.exists():
        _scrub(swap)


# ------------------------------------------------------------------ 日志
class LogSink:
    """把日志一行一条地封成密文；按大小轮转，读的时候再解开。"""

    def __init__(self, path: Path, max_bytes: int = 1_000_000, backups: int = 2) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.backups = backups

    def append(self, text: str) -> None:
        frame = seal("log", text.encode("utf-8", "replace"))
        record = struct.pack(">I", len(frame)) + frame
        with _LOG_LOCK:
            try:
                size = self.path.stat().st_size
            except OSError:
                size = 0
            if size and size + len(record) > self.max_bytes:
                self._rotate()
            with open(self.path, "ab") as fh:
                fh.write(record)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _rotate(self) -> None:
        for i in range(self.backups, 0, -1):
            src = self.path if i == 1 else self.path.with_name("%s.%d" % (self.path.name, i - 1))
            dst = self.path.with_name("%s.%d" % (self.path.name, i))
            try:
                if i == self.backups and dst.exists():
                    dst.unlink()
                if src.exists():
                    os.replace(src, dst)
            except OSError:
                pass

    def read(self) -> str:
        """把主文件按顺序解开；解不动的地方就停下，返回已经读出来的部分。"""
        with _LOG_LOCK:
            try:
                blob = self.path.read_bytes()
            except OSError:
                return ""
        out: list[str] = []
        pos = 0
        while pos + 4 <= len(blob):
            (length,) = struct.unpack(">I", blob[pos:pos + 4])
            pos += 4
            if length <= 0 or pos + length > len(blob):
                break
            try:
                out.append(unseal("log", blob[pos:pos + length]).decode("utf-8", "replace"))
            except VaultError:
                break
            pos += length
        return "".join(out)


def migrate_plaintext(name: str, path: Path) -> bool:
    """旧版本留在盘上的明文 JSON：原地转成密文。"""
    if not path.is_file():
        return False
    try:
        blob = path.read_bytes()
    except OSError:
        return False
    if not blob or is_sealed(blob):
        return False
    tmp = path.with_name(path.name + ".migrating")
    try:
        tmp.unlink()
    except OSError:
        pass
    try:
        with open(tmp, "xb") as fh:
            fh.write(seal(name, blob))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        _scrub(path)          # 先把旧明文覆盖掉，再换上新密文
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def _split_frames(blob: bytes) -> tuple[list[str], bool]:
    """把「明文 + 密文帧」混排的旧日志拆开。

    帧的开头是 4 字节长度 + MAGIC；明文里也可能碰巧出现 MAGIC，所以必须
    真的解一次，解得开才认定为帧。返回（按顺序的文本片段，是否含明文）。
    """
    marks: list[tuple[int, int, str]] = []
    start = 0
    while True:
        i = blob.find(MAGIC, start)
        if i < 0:
            break
        start = i + 1
        if i < 4:
            continue
        (length,) = struct.unpack(">I", blob[i - 4:i])
        body = blob[i:i + length]
        if length <= 0 or i + length > len(blob):
            continue
        try:
            text = unseal("log", body).decode("utf-8", "replace")
        except VaultError:
            continue
        marks.append((i - 4, i + length, text))
    chunks: list[str] = []
    pos = 0
    has_plain = False
    for begin, finish, text in marks:
        if begin > pos:
            chunks.append(blob[pos:begin].decode("utf-8", "replace"))
            has_plain = True
        chunks.append(text)
        pos = finish
    if pos < len(blob):
        chunks.append(blob[pos:].decode("utf-8", "replace"))
        has_plain = True
    return chunks, has_plain


def migrate_log(path: Path, backups: int = 2) -> bool:
    """旧版本写的是明文日志：把明文部分重新封成帧，再覆盖清零旧文件。"""
    files = [path.with_name("%s.%d" % (path.name, i)) for i in range(backups, 0, -1)]
    files.append(path)
    chunks: list[str] = []
    stale = False
    for f in files:
        if not f.is_file():
            continue
        try:
            blob = f.read_bytes()
        except OSError:
            continue
        if not blob:
            continue
        parts, has_plain = _split_frames(blob)
        chunks.extend(parts)
        stale = stale or has_plain
    if not stale:
        return False
    tmp = path.with_name("%s.%d.migrating" % (path.name, os.getpid()))
    try:
        tmp.unlink()
    except OSError:
        pass
    sink = LogSink(tmp, max_bytes=1 << 40)      # 迁移途中绝不轮转
    for text in chunks:
        if text:
            sink.append(text)
    for f in files:
        if f.is_file():
            _scrub(f)
    os.replace(tmp, path)
    return True


def log_sink() -> LogSink:
    return LogSink(paths.log_file())


def append_log(text: str) -> None:
    """给不走 logging 的几处（登录窗诊断）用的直写入口。"""
    try:
        log_sink().append(text if text.endswith("\n") else text + "\n")
    except Exception:
        pass


class VaultLogHandler(logging.Handler):
    """替换 RotatingFileHandler：同样的格式，落盘换成密文。"""

    def __init__(self, sink: LogSink | None = None) -> None:
        super().__init__()
        self.sink = sink or log_sink()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.sink.append(self.format(record) + "\n")
        except Exception:
            self.handleError(record)
