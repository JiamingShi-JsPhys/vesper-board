"""AMS 会话的纯 HTTP 静默续期。

AMS（树维 eams-portal）真正的 SSO 入口是 ``https://ams.westlake.edu.cn/sso/login``，
**不在** ``/portal-service`` 下面。那一层有个认证过滤器：会话失效时会把所有
请求（连登录入口一起）吞成空 200，拿着失效 SESSION 去换票必然死锁——
QWebEngine 里看到的「停在 idp/authCenter/authenticate 不动」就是这个原因。

实测链路（2026-12-04，纯 HTTP，1 秒内完成）：

    GET  /sso/login
      -> 302 iam/cas/login?service=https://ams.westlake.edu.cn/sso/login
      -> 302 iam/idp/authCenter/authenticate?service=...
      -> 200 页面里已经嵌好 ticket（浏览器靠 JS 自动提交，正则就能取）
    GET  /sso/login?ticket=ST-xxx
      -> 302 + Set-Cookie: SESSION
    GET  /sso/login
      -> 302 + Set-Cookie: rememberMe

全程只有 302，不需要浏览器、不需要用户输入；只要 IAM 的 ``usk`` 还有效，
就能换到一份新的 AMS 会话。这也是「每次启动都要重新登录 AMS」的根治办法。
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, urljoin

import requests

from . import session as session_store
from .net import GuardedSession, set_cookies

log = logging.getLogger("wsdock.sso")

AMS_BASE = "https://ams.westlake.edu.cn"
IAM_BASE = "https://iam.westlake.edu.cn"
ENTRY = AMS_BASE + "/sso/login"
IAM_CAS = IAM_BASE + "/cas/login?service=" + quote(ENTRY, safe="")

# IAM 每次握手都会重发 REQID；回放上一次的旧值，authenticate 页会认为请求对不上。
_SKIP = {"reqid"}

_TICKET = re.compile(r"ticket=(ST-[A-Za-z0-9\-]+)")
_ALLOWED = (AMS_BASE + "/", IAM_BASE + "/")
MAX_HOPS = 10


def _iam_cookies() -> dict[str, str]:
    """盘上现存的 IAM 会话（一次性握手 cookie 不回放）。"""
    records = session_store.load_cookie_records(include_expired=True)
    out: dict[str, str] = {}
    for record in records.get("iam.westlake.edu.cn", []):
        name = record.get("name") or ""
        if not name or name.lower() in _SKIP:
            continue
        out[name] = record.get("value") or ""
    return out


def _follow(session: requests.Session, url: str, timeout: float):
    """只跟校内 https 的 3xx，返回 (最后一跳的响应, 最终 URL)。

    后端偶尔把 Location 拼成 ``http://ams.../home/``（反向代理没带
    X-Forwarded-Proto），这里原地升回 https 再走，ticket 不会丢。
    """
    resp = None
    for _ in range(MAX_HOPS):
        resp = session.get(url, timeout=timeout, allow_redirects=False)
        location = (resp.headers.get("Location") or "").strip()
        if resp.status_code not in (301, 302, 303, 307, 308) or not location:
            return resp, url
        nxt = urljoin(url, location)
        if nxt.startswith("http://"):
            nxt = "https://" + nxt[len("http://"):]
        if not nxt.startswith(_ALLOWED):
            # 只记协议、主机和路径：query 里可能带 ticket=ST-…，那是
            # 一次性的 CAS 票根，进日志就等于把凭据交出去。
            log.info("AMS 续期：拒绝离开校内域名 %s", nxt.split("?", 1)[0][:100])
            return resp, url
        url = nxt
    return resp, url


def _extract_ticket(resp: requests.Response) -> str:
    match = _TICKET.search(resp.text or "")
    if match:
        return match.group(1)
    match = _TICKET.search(resp.headers.get("Location") or "")
    return match.group(1) if match else ""


def _works(session: requests.Session, cookies: dict[str, str], timeout: float) -> bool:
    """新会话到底能不能用——只看「有没有 cookie」是不够的。"""
    probe = GuardedSession()
    probe.headers.update({"Accept": "application/json",
                          "User-Agent": "VesperBoard/1.0"})
    set_cookies(probe.cookies, AMS_BASE, cookies)
    try:
        resp = probe.get(AMS_BASE + "/portal-service/api/v1/home/index",
                         params={"identity": "STUDENT"}, timeout=timeout)
        data = resp.json()
        return isinstance(data, dict) and data.get("code") == 0
    except (requests.RequestException, ValueError):
        return False
    finally:
        probe.close()


def renew_ams(timeout: float = 12.0) -> dict[str, str]:
    """用 IAM 会话换一份新的 AMS 会话。成功返回 ``{name: value}``，否则 ``{}``。

    只读盘上的 IAM cookie，不修改任何文件；调用方负责把结果存进
    ``session_store.save_ams_cookies()``。
    """
    iam = _iam_cookies()
    if not iam.get("usk"):
        log.info("AMS 续期：本地没有 IAM 会话（usk），无法静默续期")
        return {}

    session = GuardedSession()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 VesperBoard/1.0",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    set_cookies(session.cookies, IAM_BASE, iam)
    try:
        page, _ = _follow(session, IAM_CAS, timeout)
        ticket = _extract_ticket(page)
        if not ticket:
            log.info("AMS 续期：CAS 没有签票（IAM 会话多半也过期了）")
            return {}
        _follow(session, ENTRY + "?ticket=" + ticket, timeout)

        ams = {c.name: c.value for c in session.cookies
               if "ams.westlake.edu.cn" in (c.domain or "")}
        if not ams.get("SESSION"):
            log.info("AMS 续期：换票后没有拿到 SESSION")
            return {}
        if not _works(session, ams, timeout):
            log.info("AMS 续期：新会话自检没通过")
            return {}
        log.info("AMS 续期：成功，拿到 %d 个 cookie（%s）",
                 len(ams), ",".join(sorted(ams)))
        return ams
    except requests.RequestException as exc:
        log.info("AMS 续期：网络异常 %s", exc.__class__.__name__)
        return {}
    finally:
        session.close()
