"""OpenAI 兼容 chat/completions 客户端：只用标准库，SSE 流式。

安全边界（与 AGENTS.md 的网络规矩一致）：

* api_key 只进 Authorization 头，日志里永远只有 host 和模型名；
* 响应按不可信数据处理——错误信息截断后再抛给页面，页面按纯文本渲染；
* cancel 在每个 SSE 块之间检查，随时可中断；中断把已收到的内容交回去，
  不让半截回答白白丢失。

只依赖标准库（urllib），不给打包体积添东西；SSE 用按行迭代就够——
chat/completions 的事件都是单行 ``data: {json}``。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .errors import AiCancelled, AiError

log = logging.getLogger("wsdock.ai")

# 单条发给模型的上下文上限（条数）。超长会话按结尾截取——最近的内容
# 才是用户正在谈的，砍头部比砍尾部安全。
MAX_CONTEXT_MESSAGES = 40


def _endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise AiError("接口地址必须是 http(s) 开头")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _host(base_url: str) -> str:
    try:
        return urlsplit(base_url).netloc or base_url
    except ValueError:
        return base_url


def _raise_http(exc: urllib.error.HTTPError) -> None:
    """HTTP 错误 → 能看懂的话。响应体是别人的输出，截断后再用。"""
    detail = ""
    try:
        body = exc.read()[:2000].decode("utf-8", "replace")
        if body.strip().startswith("{"):
            payload = json.loads(body)
            detail = str((payload.get("error") or {}).get("message") or body)[:300]
        else:
            detail = body[:200]
    except Exception:                   # noqa: BLE001 - 错误体本身不可信
        detail = ""
    code = exc.code
    if code in (401, 403):
        msg = "密钥无效或没有权限"
    elif code == 402:
        msg = "余额不足"
    elif code == 404:
        msg = "接口路径不存在（检查接口地址与版本）"
    elif code == 429:
        msg = "请求太频繁或额度用尽"
    elif code in (301, 302, 303, 307, 308):
        # 令牌只进 Authorization 头，绝不能跟着 30x 挪到别的主机去。
        msg = "接口地址返回重定向（不允许跟随，请直接填最终地址）"
    else:
        msg = f"接口返回 {code}"
    raise AiError(f"{msg}：{detail}" if detail else msg)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """一律不跟随重定向：网关 30x 时把令牌带去别处就是泄露。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def trim_messages(messages: list[dict], limit: int = MAX_CONTEXT_MESSAGES
                  ) -> list[dict]:
    """把会话消息裁到最近 limit 条，但 system 头永远保留在最前。"""
    if len(messages) <= limit:
        return list(messages)
    head = [m for m in messages[:1] if m.get("role") == "system"]
    tail = messages[-(limit - len(head)):] if limit > len(head) else []
    return head + tail


def chat(base_url: str, api_key: str, model: str, messages: list[dict], *,
         temperature: float | None = None, cancel=None, on_delta=None,
         connect_timeout: float = 10.0, read_timeout: float = 120.0) -> dict:
    """一次对话补全，返回 {"content", "usage", "elapsed"}。

    流式优先；供应商不理会 stream 时回退整包 JSON。on_delta(delta) 逐段
    回调增量文本（在工作线程里执行，页面层自己负责切回 UI 线程）。
    取消抛 AiCancelled；其余失败抛 AiError（中文，可直接展示）。
    """
    if not api_key:
        raise AiError("还没有填密钥")
    if not model:
        raise AiError("还没有填模型名")
    url = _endpoint(base_url)
    host = _host(base_url)
    payload = {"model": model, "messages": trim_messages(messages),
               "stream": True}
    if temperature is not None:
        payload["temperature"] = float(temperature)
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json",
                 "Accept": "text/event-stream"},
        method="POST")
    log.info("AI 请求 %s model=%s msgs=%d", host, model, len(messages))
    started = time.perf_counter()
    try:
        response = _OPENER.open(request, timeout=connect_timeout)
    except urllib.error.HTTPError as exc:
        _raise_http(exc)
    except urllib.error.URLError as exc:
        raise AiError(f"连不上 {host}：{getattr(exc, 'reason', exc)}") from exc
    except OSError as exc:
        raise AiError(f"连不上 {host}：{exc}") from exc

    chunks: list[str] = []
    usage: dict = {}

    def _cancelled() -> bool:
        return cancel is not None and cancel.is_set()

    try:
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "event-stream" in content_type:
            # 恶意端点可以一行永不换行地灌数据：单行与总量都要有上限，
            # 不然 OOM 就是泄露之外的另一种事故。
            max_line, max_total = 2 * 1024 * 1024, 8 * 1024 * 1024
            received = 0
            for raw_line in response:
                if _cancelled():
                    raise AiCancelled("已取消")
                if len(raw_line) > max_line:
                    raise AiError("响应单行超长，已断开（接口行为异常）")
                received += len(raw_line)
                if received > max_total:
                    raise AiError("响应超过大小上限，已断开（接口行为异常）")
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except ValueError:
                    continue            # 心跳行/注释行：直接跳过
                if not isinstance(event, dict):
                    continue            # data: [1,2,3] 之类：不是事件
                if isinstance(event.get("usage"), dict) and event["usage"]:
                    usage = event["usage"]
                choices = event.get("choices") or []
                if not choices:
                    continue
                delta = (choices[0].get("delta") or {}).get("content")
                if delta:
                    chunks.append(delta)
                    if on_delta is not None:
                        on_delta(delta)
        else:
            # 供应商不理会 stream：整包 JSON 回退
            if _cancelled():
                raise AiCancelled("已取消")
            body = response.read()[:8 * 1024 * 1024].decode("utf-8", "replace")
            try:
                event = json.loads(body)
            except ValueError as exc:
                raise AiError(f"响应不是有效 JSON：{exc}") from exc
            err = event.get("error")
            if err:
                raise AiError(str((err or {}).get("message") or err)[:300])
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
            choices = event.get("choices") or []
            content = ((choices[0].get("message") or {}).get("content")
                       if choices else "") or ""
            if content:
                chunks.append(content)
                if on_delta is not None:
                    on_delta(content)
    except AiError:
        raise
    except OSError as exc:              # 中途断流：已收到的内容交回去
        log.warning("流式读取中断：%s", exc)
        if not chunks:
            raise AiError(f"响应中断：{exc}") from exc
    finally:
        try:
            response.close()
        except Exception:               # noqa: BLE001 - 关不掉就算了
            pass

    content = "".join(chunks)
    if not content:
        raise AiError("接口没有返回内容（检查模型名是否正确）")
    return {"content": content, "usage": usage,
            "elapsed": time.perf_counter() - started}


def ping(base_url: str, api_key: str, model: str) -> float:
    """发一条最小消息验证配置，返回耗时秒。失败抛 AiError。"""
    started = time.perf_counter()
    chat(base_url, api_key, model,
         [{"role": "user", "content": "hi"}], read_timeout=30.0)
    return time.perf_counter() - started
