# 随包插件目录

这个目录是仓库里**所有可选插件**的唯一来源。插件中心点「＋」安装、点
「检查更新」比对版本，都以这里为准。

## 约定

```
catalog/
├─ <plugin-id>/
│  ├─ manifest.toml      # id 必须与目录名一致
│  ├─ plugin.py          # entry = "plugin"
│  └─ ...                # 插件自己的包/资源
└─ README.md
```

- 新插件：在本目录下新建 `<plugin-id>/`，不要再放到 `wsdock/` 其它位置，
  也不要新建第二个插件根目录。
- **升级插件必须升 `manifest.toml` 里的 `version`**：插件中心只比较版本号；
  代码改了但版本号没变，不会被识别成更新。
- 本目录里**不要放 `__init__.py`**。同级的 `wsdock/hub/catalog.py` 是模块，
  一旦这里成为常规 Python 包，`from . import catalog` 会优先导入目录，
  整个插件市场会变成「没有 available()」。
- 插件代码与宿主同进程运行。只放经过审查的代码；用户自己导入的插件走
  「导入…」的 zip 通道，不经过这里。
- 打包时 `packaging/WestlakeDock.spec` 会把整个目录带进安装包；目录里的
  `__pycache__` 会在打包脚本里清掉，不要提交。

## 现有插件

| id | 名称 | 说明 |
|---|---|---|
| `vesper.convert` | 文件处理 | 多步流水线：改名、归档、删重、打包、图片压缩、文档取字、格式互转 |
| `westlake.drawer` | 西湖 Drawer 知识库 | 课程、笔记与工具，三级筛选与检索，PDF 直接下载 |
