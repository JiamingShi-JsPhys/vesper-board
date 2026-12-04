"""校内服务的固定主机名——只此一份。

同一组主机名同时决定三件事：

* `settings.safe_base_url()` 认可的 base URL（配置被改坏时回退默认）；
* `CookieAuth` 允许把 cookie 分发给哪些域（插件的授权边界）；
* `LoginWindow` 收 cookie 时认哪些域。

散在三处时，新增一个服务（比如教务系统）很容易只改一处：设置里能填、
插件却永远拿不到会话，或者反过来——插件声明了、设置层却把它打回默认。
"""

from __future__ import annotations

CANVAS_HOST = "canvas.westlake.edu.cn"
AMS_HOST = "ams.westlake.edu.cn"
IAM_HOST = "iam.westlake.edu.cn"

# 精确到服务，不含整个 westlake.edu.cn —— 校园域下还有大量与课表无关的系统。
SERVICES = (CANVAS_HOST, AMS_HOST, IAM_HOST)

# 登录窗口允许导航/收 cookie 的父域（含子域）。
CAMPUS_DOMAIN = "westlake.edu.cn"
