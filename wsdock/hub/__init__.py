"""校园整合层的插件框架。

核心只做五件事：加载插件、发会话、给加密存储、拦写操作、渲染声明式视图。
业务全部在插件里 —— 内置的 Canvas / 课表也只是「随包分发的插件」。
"""

from __future__ import annotations

from . import catalog
from .actions import ActionGate, ActionRequest, ActionTicket, audit_log
from .api import HostAPI, PermissionDenied
from .auth import AuthBroker, AuthError, CookieAuth, OidcAuth, OidcConfig
from .manifest import (API_VERSION, ManifestError, PluginManifest, load_file,
                       parse)
from .registry import HubRegistry
from .store import PluginStore

__all__ = [
    "API_VERSION", "ActionGate", "ActionRequest", "ActionTicket", "AuthBroker",
    "AuthError", "CookieAuth", "HostAPI", "HubRegistry", "ManifestError",
    "OidcAuth", "OidcConfig", "PermissionDenied", "PluginManifest",
    "PluginStore", "audit_log", "catalog", "load_file", "parse",
]
