"""Windows 安装包的 Authenticode 状态。

这一层挡的是「签名存在但已失效」：把合法签名文件改几个字节、用不受信任的
根签、证书过期或被吊销。这类文件 `sha256` 是算得通的（字节就是那些字节），
只有系统自己的验签器能判出问题。

当前发布还没有代码签名证书，所以未签名**不能**当拒绝条件——否则一个更新都
装不上。等证书到手，把 `REQUIRE_SIGNED` 打开即可，调用方不用改。
"""

from __future__ import annotations

import ctypes
import logging
import os
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger("wsdock.update_trust")

OK = "ok"
UNSIGNED = "unsigned"
REJECT = "reject"
UNVERIFIED = "unverified"
UNKNOWN = "unknown"
# 这台机器上根本没有 Authenticode 这套东西（非 Windows）。它与「验不过」是
# 两件事：安装包是 NSIS 生成的 exe，只有 Windows 会去执行它。
NOT_APPLICABLE = "n/a"

# 拿到代码签名证书后改成 True：未签名（以及吊销状态查不到）将不再允许静默安装。
REQUIRE_SIGNED = False

# `WinVerifyTrust` 的返回码：这三个都表示「这个文件根本没有签名」。
_NO_SIGNATURE = {
    0x800B0100,   # TRUST_E_NOSIGNATURE
    0x800B0003,   # TRUST_E_SUBJECT_FORM_UNKNOWN
    0x800B0001,   # TRUST_E_PROVIDER_UNKNOWN
}
# 有签名，但吊销状态没查到（离线、CRL 取不到）。既不能说它好，也不能说它坏；
# 与「未签名」同一档处理——没有证书的现在放行，有证书之后一律拒绝。
_UNVERIFIABLE = {
    0x80092013,   # CRYPT_E_REVOCATION_OFFLINE
    0x800B010E,   # CERT_E_REVOCATION_FAILURE
}
# 有一个签名，但验不过。任何一条都足以拒绝执行。
_BAD_SIGNATURE = {
    0x80096010: "TRUST_E_BAD_DIGEST",
    0x80096004: "TRUST_E_CERT_SIGNATURE",
    0x80096005: "TRUST_E_TIME_STAMP",
    0x80096002: "TRUST_E_NO_SIGNER_CERT",
    0x80096019: "TRUST_E_BASIC_CONSTRAINTS",
    0x800B0002: "TRUST_E_ACTION_UNKNOWN",
    0x800B0004: "TRUST_E_SUBJECT_NOT_TRUSTED",
    0x800B0101: "CERT_E_EXPIRED",
    0x800B0102: "CERT_E_VALIDITYPERIODNESTING",
    0x800B0105: "CERT_E_CRITICAL",
    0x800B0106: "CERT_E_PURPOSE",
    0x800B0107: "CERT_E_ISSUERCHAINING",
    0x800B0108: "CERT_E_MALFORMED",
    0x800B0109: "CERT_E_UNTRUSTEDROOT",
    0x800B010A: "CERT_E_CHAINING",
    0x800B010B: "TRUST_E_FAIL",
    0x800B010C: "CERT_E_REVOKED",
    0x800B010D: "CERT_E_UNTRUSTEDTESTROOT",
    0x800B010F: "CERT_E_CN_NO_MATCH",
    0x800B0110: "CERT_E_WRONG_USAGE",
    0x800B0111: "TRUST_E_EXPLICIT_DISTRUST",
    0x80092012: "CRYPT_E_REVOKED",
    0x80092026: "CRYPT_E_SECURITY_SETTINGS",
    0x80090006: "NTE_BAD_SIGNATURE",
}

_WTD_UI_NONE = 2
# 查整条链的吊销状态。配合 `_WTD_CACHE_ONLY_URL_RETRIEVAL`：只用本地已有的
# CRL，不为了吊销列表在离线下卡十几秒。查不到时落 `_UNVERIFIABLE`，不会被
# 当成「验过了」。
_WTD_REVOKE_WHOLECHAIN = 2
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
_WTD_CACHE_ONLY_URL_RETRIEVAL = 0x00001000


def policy(status: int) -> str:
    """把 `WinVerifyTrust` 的返回码映射成五种结论。

    认不出来的返回码归到 `unknown`，而 `unknown` 不放行：这里宁可让用户
    退回浏览器手动装，也不替「没见过的错误」背书。
    """
    value = int(status) & 0xFFFFFFFF
    if value == 0:
        return OK
    if value in _NO_SIGNATURE:
        return UNSIGNED
    if value in _UNVERIFIABLE:
        return UNVERIFIED
    if value in _BAD_SIGNATURE:
        return REJECT
    return UNKNOWN


def allows_install(verdict: str) -> bool:
    """能不能执行这个安装包。

    `UNKNOWN` 一律拒绝：调用失败、返回码没认出来——这些都不是「验过了」，
    只是「没验成」。`NOT_APPLICABLE` 放行：非 Windows 上不存在 Authenticode，
    把它当成验签失败只会让别的平台上的测试与预览全线报错。
    `UNSIGNED` 与 `UNVERIFIED` 按 `REQUIRE_SIGNED` 走：现在没有证书，两者都
    放行；证书到手后收紧。
    """
    if verdict in (OK, NOT_APPLICABLE):
        return True
    if verdict in (UNSIGNED, UNVERIFIED):
        return not REQUIRE_SIGNED
    return False


class _Guid(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _FileInfo(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD),
                ("pcwszFilePath", wintypes.LPCWSTR),
                ("hFile", wintypes.HANDLE),
                ("pgKnownSubject", ctypes.c_void_p)]


class _TrustData(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD),
                ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p),
                ("dwUIChoice", wintypes.DWORD),
                ("fdwRevocationChecks", wintypes.DWORD),
                ("dwUnionChoice", wintypes.DWORD),
                ("pFile", ctypes.POINTER(_FileInfo)),
                ("dwStateAction", wintypes.DWORD),
                ("hWVTStateData", wintypes.HANDLE),
                ("pwszURLReference", wintypes.LPWSTR),
                ("dwProvFlags", wintypes.DWORD),
                ("dwUIContext", wintypes.DWORD),
                ("pSignatureSettings", ctypes.c_void_p)]


# WINTRUST_ACTION_GENERIC_VERIFY_V2
_ACTION = _Guid(0x00AAC56B, 0xCD44, 0x11D0,
                (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0,
                                     0x4F, 0xC2, 0x95, 0xEE))


_verify = None


def _verify_func():
    """`WinVerifyTrust` 的句柄，建一次就够（每次 inspect 都重新 WinDLL 没必要）。"""
    global _verify
    if _verify is None:
        func = ctypes.WinDLL("wintrust", use_last_error=True).WinVerifyTrust
        func.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.c_void_p]
        func.restype = wintypes.LONG
        _verify = func
    return _verify


def _win_verify(path: Path) -> int:
    """调用系统验签器，返回 HRESULT。"""
    verify = _verify_func()

    info = _FileInfo()
    info.cbStruct = ctypes.sizeof(info)
    info.pcwszFilePath = str(path)

    data = _TrustData()
    data.cbStruct = ctypes.sizeof(data)
    data.dwUIChoice = _WTD_UI_NONE
    data.fdwRevocationChecks = _WTD_REVOKE_WHOLECHAIN
    data.dwUnionChoice = _WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(info)
    data.dwStateAction = _WTD_STATEACTION_VERIFY
    # 只查本地缓存：下载完马上要启动，不能为了吊销列表在离线下卡十几秒。
    data.dwProvFlags = _WTD_CACHE_ONLY_URL_RETRIEVAL
    status = -1
    try:
        status = verify(None, ctypes.byref(_ACTION), ctypes.byref(data))
    finally:
        data.dwStateAction = _WTD_STATEACTION_CLOSE
        try:
            verify(None, ctypes.byref(_ACTION), ctypes.byref(data))
        except Exception:                 # noqa: BLE001 - 关状态失败不影响结论
            pass
    return int(status)


def inspect(path) -> str:
    """读一个 exe 的签名状态。

    非 Windows 返回 `n/a`；文件不存在或调用失败返回 `unknown`（不放行）。
    """
    if os.name != "nt":
        return NOT_APPLICABLE
    try:
        target = Path(path)
        if not target.is_file():
            log.warning("安装包不存在，无法验签：%s", target)
            return UNKNOWN
        status = _win_verify(target)
    except Exception:                     # noqa: BLE001 - 读不到就当未知
        log.warning("读取安装包的签名状态失败：%s", path, exc_info=True)
        return UNKNOWN
    verdict = policy(status)
    if verdict == REJECT:
        name = _BAD_SIGNATURE.get(status & 0xFFFFFFFF, "")
        log.warning("安装包带有无效的代码签名（0x%08X %s）",
                    status & 0xFFFFFFFF, name)
    elif verdict == UNVERIFIED:
        log.warning("安装包有签名，但吊销状态没查到（0x%08X）", status & 0xFFFFFFFF)
    elif verdict == UNSIGNED:
        log.info("安装包没有代码签名，本次只依赖 sha256 与离线签名清单")
    elif verdict == UNKNOWN:
        log.warning("安装包验签结果无法判定（0x%08X），不放行", status & 0xFFFFFFFF)
    return verdict
