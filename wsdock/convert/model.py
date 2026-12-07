"""一条规则 = 一串步骤；每个步骤可以只作用于满足条件的文件。

这套模型是从「一次转换一个目标格式」长出来的：转换只是众多步骤里的一个，
重命名、移动、删除、打包、图片压缩都可以串在同一条流水线上，前一步改过的
路径会传给后一步（`rename → move → convert` 能连着跑）。

三个刻意的取舍：

* 步骤是纯数据（`Step` + `Filter`），能直接存成 JSON。规则因此可以导出、
  分享、手改，不需要把代码塞进配置里。
* 过滤条件在**每一步**上，而不是整条规则上。一份规则里可以「图片压缩、
  文档转文本、其余打包」，这是单步转换做不到的。
* 未知步骤类型不猜、不静默跳过：加载时直接报错。规则文件来自用户，静默
  忽略一个拼错的 `type` 会让整条流水线少做一件事而没人发现。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# 步骤类型 -> 中文名。界面、报告、历史都用这一份，避免同一件事出现三种叫法。
STEP_LABELS: dict[str, str] = {
    "rename": "重命名",
    "move": "移动到",
    "copy": "复制到",
    "delete": "删除",
    "dedup": "清理重复",
    "zip": "打包 zip",
    "tar": "打包 tar.gz",
    "extract": "解压",
    "image": "图片处理",
    "convert": "格式转换",
    "doc_to_text": "文档转文本",
    "doc_to_md": "文档转 Markdown",
    "text_replace": "查找替换",
    "text_normalize": "文本规范化",
    "text_encoding": "转换编码",
    "audio_convert": "音频转格式",
    "audio_normalize": "音量归一",
    "tex": "TeX 编译",
}

# 这些步骤会改动/删除原文件，执行前必须在确认框里逐条列出来。
# `text_*` 三个步骤带 `in_place` 时也算写操作，由 `executor.writes_of()` 补上。
WRITE_STEPS = frozenset({"rename", "move", "delete", "dedup", "extract"})
# 这些步骤产生新文件，原文件不动。
READ_STEPS = frozenset({"copy", "zip", "tar", "image", "convert", "doc_to_text",
                        "doc_to_md", "text_replace", "text_normalize",
                        "text_encoding", "audio_convert", "audio_normalize",
                        "tex"})

_IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff")
_TEXT_EXTS = ("txt", "md", "markdown", "py", "js", "ts", "csv", "json", "log",
              "yaml", "yml", "xml", "html", "css", "java", "c", "cpp", "go", "sh")
_DOC_EXTS = ("docx", "pptx", "xlsx", "xlsm")


def _exts(values) -> tuple[str, ...]:
    out: list[str] = []
    for item in values or ():
        text = str(item).strip().lower().lstrip(".")
        if text and text not in out:
            out.append(text)
    return tuple(out)


def _size(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, number)


@dataclass(frozen=True)
class Filter:
    """步骤的适用范围；全部为空表示「所有文件」。"""

    exts: tuple[str, ...] = ()
    min_size: int | None = None
    max_size: int | None = None
    name_contains: str = ""

    def matches(self, name: str, ext: str, size: int) -> bool:
        if self.exts and ext.lower().lstrip(".") not in self.exts:
            return False
        if self.min_size is not None and size < self.min_size:
            return False
        if self.max_size is not None and size > self.max_size:
            return False
        if self.name_contains and self.name_contains.lower() not in name.lower():
            return False
        return True

    def empty(self) -> bool:
        return not (self.exts or self.min_size is not None
                    or self.max_size is not None or self.name_contains)

    def summary(self) -> str:
        if self.empty():
            return "全部文件"
        parts: list[str] = []
        if self.exts:
            parts.append("、".join("." + item for item in self.exts))
        if self.min_size is not None:
            parts.append("≥ %s" % human_size(self.min_size))
        if self.max_size is not None:
            parts.append("≤ %s" % human_size(self.max_size))
        if self.name_contains:
            parts.append("名称含「%s」" % self.name_contains)
        return "，".join(parts)

    def to_dict(self) -> dict:
        out: dict = {}
        if self.exts:
            out["exts"] = list(self.exts)
        if self.min_size is not None:
            out["min_size"] = self.min_size
        if self.max_size is not None:
            out["max_size"] = self.max_size
        if self.name_contains:
            out["name_contains"] = self.name_contains
        return out

    @classmethod
    def from_dict(cls, raw) -> "Filter":
        if raw in (None, ""):
            return cls()
        if not isinstance(raw, dict):
            raise ValueError("filter 必须是一个对象")
        return cls(
            exts=_exts(raw.get("exts")),
            min_size=_size(raw.get("min_size")),
            max_size=_size(raw.get("max_size")),
            name_contains=str(raw.get("name_contains") or "").strip()[:120],
        )


@dataclass(frozen=True)
class Step:
    """流水线里的一步。`id` 只给界面用来定位，规则文件里可以没有。"""

    type: str
    params: dict = field(default_factory=dict)
    filter: Filter = field(default_factory=Filter)
    id: str = ""

    def __post_init__(self) -> None:
        if self.type not in STEP_LABELS:
            raise ValueError("未知的步骤类型：%s" % self.type)
        if not isinstance(self.params, dict):
            raise ValueError("step.params 必须是对象")
        if not self.id:
            object.__setattr__(self, "id", uuid.uuid4().hex[:8])

    @property
    def label(self) -> str:
        return STEP_LABELS.get(self.type, self.type)

    def summary(self) -> str:
        """一句话说明这一步做什么，界面与确认框共用。"""
        p = self.params
        kind = self.type
        if kind == "rename":
            bits = []
            if p.get("prefix"):
                bits.append("前缀「%s」" % p["prefix"])
            if p.get("suffix"):
                bits.append("后缀「%s」" % p["suffix"])
            if p.get("regex"):
                bits.append("正则替换「%s」→「%s」"
                            % (p["regex"], p.get("regex_result", "")))
            if p.get("case") in ("lower", "upper", "title"):
                bits.append({"lower": "转小写", "upper": "转大写",
                             "title": "首字母大写"}[p["case"]])
            if p.get("use_seq"):
                bits.append("追加序号")
            return "，".join(bits) or "保持原名（仅去重）"
        if kind in ("move", "copy"):
            return {"ext": "按扩展名分目录", "date": "按年月分目录",
                    "size": "按大小分目录", "flat": "放到同一层"}.get(
                        str(p.get("strategy") or "ext"), "按扩展名分目录")
        if kind == "delete":
            return "移入备份后删除"
        if kind == "dedup":
            return "同大小同名的重复项保留第一份，其余移入备份"
        if kind in ("zip", "tar"):
            return "打包为「%s」" % (p.get("name") or "bundle")
        if kind == "extract":
            return "解压到输出目录"
        if kind == "image":
            bits = []
            if p.get("target_size"):
                bits.append("压到 %s 以内" % human_size(int(p["target_size"])))
            if p.get("resize_max"):
                bits.append("最长边 %d px" % int(p["resize_max"]))
            if p.get("resize_pct"):
                bits.append("缩放 %d%%" % int(p["resize_pct"]))
            if p.get("watermark"):
                bits.append("水印「%s」" % p["watermark"])
            if p.get("grayscale"):
                bits.append("灰度")
            if p.get("rotation"):
                bits.append("旋转 %d°" % int(p["rotation"]))
            if p.get("flip_h"):
                bits.append("水平翻转")
            if p.get("flip_v"):
                bits.append("垂直翻转")
            if p.get("blur"):
                bits.append("模糊")
            bits.append("转 %s" % str(p.get("target_format") or "jpg").upper())
            return "，".join(bits)
        if kind == "convert":
            return "转为 %s" % str(p.get("target") or "pdf").upper()
        if kind == "doc_to_text":
            return "提取纯文本到 .txt"
        if kind == "doc_to_md":
            return "转成 Markdown"
        if kind == "text_replace":
            flag = "（正则）" if p.get("use_regex") else ""
            return "「%s」→「%s」%s" % (p.get("find", ""), p.get("replace", ""), flag)
        if kind == "text_normalize":
            bits = []
            if p.get("strip_trailing"):
                bits.append("去行尾空白")
            if p.get("collapse_blank"):
                bits.append("折叠空行")
            bits.append({"lf": "LF", "crlf": "CRLF", "cr": "CR"}.get(
                str(p.get("line_ending") or "lf"), "LF"))
            return "，".join(bits)
        if kind == "text_encoding":
            name = str(p.get("encoding") or "utf-8").upper()
            return "转成 %s%s" % (name, "（带 BOM）" if p.get("bom") else "")
        if kind == "audio_convert":
            return "转为 %s" % str(p.get("target_format") or "wav").upper()
        if kind == "audio_normalize":
            return "%s归一到 %.1f dB" % (
                "峰值" if p.get("mode", "peak") == "peak" else "平均",
                float(p.get("target_dbfs", -1.0)))
        if kind == "tex":
            return "编译为 %s" % str(p.get("target") or "pdf").upper()
        return self.label

    def to_dict(self) -> dict:
        out: dict = {"id": self.id, "type": self.type, "params": dict(self.params)}
        payload = self.filter.to_dict()
        if payload:
            out["filter"] = payload
        return out

    @classmethod
    def from_dict(cls, raw) -> "Step":
        if not isinstance(raw, dict):
            raise ValueError("步骤必须是对象")
        return cls(
            type=str(raw.get("type") or "").strip(),
            params=raw.get("params") or {},
            filter=Filter.from_dict(raw.get("filter")),
            id=str(raw.get("id") or "")[:32],
        )


def human_size(count: int | float) -> str:
    value = float(max(0, int(count or 0)))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024
    return "%.1f GB" % value


# ---------------------------------------------------------------------------
# 内置模板：直接对应 FileProcessor 的九条预设，参数尽量保守
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Template:
    id: str
    name: str
    desc: str
    steps: tuple[Step, ...]


def _step(kind: str, params: dict | None = None, flt: dict | None = None) -> Step:
    return Step(type=kind, params=params or {}, filter=Filter.from_dict(flt))


TEMPLATES: tuple[Template, ...] = (
    Template(
        "image-1mb", "图片压缩到 1MB 以下",
        "照片转 JPEG，二分质量直到不超过 1MB；仍超标时逐步缩小尺寸。",
        (_step("image", {"target_format": "jpg", "target_size": 1048576,
                         "jpeg_quality": 88},
               {"exts": list(_IMAGE_EXTS)}),)),
    Template(
        "watermark", "批量加水印",
        "在右下角加半透明文字水印，同时转成 JPEG。",
        (_step("image", {"watermark": "晚星看板", "target_format": "jpg",
                         "jpeg_quality": 90},
               {"exts": ["jpg", "jpeg", "png", "webp"]}),)),
    Template(
        "archive-by-date", "照片归档（按日期）",
        "按修改时间移动到 年/月 子目录，原文件名不变。",
        (_step("move", {"strategy": "date"},
               {"exts": ["jpg", "jpeg", "png", "heic", "mp4", "mov"]}),)),
    Template(
        "sort-by-ext", "按类型整理",
        "每个扩展名一个子目录（JPG/、PDF/……）。",
        (_step("move", {"strategy": "ext"}),)),
    Template(
        "doc-text", "文档转文本",
        "把 docx / pptx / xlsx 的文字提取成同名 .txt。",
        (_step("doc_to_text", {}, {"exts": list(_DOC_EXTS)}),)),
    Template(
        "code-tidy", "代码整理",
        "去行尾空白、折叠连续空行、统一 LF，输出到结果目录。",
        (_step("text_normalize", {"strip_trailing": True, "collapse_blank": True,
                                  "line_ending": "lf"},
               {"exts": list(_TEXT_EXTS)}),)),
    Template(
        "audio", "音频标准化",
        "转 WAV 并把峰值拉到 -1 dB（需要系统里有 ffmpeg）。",
        (_step("audio_convert", {"target_format": "wav"},
               {"exts": ["wav", "flac", "mp3", "ogg", "m4a"]}),
         _step("audio_normalize", {"target_dbfs": -1.0, "mode": "peak"})),),
    Template(
        "bundle", "打包所有文件",
        "全部文件打成一个 zip，保留相对目录结构。",
        (_step("zip", {"name": "bundle"}),)),
    Template(
        "dedup", "重复文件清理",
        "按（大小，文件名）判定重复：保留第一份，其余先备份再删除，可撤销。",
        (_step("dedup"),)),
)


def template(template_id: str) -> Template | None:
    return next((item for item in TEMPLATES if item.id == template_id), None)


def default_pipeline() -> list[Step]:
    """新打开的页面默认是一条「转 PDF」，和旧版行为对齐。"""
    return [_step("convert", {"target": "pdf"})]


# ---------------------------------------------------------------------------
# 规则文件（JSON）
# ---------------------------------------------------------------------------
def pipeline_to_dict(steps: list[Step], name: str = "") -> dict:
    return {"format": "vesper-fileproc", "version": 1, "name": name,
            "steps": [step.to_dict() for step in steps]}


def pipeline_from_dict(raw) -> tuple[str, list[Step]]:
    if isinstance(raw, list):              # 兼容「只给步骤数组」的旧写法
        return "", [Step.from_dict(item) for item in raw]
    if not isinstance(raw, dict):
        raise ValueError("规则文件必须是一个对象")
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("规则里没有任何步骤")
    steps = [Step.from_dict(item) for item in steps_raw]
    if len({step.id for step in steps}) != len(steps):
        raise ValueError("规则里有重复的步骤 id")
    return str(raw.get("name") or ""), steps


def dumps(steps: list[Step], name: str = "") -> str:
    return json.dumps(pipeline_to_dict(steps, name), ensure_ascii=False, indent=2)


def loads(text: str) -> tuple[str, list[Step]]:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError("不是合法的 JSON：%s" % exc) from exc
    return pipeline_from_dict(raw)


def load(path: Path) -> tuple[str, list[Step]]:
    return loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 多模式规则：三个模式各有一串步骤，存在同一个 JSON 里
# ---------------------------------------------------------------------------
def dumps_modes(pipelines: dict[str, list[Step]]) -> str:
    """把「模式 → 步骤」写成一份 JSON。空步骤也照样写：清空是有意义的状态。"""
    payload = {"format": "vesper-fileproc-rules", "version": 1,
               "modes": {str(key): {"steps": [step.to_dict() for step in steps]}
                         for key, steps in pipelines.items()}}
    return json.dumps(payload, ensure_ascii=False, indent=1)


def loads_modes(text: str) -> dict[str, list[Step]]:
    """读回来；不认识的结构一律抛 `ValueError`，由调用方决定退回默认。"""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError("不是合法的 JSON：%s" % exc) from exc
    if not isinstance(raw, dict):
        raise ValueError("规则文件必须是一个对象")
    modes = raw.get("modes")
    if not isinstance(modes, dict) or not modes:
        raise ValueError("规则里没有任何模式")
    out: dict[str, list[Step]] = {}
    for key, payload in modes.items():
        steps_raw = payload.get("steps") if isinstance(payload, dict) else None
        if not isinstance(steps_raw, list):
            raise ValueError("模式 %s 的步骤不是数组" % key)
        out[str(key)] = [Step.from_dict(item) for item in steps_raw]
    return out


def save(path: Path, steps: list[Step], name: str = "") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".part")
    temp.write_text(dumps(steps, name), encoding="utf-8")
    temp.replace(target)
    return target


def suggest_example(steps: list[Step]) -> str:
    """给确认框用：三步以内直接说，多了就说个数。"""
    names = [step.label for step in steps]
    if len(names) <= 3:
        return " → ".join(names)
    return "%s 等 %d 步" % (" → ".join(names[:3]), len(names))
