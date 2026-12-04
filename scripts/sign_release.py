"""发版时给 `SHA256SUMS.txt` 签一个离线签名。

用法：

    python scripts/sign_release.py generate          # 第一次：生成私钥并打印公钥
    python scripts/sign_release.py sign dist/installer

`generate` 只该跑一次：公钥写进 `wsdock/update_sign.py` 之后，换钥等于换信任
根，已经装出去的版本会拒绝新签名。私钥默认放 `~/.vesper-board/`，**不要**
提交进仓库，也不要放到任何 CI 里——那等于把「发布者是谁」的证据交出去。

`sign` 读目标目录里的 `SHA256SUMS.txt`，写出 `SHA256SUMS.txt.sig`（base64 的
64 字节 Ed25519 签名）。装包前应用会先验这个签名，再拿清单里的 sha256 去比
安装包，两步都过才允许静默安装。
"""

from __future__ import annotations

import argparse
import base64
import os
import stat
import sys
from pathlib import Path

DEFAULT_KEY = Path.home() / ".vesper-board" / "update-signing-key.pem"
SUMS_NAME = "SHA256SUMS.txt"


def _load_key(path: Path):
    from cryptography.hazmat.primitives import serialization

    if not path.is_file():
        raise SystemExit("找不到私钥：%s\n先跑一次 python scripts/sign_release.py generate"
                         % path)
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def _public_b64(key) -> str:
    from cryptography.hazmat.primitives import serialization

    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def cmd_generate(args) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = Path(args.key).expanduser()
    if path.exists() and not args.force:
        raise SystemExit("%s 已经存在。换钥会影响已发布的版本，确实要换就加 --force"
                         % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    print("私钥：%s" % path)
    print("公钥（写进 wsdock/update_sign.py 的 UPDATE_PUBKEY）：")
    print(_public_b64(key))
    return 0


def cmd_sign(args) -> int:
    target = Path(args.target)
    source = target if target.is_file() else target / SUMS_NAME
    if not source.is_file():
        raise SystemExit("找不到要签的文件：%s" % source)
    key = _load_key(Path(args.key).expanduser())
    payload = source.read_bytes()
    out = source.with_name(source.name + ".sig")
    out.write_text(base64.b64encode(key.sign(payload)).decode() + "\n",
                   encoding="ascii")
    print("已签名：%s -> %s" % (source, out))
    print("公钥：%s" % _public_b64(key))
    return 0


def cmd_verify(args) -> int:
    """用仓库里内置的公钥验一次，确认签名和程序信任的根一致。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from wsdock import update_sign

    source = Path(args.target)
    sig_path = source.with_name(source.name + ".sig")
    if not sig_path.is_file():
        raise SystemExit("找不到签名：%s" % sig_path)
    signature = update_sign.signature_from_text(
        sig_path.read_text(encoding="ascii", errors="replace"))
    ok = update_sign.verify(source.read_bytes(), signature)
    print("签名校验：%s" % ("通过" if ok else "不通过"))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="给发布校验值做离线签名")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="生成私钥并打印公钥")
    gen.add_argument("--key", default=str(DEFAULT_KEY))
    gen.add_argument("--force", action="store_true", help="覆盖已有私钥（危险）")
    gen.set_defaults(func=cmd_generate)

    sign = sub.add_parser("sign", help="给 SHA256SUMS.txt 生成 .sig")
    sign.add_argument("target",
                      help="安装包目录（里面要有 SHA256SUMS.txt）或单个文件")
    sign.add_argument("--key", default=str(DEFAULT_KEY))
    sign.set_defaults(func=cmd_sign)

    verify = sub.add_parser("verify", help="用程序内置公钥验签名")
    verify.add_argument("target",
                        help="被签的文件（例如 dist/installer/SHA256SUMS.txt）")
    verify.set_defaults(func=cmd_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
