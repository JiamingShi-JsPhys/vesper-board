"""为发行包生成 SHA256SUMS、build-manifest 与最小 CycloneDX SBOM。

用法：
    python packaging/release_manifest.py VesperBoard-1.1.0-beta.3-win-x64.zip

输出写在压缩包旁边：
    <zip>.sha256          校验值（sha256sum 兼容格式）
    build-manifest.json   git 提交、Python / PySide6 / PyInstaller 版本
    sbom.cdx.json         直接依赖清单（CycloneDX 1.4）
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=str(PROJECT), capture_output=True,
                             text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _requirements() -> list[tuple[str, str]]:
    path = PROJECT / "requirements.txt"
    if not path.exists():
        return []
    out: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*==\s*([^\s#]+)", line)
        if match:
            out.append((match.group(1), match.group(2)))
    return out


_RUNTIME_DEPS = {
    "pyside6", "shiboken6", "requests", "urllib3", "certifi", "idna",
    "charset-normalizer", "cryptography", "cffi", "pycparser",
}


def _installed_deps() -> list[tuple[str, str, str]]:
    """构建环境里实际装着的运行时依赖（含传递依赖）及其版本/许可证。"""
    import importlib.metadata as md

    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    try:
        distributions = list(md.distributions())
    except Exception:
        return out
    for dist in distributions:
        try:
            name = str(dist.metadata.get("Name") or "")
            key = name.lower().replace("_", "-")
            if not name or key not in _RUNTIME_DEPS or key in seen:
                continue
            version = str(dist.version or "")
            license_text = str(dist.metadata.get("License") or "").strip()
            seen.add(key)
            out.append((name, version, license_text[:80]))
        except Exception:
            continue
    return sorted(out, key=lambda item: item[0].lower())


def _version() -> str:
    try:
        from wsdock.version import VERSION
        return VERSION
    except Exception:
        return "unknown"


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    target = Path(sys.argv[1]).resolve()
    if not target.is_file():
        print("file not found: %s" % target)
        return 1

    digest = sha256(target)
    line = "%s  %s\n" % (digest, target.name)
    (target.with_name(target.name + ".sha256")).write_text(line, encoding="utf-8")
    (target.with_name("SHA256SUMS")).write_text(line, encoding="utf-8")

    try:
        import PyInstaller
        pyinstaller = PyInstaller.__version__
    except Exception:
        pyinstaller = "unknown"
    try:
        import PySide6
        pyside6 = PySide6.__version__
    except Exception:
        pyside6 = "unknown"

    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    manifest = {
        "product": "VesperBoard",
        "version": _version(),
        "file": target.name,
        "sha256": digest,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": {
            "commit": _git("rev-parse", "HEAD"),
            "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": dirty,
        },
        "build": {
            "python": platform.python_version(),
            "pyside6": pyside6,
            "pyinstaller": pyinstaller,
            "platform": platform.platform(),
        },
    }
    (target.with_name("build-manifest.json")).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    components = [
        {"type": "library", "name": "PySide6", "version": pyside6},
        {"type": "library", "name": "Python", "version": platform.python_version()},
        {"type": "library", "name": "PyInstaller", "version": pyinstaller},
    ]
    seen = {c["name"].lower().replace("_", "-") for c in components}
    for name, version, license_text in _installed_deps():
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        seen.add(key)
        component = {"type": "library", "name": name, "version": version}
        if license_text:
            component["licenses"] = [{"license": {"name": license_text}}]
        components.append(component)
    for name, version in _requirements():          # 构建环境里查不到时的兜底
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        seen.add(key)
        components.append({"type": "library", "name": name, "version": version})
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.4",
        "version": 1,
        "metadata": {
            "timestamp": manifest["generated_at"],
            "component": {"type": "application", "name": "VesperBoard",
                          "version": manifest["version"]},
        },
        "components": components,
    }
    (target.with_name("sbom.cdx.json")).write_text(
        json.dumps(sbom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("SHA-256: %s" % digest)
    print("written: %s.sha256 / SHA256SUMS / build-manifest.json / sbom.cdx.json"
          % target.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
