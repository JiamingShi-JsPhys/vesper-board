"""文件处理页的英文层。

`localize.py` 是「中文界面 + 控件树翻译」那套，全局表里放的是所有页面共用的词。
文件处理页在 1.2.0 里整页重写了一遍，文案量大、专有名词多（步骤名、参数名、
变更说明、确认框），全塞进 `localize.py` 会把那张表淹掉，所以单独放这里。

三层，按顺序查：

* `TABLE` —— 静态整句、短词、字段名。
* `PATTERNS` —— 带参数的句子；参数是路径、文件名、步骤数这类自由文本。
* `PLACEHOLDERS` —— 变更说明里的占位符（`<年>`、`<扩展名>`）。

规矩：**这一页的源码只写中文**，英文由 `localize.translate()` 在控件树上换出来。
不要在界面代码里按 `i18n.LANG` 分支——页面不会因为切语言而重建，`localize`
只能还原它第一次看到的那份原文；源码一旦写成英文，切回中文就还原不回来了。
"""

from __future__ import annotations

import re

# --------------------------------------------------------------------- 静态表
TABLE: dict[str, str] = {
    # -- 页面骨架
    "文件处理": "File tools",
    "文件": "Files", "步骤": "Steps", "输出到": "Output",
    "＋ 添加…": "+ Add…", "＋ 添加步骤": "+ Add step",
    "添加文件，或者整个文件夹": "Add files, or a whole folder",
    "清空": "Clear",
    "把文件移出列表（不删磁盘文件）": "Remove from the list (the files stay)",
    "更改…": "Change…", "换个输出文件夹": "Pick another output folder",
    "执行": "Run", "按上面的步骤处理这些文件": "Process these files with the steps above",
    "停止": "Stop",
    "停下当前这一轮（已处理的文件不回退）":
        "Stop this run (files already done stay done)",
    "▸ 最近执行": "▸ Recent runs", "▾ 最近执行": "▾ Recent runs",
    "全选": "Select all",
    "撤销选中": "Undo selected",
    "把这几次执行全部还原": "Undo every change from these runs",
    "删除选中": "Delete selected",
    "只删记录与备份，已经处理好的文件不动":
        "Deletes records and backups; processed files stay",
    "找不到": "missing",
    # -- 相对时间（精确时刻在 tooltip 里，不走这张表）
    "刚刚": "Just now", "昨天": "Yesterday",
    # -- 文件种类 / 分组 / 动作名
    "图片": "Images", "文档": "Docs", "文本": "Text", "音频": "Audio",
    "压缩包": "Archives", "其他": "Other",
    "整理": "Organize", "预设": "Presets",
    "改名": "Rename", "移动": "Move", "复制": "Copy", "删除": "Delete",
    "写入": "Write", "改写": "Rewrite", "建目录": "New folder",
    "无": "none",
    # -- 步骤名
    "重命名": "Rename", "移动到": "Move to", "复制到": "Copy to",
    "清理重复": "Deduplicate", "打包 zip": "Zip", "打包 tar.gz": "Tar.gz",
    "解压": "Extract", "图片处理": "Images", "格式转换": "Convert",
    "文档转文本": "Doc to text", "文档转 Markdown": "Doc to Markdown",
    "查找替换": "Find & replace", "文本规范化": "Normalize text",
    "转换编码": "Change encoding", "音频转格式": "Convert audio",
    "音量归一": "Normalize volume", "TeX 编译": "Compile TeX",
    # -- 预设
    "图片压缩到 1MB 以下": "Shrink images under 1 MB",
    "照片转 JPEG，二分质量直到不超过 1MB；仍超标时逐步缩小尺寸。":
        "Photos to JPEG, halving the quality until they fit 1 MB; "
        "still too big and the size steps down.",
    "批量加水印": "Watermark in bulk",
    "在右下角加半透明文字水印，同时转成 JPEG。":
        "A translucent caption in the bottom-right corner, saved as JPEG.",
    "照片归档（按日期）": "Archive photos by date",
    "按修改时间移动到 年/月 子目录，原文件名不变。":
        "Moved into year/month folders by modified time; names unchanged.",
    "按类型整理": "Sort by type",
    "每个扩展名一个子目录（JPG/、PDF/……）。":
        "One folder per extension (JPG/, PDF/, …).",
    "把 docx / pptx / xlsx 的文字提取成同名 .txt。":
        "Text from docx / pptx / xlsx into a .txt of the same name.",
    "代码整理": "Tidy code",
    "去行尾空白、折叠连续空行、统一 LF，输出到结果目录。":
        "Trim trailing spaces, collapse blank lines, LF endings, into Output.",
    "音频标准化": "Normalize audio",
    "转 WAV 并把峰值拉到 -1 dB（需要系统里有 ffmpeg）。":
        "To WAV with the peak pulled to -1 dB (needs ffmpeg).",
    "打包所有文件": "Bundle everything",
    "全部文件打成一个 zip，保留相对目录结构。":
        "Everything into one zip, keeping the folder structure.",
    "重复文件清理": "Remove duplicates",
    "按（大小，文件名）判定重复：保留第一份，其余先备份再删除，可撤销。":
        "Duplicates by size and name: the first stays, the rest go to the "
        "backup folder first, so the run can be undone.",
    # -- 步骤行 / 空白行 / 记录行
    "编辑": "Edit", "改": "Mod",
    "改这一步的参数": "Change this step's settings",
    "移除这一步（磁盘上的文件不动）": "Remove this step (files are untouched)",
    "按住拖动可以调整先后顺序；选中后 Ctrl+↑/↓ 也能移动":
        "Drag to reorder; with a row selected, Ctrl+↑/↓ also moves it",
    "这一步会改动或删除原文件。执行前会再确认一次，事后可以撤销。":
        "This step changes or deletes the originals. You will be asked once "
        "more before it runs, and it can be undone.",
    "会改动原文件": "Changes the originals",
    "选择操作…": "Choose an action…",
    "按当前文件的类型列出可用操作": "Lists what these file types can do",
    "先选一个操作；也可以按住拖到别的位置":
        "Pick an action; you can also drag this row elsewhere first",
    "不要这一步": "Drop this step",
    "勾选后可以在上方批量撤销或删除":
        "Tick to undo or delete several runs at once",
    "从列表移除（不会删除原文件）": "Remove from the list (the file stays)",
    "不限": "No limit",
    # -- 原生文件对话框入口
    "＋ 文件": "+ Files", "＋ 文件夹": "+ Folder",
    "添加文件（可多选）": "Add files (multi-select)",
    "把整个文件夹加进来": "Add a whole folder",
    "选择文件": "Choose files", "选择文件夹": "Choose a folder",
    "先设置，再入队": "Set it up first", "通用": "General",
    "选择文件": "Choose files", "选择文件夹": "Choose a folder",
    # -- 首次进入的讲解
    "再看一遍用法": "How this page works",
    "不再显示": "Don't show again",
    "下一步": "Next", "知道了": "Got it",
    "上一步": "Back", "回到上一条": "Go back one step", "操作": "Actions",
    "用法": "How to use", "影响范围": "Covers",
    "这一步的说明": "About this step",
    "以后不再自动出现": "Won't show up again on its own",
    "第 %d / %d 步": "Step %d of %d",
    "先把文件加进来": "Bring the files in",
    "拖进来，或点「＋ 文件」「＋ 文件夹」。也能按 Ctrl+O 选文件、Ctrl+V 粘文件或截图。":
        "Drag them here, or use “+ Files” / “+ Folder”. Ctrl+O picks files, "
        "Ctrl+V pastes files or a screenshot.",
    "能用什么，这里都列着": "Everything that works is listed here",
    "只列这批文件真跑得动的操作。点一下就进队列，左边随即打开它的设置。":
        "Only actions these files can actually run. One click queues it and "
        "opens its settings on the left.",
    "这批文件跑得动的操作都列在这里。点一下就进队列，左边随即打开它的设置。":
        "Every action these files can run is listed here. One click queues it "
        "and opens its settings on the left.",
    "右边是执行顺序": "The right side is the running order",
    "点方块改设置，按住拖动调先后；选中后 Ctrl+↑/↓ 也能挪。":
        "Click a tile to edit it, drag to reorder, or Ctrl+↑/↓ once focused.",
    "最后按「执行」": "Then press Run",
    "按队列从上到下跑。会改动原文件的步骤，动手前还会再确认一次。":
        "It runs top to bottom. Steps that change the originals ask first.",
    # -- 打包（zip / tar.gz 合并为一条）
    "打包": "Bundle", "提取正文": "Extract text",
    "转成 .txt 或 .md": "To .txt or .md",
    "纯文本 .txt": "Plain text .txt", "Markdown .md": "Markdown .md",
    "取 Word / PPT / Excel 里的文字。.md 会保留标题层级、列表与表格。":
        "Pull the text out of Word / PPT / Excel. .md keeps headings, lists and tables.",
    "压缩格式": "Archive format", "zip 或 tar.gz": "zip or tar.gz",
    "把这一步命中的文件打成一个压缩包，保留相对目录结构。":
        "Bundle the matched files into one archive, keeping folders",
    # -- 图标队列与设置页
    "点操作加入队列；点图标改设置": "Click an action to queue it; click its icon to edit",
    "队列是空的": "The queue is empty",
    "先加文件，能用的操作会排在这里":
        "Add files first — the actions they can run line up here",
    "点一下改设置；按住拖动调整顺序":
        "Click to edit; drag to reorder",
    "点方块改设置，按住拖动调先后。":
        "Click a tile to edit it; drag to reorder.",
    "左边点一个操作，它就排到这里。点方块改设置，按住拖动调先后。":
        "Click an action on the left and it lands here. Click a tile to edit it; "
        "drag to reorder.",
    "左边点一个操作，它就排到这里。点方块改设置，按住拖动调先后。哪一类文件撤掉了，只对它生效的步骤会自动移出队列。":
        "Click an action on the left and it lands here. Click a tile to edit "
        "it; drag to reorder. Pull out a kind of file and the steps that only "
        "fit it leave the queue on their own.",
    "队列可以存成预设": "The queue can be saved as a preset",
    "点「存为预设」记下这条队列。存过之后，这栏顶上会出现 ‹ 1/2 ›，一翻就换一条；和这批文件对不上的会先提醒，不会硬装进来。":
        "Save this queue as a preset. Afterwards a ‹ 1/2 › switcher appears at "
        "the top of this column — flip it to swap queues. A preset that does "
        "not fit these files warns you instead of loading anyway.",
    "上一条预设": "Previous preset", "下一条预设": "Next preset",
    "左右翻页换一条预设": "Use the arrows to switch presets",
    "回到自定义队列。": "Back to your own queue.",
    "点击加入队列，右侧出现图标后即可设置":
        "Click to queue it, then set it up from the icon on the right",
    "收工，回到操作列表（已按默认值入队）":
        "Done — back to the list (already queued with defaults)",
    "保存这一步的设置，回到操作列表":
        "Save this step and go back to the list",
    "▸ 更多选项": "▸ More options", "▾ 更多选项": "▾ More options",
    "这一步不需要设置——按默认值直接执行。":
        "Nothing to set here — it runs with the defaults.",
    "这一步用不上这批文件。":
        "This step has nothing to do with these files.",
    "移除这一步": "Remove this step",
    "删除": "Delete", "删除步骤": "Delete step", "移除全部": "Remove all",
    "删除这一步（磁盘上的文件不动）":
        "Delete this step (files on disk stay)",
    "从队列里拿掉这一步（磁盘上的文件不动）":
        "Drop this step from the queue (files on disk stay)",
    "从队列里拿掉（磁盘上的文件不动）":
        "Drop it from the queue (files on disk stay)",
    "正文存成 .txt": "Text into a .txt",
    "标题表格转 .md": "Headings and tables to .md",
    "新步骤": "New step", "队列": "Queue", "队列 ▾": "Queue ▾",
    # -- 就地配置页
    "不添加了，回到操作列表": "Close without adding",
    "加入队列": "Add to queue", "保存": "Save",
    "▸ 高级选项": "▸ Advanced", "▾ 高级选项": "▾ Advanced",
    "这一步不需要设置，点「加入队列」就行。":
        "No settings needed — just add it to the queue.",
    "点击配置；不需要参数的直接进队列":
        "Click to set it up; steps without settings go straight in",
    "队列还是空的：点左边的操作加进来":
        "The queue is empty — pick an action on the left",
    "点一下改参数；按住拖动调整顺序，或选中后 Ctrl+↑/↓":
        "Click to edit; drag to reorder, or Ctrl+↑/↓ on a focused row",
    # -- 两栏目录与行内参数
    "高级…": "Advanced…",
    "改这一步的全部参数（含筛选范围）":
        "Change every setting for this step, including its file filter",
    "双击左边的操作，步骤会加到这里":
        "Double-click an action on the left to add it here",
    "先加几个文件，这里会列出能用的操作":
        "Add some files first — the actions that work on them show up here",
    "点击左侧操作加入；队列可按顺序拖动":
        "Click an action to add it; drag the queue to reorder",
    "双击加入右侧（或用键盘 Enter）":
        "Double-click to add it on the right (or press Enter)",
    "从左边挑一个操作，双击加到右边。":
        "Pick an action on the left and double-click it",
    # -- 运行状态与粘贴
    "处理进度": "Progress", "重试失败项": "Retry failed",
    "等待": "Waiting", "完成": "Done", "未处理": "Not run",
    "处理中": "Working", "最近处理": "Recent",
    "剪贴板里这张图读不出来。": "Can't read that image from the clipboard.",
    "剪贴板里没有文件或图片。": "No files or images on the clipboard.",
    "写不进这个目录": "Can't write to that folder",
    "也可以点右上角「＋ 文件」「＋ 文件夹」，或按 Ctrl+O / Ctrl+V":
        "Or use “+ Files” / “+ Folder” at the top right, or press Ctrl+O / Ctrl+V",
    # -- 空状态与一键起步
    "把文件或文件夹拖到这里": "Drop files or folders here",
    "也可以点右上角「＋ 添加…」，或按 Ctrl+O":
        "Or use “+ Add…” at the top right, or press Ctrl+O",
    "图片 · 文档 · 文本 · 音频 · 压缩包 · 其他":
        "Images · Docs · Text · Audio · Archives · Other",
    "还没有步骤，从这里开始": "No steps yet — start here",
    "压缩图片": "Shrink images", "提取文字": "Extract text",
    "整理文本": "Tidy text", "转成 WAV": "To WAV",
    "编译成 PDF": "Build PDF", "按类型整理副本": "Sorted copies",
    "打包成一个 zip": "Bundle into a zip",
    # -- 完成态与信任
    "打开文件": "Open file", "打开文件夹": "Open folder",
    "复制路径": "Copy path", "已复制路径": "Path copied",
    "这个文件已经不在了。": "That file is gone.",
    "用系统默认程序打开这次产出的那个文件":
        "Open the file this run produced",
    "在文件管理器里打开输出目录": "Show the output folder",
    "把输出目录复制到剪贴板": "Copy the output folder path",
    "在本机完成：不上传、不联网；改动原文件前会自动备份":
        "Runs on this machine: no upload, no network; originals are backed up",
    "添加步骤…": "Add step…",
    "按当前文件的类型列出可用步骤":
        "List the steps available for these files",
    # -- 操作面板（卡片）
    "收起": "Collapse", "快速方案": "Quick presets",
    "混合类型：每步会自动只作用于它能处理的文件":
        "Mixed types: each step only touches the files it can handle",
    # -- 操作卡上的一行说明
    "压缩、缩放、水印": "Resize, watermark",
    "转成 PDF 或图片": "To PDF or an image",
    "存成同名 .txt": "Save as a .txt",
    "保留标题与表格": "Keep headings, tables",
    "按原文或正则替换": "Replace text or regex",
    "换行、空白、空行": "Line endings, spacing",
    "UTF-8 / GB18030": "UTF-8 and GB18030",
    "换容器与编码": "Another container and codec",
    "归一峰值或响度": "Normalize peak or loudness",
    "本机 xelatex 编译": "Build with local xelatex",
    "解压到输出目录": "Unpack into Output",
    "改成想要的名字": "Give it a name",
    "按类型或年月分目录": "Group by type or date",
    "副本放进输出到": "Copies go to Output",
    "同内容只留一份": "Keep one copy",
    "打成一个 zip": "Bundle into a zip",
    "打成一个 tar.gz": "Bundle into a tar.gz",
    "先备份，可撤销": "Back up first, undo later",
    # -- 步骤对话框
    "编辑步骤": "Edit step", "添加步骤": "Add step",
    "编辑步骤 · %s": "Edit step · %s",
    "添加步骤 · %s": "Add step · %s",
    "只处理满足这些条件的文件（留空 = 全部）":
        "Only files matching these (empty = all)",
    "扩展名": "Extensions", "文件名包含": "Name contains",
    "不小于": "At least", "不大于": "At most",
    "这一步没有额外参数。": "No settings for this step.",
    "取消": "Cancel", "确定": "OK",
    "开始": "Start", "撤销": "Undo", "替换": "Replace",
    # -- 预设（把当前队列存下来）
    "预设": "Presets",
    "把整条队列存下来，下次一点就回来。":
        "Save a whole queue and bring it back in one click.",
    "存下当前队列": "Save this queue", "把这条队列存成预设":
        "Save this queue as a preset",
    "还没有存过预设。排好一条队列，点右上角「存下当前队列」。":
        "No presets yet. Build a queue, then hit Save this queue.",
    "回到操作": "Back to actions", "返回操作目录": "Back to the action list",
    "套用": "Apply", "用这条队列替换现在的队列":
        "Replace the current queue with this one",
    "只删这条预设，队列和文件都不动":
        "Only removes the preset; the queue and files stay",
    "预设：存下这条队列，或套用已存的":
        "Presets: save this queue, or apply one you saved",
    "把当前队列存为预设…": "Save this queue as a preset…",
    "队列还是空的": "The queue is empty",
    "删除预设": "Delete preset", "存为预设": "Save as preset",
    "删除当前预设": "Delete this preset",
    "给这条队列起个名字": "Name this queue",
    "替换": "Replace", "保存": "Save", "什么都不做": "Nothing",
    "未命名": "Untitled",
    "只删这一条预设，队列里的步骤和文件都不动。":
        "This only removes the preset; the queue and files stay.",
    # -- 参数名
    "新文件名": "New name",
    "留空就保持原名": "Empty keeps the name",
    "可写 {name}（原文件名）、{seq}（序号）、{date}（日期）":
        "{name} (original), {seq} (number), {date} (today) all work",
    "前缀": "Prefix", "后缀": "Suffix", "追加序号": "Add a number",
    "序号位数": "Digits", "大小写": "Case", "正则替换": "Regex replace",
    "替换为": "Replace with", "分组方式": "Group by",
    "或指定目录": "Or a folder", "压缩包名": "Archive name",
    "输出格式": "Format", "压到不超过": "Max size",
    "最长边": "Longest edge", "水印文字": "Watermark text",
    "旋转": "Rotate", "转灰度": "Grayscale", "亮度": "Brightness",
    "对比度": "Contrast", "转为": "Convert to", "查找": "Find",
    "按正则匹配": "Regex", "忽略大小写": "Ignore case",
    "直接改原文件": "Edit in place", "去行尾空白": "Trim trailing spaces",
    "折叠连续空行": "Collapse blank lines", "换行符": "Line endings",
    "转为编码": "Encoding", "带 BOM": "Add a BOM",
    "口径": "Mode", "目标峰值": "Target peak", "输出": "Output",
    # -- 参数占位与选项
    "可用 {date} {time} {seq}": "{date} {time} {seq} available",
    "可用 {seq} {name}": "{seq} {name} available",
    "只作用于文件名（不含扩展名）": "The name only (no extension)",
    "留空就放进上面的「输出到」": "Empty: use the Output folder above",
    "留空表示不限体积": "Empty: no size limit",
    "像素；0 表示不缩放": "Pixels; 0 keeps the size",
    "1.0 为原样": "1.0 leaves it as is",
    "默认另存到输出目录": "Saves a copy into Output by default",
    "dB，通常 -1": "dB, usually -1",
    "不改": "Keep", "小写": "lowercase", "大写": "UPPERCASE",
    "首字母大写": "Title Case",
    "按扩展名": "By extension", "按年月": "By month", "按大小": "By size",
    "同一层": "One folder",
    "不旋转": "No rotation", "峰值": "Peak", "整体响度": "Loudness",
    # -- 变更说明（change_note）
    "还没填新名字": "No new name yet",
    "带序号": "numbered",
    "全小写": "lowercase", "全大写": "UPPERCASE",
    "（空）": "(empty)",
    "查找内容": "the text",
    "删掉": "delete it",
    "删到备份区": "to the backup folder",
    "同内容留一份": "keep one per content",
    "→ 输出到": "→ Output",
    "LF 换行": "LF endings", "CRLF 换行": "CRLF endings",
    "CR 换行": "CR endings",
    # -- 状态行 / 提示
    "准备中…": "Preparing…", "正在停下…": "Stopping…",
    "先用「添加文件」挑几个要处理的文件。": "Start by adding a few files.",
    "点「添加步骤」，按当前文件的类型挑一个操作。":
        "Add a step — the choices follow the file types you picked.",
    "这个文件夹里没有可处理的文件。": "Nothing to process in this folder.",
    "这个目录还不存在：还没有产出文件，或者它被移走了。":
        "That folder does not exist yet: nothing has been produced, "
        "or it was moved.",
    "还没有可导出的结果。": "Nothing to export yet.",
    "处理报告.csv": "file-report.csv",
    "导出报告": "Export report",
    "导出失败": "Export failed",
    "处理失败": "Run failed",
    # -- 详情卡
    "日志已经清理，这一条看不到细节，也不能再撤销。":
        "This journal has been cleaned up: no details, and it can no longer "
        "be undone.",
    "打开目录": "Open folder", "撤销这次": "Undo this run",
    "删除记录": "Delete record",
    # -- 确认框
    "确认删除": "Confirm deletion",
    "这一步会删除文件。执行前会先备份，事后可以在结果区整批撤销。\n\n继续吗？":
        "This step deletes files. They are backed up first, and the whole run "
        "can be undone afterwards.\n\nContinue?",
    "确认改动原文件": "Confirm changes to the originals",
    "以下步骤会改动或删除原文件：": "These steps change or delete the originals:",
    "删除的文件会先备份；执行完可以在「最近执行」里整批撤销。":
        "Deleted files are backed up first, and the run can be undone from "
        "Recent runs.",
    "开始执行吗？": "Start?",
    "输出目录不可用": "Output folder is not usable",
    "替换现有步骤": "Replace current steps",
    "清空步骤": "Clear steps",
    "撤销选中的执行": "Undo selected runs",
    "撤销这次执行": "Undo this run",
    "没能全部还原": "Could not restore everything",
    "有一条日志已经清理，没法撤销": "One journal was already cleaned up",
    "删除执行记录": "Delete run records",
    "今日不再弹出": "Do not ask again today",
    "记录不见了": "That run is gone",
    "这个执行的日志已经清理，没法再撤销。":
        "This run's journal has been cleaned up and can no longer be undone.",
    "这次执行的日志已经清理，没法再撤销。":
        "This run's journal has been cleaned up and can no longer be undone.",
    "没能删除": "Could not delete",
    "选择输出目录": "Choose the output folder",
    "添加文件或文件夹": "Add files or a folder",
    "加入": "Add", "加入当前文件夹": "Add this folder",
    "把现在打开的文件夹整个加进来（自动跳过 .git 等噪声目录）":
        "Add the folder you are in (skipping .git and similar noise)",
    # -- 步骤摘要里的固定片段
    "（正则）": "(regex)",
    "保持原名（仅去重）": "Names unchanged (dedupe only)",
    "移入备份后删除": "To the backup folder, then removed",
    "同大小同名的重复项保留第一份，其余移入备份":
        "Duplicates by size and name: the first stays, the rest go to backup",
    "解压到输出目录": "Extracted into Output",
    "提取纯文本到 .txt": "Plain text into .txt",
    "转成 Markdown": "To Markdown",
    "灰度": "grayscale", "水平翻转": "flip horizontally",
    "垂直翻转": "flip vertically", "模糊": "blur",
    "全部文件": "All files",
    "还原这次执行的全部改动": "Restore every change from this run",
    # -- 导出报告：表头 / 状态 / 逐条说明（CSV 首行，跟着界面语言走）
    "序号": "Index", "来源": "Source", "动作": "Action", "结果": "Status",
    "说明": "Detail", "产出": "Output",
    "成功": "Done", "失败": "Failed", "跳过": "Skipped", "已取消": "cancelled",
    "97-2003 二进制格式，请先另存为新格式":
        "An Office 97-2003 file: save it in the new format first",
    "TeX 只能输出 PDF / PNG / JPG": "TeX can only produce PDF / PNG / JPG",
    "不是 Word / PowerPoint / Excel 文件":
        "Not a Word / PowerPoint / Excel file",
    "不是受支持的图片格式": "Not a supported image format",
    "不是文本格式": "Not a text format",
    "不是普通文件": "Not a regular file",
    "不是普通文件（目录不删）": "Not a regular file (folders are kept)",
    "不是音频格式": "Not an audio format",
    "不认识的步骤类型": "Unknown step type",
    "内容没有变化": "Nothing changed",
    "只支持 zip / tar.gz": "Only zip / tar.gz",
    "名称未变": "Name unchanged",
    "将删除并备份": "To be deleted after a backup",
    "已删除（可从备份恢复）": "Deleted (restorable from the backup)",
    "已经在目标目录里": "Already in the target folder",
    "本机没有 xelatex：装好 TeX Live 或 MacTeX 后再试":
        "No xelatex on this machine: install TeX Live or MacTeX and retry",
    "没找到 ffmpeg，跳过（装上 ffmpeg 后可用）":
        "ffmpeg not found, skipped (available once ffmpeg is installed)",
    "没提取到文字（可能是纯图片）":
        "No text found (probably an image-only file)",
    "没有产出文件": "Nothing produced",
    "没有发现重复文件": "No duplicates found",
    "没有填写要查找的内容": "Nothing to look for",
    "没有文件满足这一步的条件": "No file matched this step",
    "编译成功但没能渲染成图片": "Compiled, but rendering to an image failed",
    "内置引擎": "Built-in engine",
    "本机没有 xelatex": "No xelatex on this machine",
    "没有可执行的步骤": "No steps to run",
    "没有选中任何文件": "No files selected",
    "看起来是二进制文件，不当文本处理":
        "Looks like a binary file; left alone as text",
    "解压后体积超过 4 GB，已中止": "Extraction would pass 4 GB; stopped",
    "这个 .docx 里没有正文": "This .docx has no body text",
    "这个 .pptx 里没有幻灯片": "This .pptx has no slides",
    "这个 .xlsx 里没有工作表": "This .xlsx has no sheets",
    "这个 PDF 里没有可提取的文字（可能是扫描件）":
        "No text in this PDF (probably a scan)",
    "全部": "All", "其他": "Other",
    "（带 BOM）": "(with BOM)",
    "（放输出到）": "(into Output)",
    "按扩展名分目录": "One folder per extension",
    "按年月分目录": "Year/month folders",
    "按大小分目录": "Folders by size",
    "放到同一层": "One flat folder",
    "转小写": "lowercase", "转大写": "UPPERCASE",
    "折叠空行": "collapse blank lines",
    # -- 步骤说明（_HINTS，显示在编辑对话框顶部）
    "新名字 = 前缀 + 原名 + 后缀（+ 序号）。正则只改名字部分，扩展名保留。":
        "New name = prefix + old name + suffix (+ number). A regex only "
        "touches the name; the extension stays.",
    "按扩展名/年月/大小分到「输出到」里的子目录；也可以另指定一个绝对目录。":
        "Grouped by extension, month or size inside Output; or name an "
        "absolute folder of your own.",
    "原文件不动，副本按上面的方式放进「输出到」。":
        "The originals stay; copies land in Output as described above.",
    "删除前会把文件复制到备份区，撤销时从备份还原。":
        "Files are copied to the backup folder first, and undo restores "
        "them from there.",
    "按内容判重（超过 256 MB 的文件按大小+文件名）：留路径最短的一份。":
        "Duplicates by content (over 256 MB: by size and name); the "
        "shortest path stays.",
    "把这一步命中的文件打成一个 zip，保留相对目录结构。":
        "Zips the files this step matches, keeping the folder structure.",
    "同上，格式是 tar.gz。": "Same, as tar.gz.",
    "只解压 zip / tar.gz；成员路径会校验，解不到目标目录以外。":
        "Only zip / tar.gz; entry paths are checked so nothing lands "
        "outside the target folder.",
    "先缩放，再加滤镜与水印，最后按目标体积二分质量。":
        "Resize, then filters and watermark; quality is binary-searched "
        "until the file fits.",
    "在本机完成，不需要装别的程序；转不了的格式会跳过并说明。":
        "Runs on this machine with nothing else installed; formats that "
        "cannot be converted are skipped with a reason.",
    "取 Word / PPT / Excel 里的文字，存成同名 .txt。":
        "Text out of Word / PPT / Excel into a .txt of the same name.",
    "取文字并保留标题层级、列表和表格，存成同名 .md。":
        "Text with headings, lists and tables kept, into a .md of the "
        "same name.",
    "不改编码：用什么编码读进来，就用什么编码写回去。":
        "Encoding untouched: read with it, write with it.",
    "统一换行符、去行尾空白、折叠空行。":
        "One line ending, no trailing spaces, no runs of blank lines.",
    "整篇按目标编码重写；有字符表示不了时这一步失败，不写乱码。":
        "Rewritten in the target encoding; if a character cannot be "
        "represented the step fails instead of writing mojibake.",
    "需要系统里有 ffmpeg；没有就跳过并说明。":
        "Needs ffmpeg on the system; without it the step is skipped with a "
        "reason.",
    "峰值口径跑两遍（先量再提），整体响度一遍完成。":
        "Peak mode runs twice (measure, then lift); loudness mode in one pass.",
    "用 xelatex 编译成 PDF；本机没装 TeX 时这一步会跳过并说明。":
        "Compiled to PDF with xelatex; without TeX installed the step is "
        "skipped with a reason.",
}

# 参数是自由文本（路径、文件名、步骤数）的句子；%s 按 group 顺序填
PATTERNS: tuple[tuple[str, str], ...] = (
    # -- 计数
    (r"^· 1 步会改动原文件$", "· 1 step changes the originals"),
    (r"^· (\d+) 步会改动原文件$", "· %s steps change the originals"),
    (r"^这一步会作用到 (\d+) 个文件（共 (\d+) 个）$", "Applies to %s of %s files"),
    (r"^只作用于能处理的 (\d+) 个文件，其余 (\d+) 个会被跳过。$",
     "Only the %s files it can handle; the other %s are skipped."),
    (r"^还有 (\d+) 条快速方案$", "%s more presets"),
    (r"^第 (\d+) 步$", "Step %s"),
    (r"^第 (\d+) / (\d+) 步$", "Step %s of %s"),
    (r"^作用于 (\d+)/(\d+) 个文件$", "%s of %s files"),
    (r"^(\d+)/(\d+) 个文件$", "%s of %s files"),
    (r"^(\d+) 个文件$", "%s files"),
    (r"^添加「(.+)」这一步，参数用默认值$", "Add “%s” with its default settings"),
    (r"^处理进度 · 共 (\d+) 个文件$", "Progress · %s files"),
    (r"^另有 (\d+) 个文件未展开$", "%s more files (collapsed)"),
    (r"^另有 (\d+) 个$", "%s more"),
    (r"^重试失败项 \((\d+)\)$", "Retry failed (%s)"),
    (r"^已粘贴 (\d+) 项$", "Pasted %s items"),
    (r"^已把截图存成 (.+)$", "Saved the screenshot as %s"),
    (r"^截图存不下来：(.+)$", "Can't save the screenshot: %s"),
    (r"^(.+)；其余参数在「高级」里$", "%s — the rest is under Advanced"),
    (r"^只作用于 (.+) —— 共 (\d+) 个文件里的 (\d+) 个$",
     "Only %s — %s of %s files"),
    (r"^另有 (\d+) 个文件未列出$", "%s more files not listed"),
    (r"^(\d+) 项改动$", "%s changes"),
    (r"^(\d+) 分钟前$", "%s min ago"),
    (r"^(\d+) 小时前$", "%s h ago"),
    (r"^(\d+) 天前$", "%s days ago"),
    (r"^撤销选中 \((\d+)\)$", "Undo selected (%s)"),
    (r"^删除选中 \((\d+)\)$", "Delete selected (%s)"),
    (r"^套用「(.+)」$", 'Apply "%s"'),
    (r"^换成预设「(.+)」$", 'Switch to preset "%s"'),
    (r"^已存为预设「(.+)」。$", 'Saved as preset "%s"'),
    (r"^已删除预设「(.+)」。$", 'Deleted preset "%s"'),
    (r"^删除预设「(.+)」$", 'Delete preset "%s"'),
    (r"^存不下来：(.+)$", "Can't save: %s"),
    (r"^已套用预设「(.+)」（(\d+) 步）。$", 'Applied preset "%s" (%s steps)'),
    (r"^当前的 (\d+) 个步骤会被替换。$",
     "The current %s steps will be replaced."),
    (r"^这个预设读不出来：(.+)$", "Can't read this preset: %s"),
    (r"^预设 (\d+)$", "Preset %s"),
    (r"^(\d+) 步$", "%s steps"),
    (r"^已装载预设「(.+)」（(\d+) 步）。$", 'Loaded preset "%s" (%s steps)'),
    (r"^当前预设：(.+)$", "Preset: %s"),
    (r"^预设 · (.+)$", "Preset · %s"),
    (r"^第 (\d+)/(\d+) 页：(.+)，左右翻页换一页$",
     "Page %s/%s: %s — flip to switch"),
    (r"^第 (\d+)/(\d+) 页：自定义队列$", "Page %s/%s: your own queue"),
    (r"^「(.+)」不适用于这批文件。$", '"%s" does not fit these files'),
    (r"^已装载「(.+)」，其中 (\d+) 步对这批文件不起作用。$",
     'Loaded "%s"; %s of its steps do not apply to these files'),
    # -- 进度与结果
    (r"^第 (\d+)/(\d+) 步 · (\d+)/(\d+) · (.+)$", "Step %s/%s · %s/%s · %s"),
    (r"^已撤销 (\d+) 次执行（(\d+) 项改动）$", "Undid %s runs (%s changes)"),
    (r"^已撤销这次执行（(\d+) 项）$", "Undid this run (%s changes)"),
    (r"^已删除 (\d+) 条记录$", "Deleted %s records"),
    (r"^文件已清空，同时清掉了 (\d+) 个步骤。$",
     "Files cleared — also dropped %s steps"),
    (r"^有 (\d+) 个步骤对剩下的文件不生效，已移出。$",
     "%s steps no longer matched any file and were removed"),
    (r"^报告已导出：(.+)$", "Report saved: %s"),
    (r"^这个文件夹读不了：(.+)$", "Cannot open this folder: %s"),
    # -- 变更说明（change_note）
    (r'^改成 "(.+)"$', 'Rename to "%s"'),
    (r'^前缀 "(.+)"$', 'Prefix "%s"'),
    (r'^后缀 "(.+)"$', 'Suffix "%s"'),
    (r'^水印 "(.+)"$', 'Watermark "%s"'),
    (r"^长边 ≤ (\d+)$", "long edge ≤ %s"),
    (r"^旋转 (\d+)°$", "rotate %s°"),
    (r"^亮度 ([+-]?\d+)$", "brightness %s"),
    (r"^对比度 ([+-]?[\d.]+)$", "contrast %s"),
    (r"^→ (.+)（放输出到）$", "→ %s (into Output)"),
    (r"^转成 (.+)（带 BOM）$", "to %s (with BOM)"),
    (r"^(.+)（带 BOM）$", "%s (with BOM)"),
    # -- 摘要（Step.summary）里的带参片段
    (r"^改成「(.+)」$", 'Rename to "%s"'),
    (r"^前缀「(.+)」$", 'Prefix "%s"'),
    (r"^后缀「(.+)」$", 'Suffix "%s"'),
    (r"^正则替换「(.+)」→「(.*)」$", 'Regex "%s" → "%s"'),
    (r"^水印「(.+)」$", 'Watermark "%s"'),
    (r"^打包为「(.+)」$", 'Zip as "%s"'),
    (r"^名称含「(.+)」$", 'name contains "%s"'),
    (r"^压到 (.+) 以内$", "under %s"),
    (r"^最长边 (\d+) px$", "longest edge %s px"),
    (r"^缩放 (\d+)%%$", "scale %s%%"),
    (r"^转成 (.+)$", "to %s"),
    (r"^转为 (.+)$", "to %s"),
    (r"^转 (.+)$", "to %s"),
    (r"^编译为 (.+)$", "compile to %s"),
    # -- 导出报告里逐条的说明
    (r"^第 (\d+) 页$", "Page %s"),
    (r"^(\d+) 个文件 → (.+)$", "%s files → %s"),
    (r"^→ (\d+) 个文件（(.+) …）$", "→ %s files (%s …)"),
    (r"^(\d+) 页 → (.+) 等$", "%s pages → %s and more"),
    (r"^(\d+) 页 → (.+)$", "%s pages → %s"),
    (r"^(\d+) 字 → (.+)$", "%s characters → %s"),
    (r"^(.+) 不是 TeX 文档$", "%s is not a TeX document"),
    (r"^(.+) 不能转成 (.+)$", "%s cannot be converted to %s"),
    (r"^(.+)（就地改写）$", "%s (edited in place)"),
    (r"^ffmpeg 失败：(.+)$", "ffmpeg failed: %s"),
    (r"^不支持的目标格式：(.+)$", "Unsupported target format: %s"),
    (r"^不支持的编码：(.+)$", "Unsupported encoding: %s"),
    (r"^备份失败，已放弃删除：(.+)$",
     "Backup failed, deletion abandoned: %s"),
    (r"^备份失败，已放弃改写：(.+)$", "Backup failed, edit abandoned: %s"),
    (r"^将打包 (\d+) 个文件 → (.+)$", "Will bundle %s files → %s"),
    (r"^文件太大（(.+)），不当文本处理$",
     "File too large (%s), left untouched as text"),
    (r"^目标目录不在允许范围内：(.+)$",
     "Target folder is outside the allowed area: %s"),
    (r"^读不了：(.+)$", "Could not read: %s"),
    (r"^(.+)（(.+)，目标 ≤ (.+)）$", "%s (%s, target ≤ %s)"),
    # -- 执行层抛出来的错误与跳过原因（会进报告，也会弹在「处理失败」里）
    (r"^(.+) 是 97-2003 二进制格式，请先另存为 \.(.+)x$",
     "%s is a 97-2003 binary file; save it as .%sx first"),
    (r"^PDF 页数太多（(\d+) 页），已中止$", "Too many PDF pages (%s), stopped"),
    (r"^PNG 压到 (.+) 以内仍失败$", "Could not get the PNG under %s"),
    (r"^压到 (.+) 以内仍失败（当前 (.+)）$", "Still over %s (currently %s)"),
    (r"^XML 解析失败：(.+)$", "XML parsing failed: %s"),
    (r"^ffmpeg 超过 (\d+) 秒没有结束，已终止$",
     "ffmpeg ran past %s s and was stopped"),
    (r"^不支持把 \.(.+) 转成 (.+)$", "Cannot convert .%s to %s"),
    (r"^不支持提取文字的格式：\.(.+)$", "Cannot extract text from .%s"),
    (r"^不支持转 Markdown 的格式：\.(.+)$",
     "Cannot turn .%s into Markdown"),
    (r"^不支持这个转换：(.+) → (.+)$", "Unsupported conversion: %s → %s"),
    (r"^不是文件夹：(.+)$", "Not a folder: %s"),
    (r"^不是有效的 Office 文件：(.+)$", "Not a valid Office file: %s"),
    (r"^内置引擎还不会读 \.(.+) 文件$",
     "The built-in engine cannot read .%s yet"),
    (r"^写不出图片：(.+)$", "Could not write the image: %s"),
    (r"^写文件失败：(.+)$", "Could not write the file: %s"),
    (r"^压缩包里有符号链接：(.+)$", "Symbolic link inside the archive: %s"),
    (r"^压缩包里有绝对路径：(.+)$", "Absolute path inside the archive: %s"),
    (r"^压缩包里有越界路径：(.+)$", "Path escapes the archive: %s"),
    (r"^压缩包里有链接/设备文件：(.+)$",
     "Link or device entry inside the archive: %s"),
    (r"^压缩包里的文件太多（(\d+) 个），已中止$",
     "Too many entries in the archive (%s), stopped"),
    (r"^同名文件太多：(.+)$", "Too many files with that name: %s"),
    (r"^启动 ffmpeg 失败：(.+)$", "Could not start ffmpeg: %s"),
    (r"^命名模板不合法：(.+)$", "Bad name template: %s"),
    (r"^图片内容为空：(.+)$", "Empty image: %s"),
    (r"^备份区里同名文件太多：(.+)$",
     "Too many files with that name in the backup: %s"),
    (r"^建不了输出目录：(.+)$", "Could not create the output folder: %s"),
    (r"^打不开这个 PDF：(.+)$", "Could not open this PDF: %s"),
    (r"^找不到这个文件：(.+)$", "File not found: %s"),
    (r"^文件里的 (.+) 过大，已拒绝解析$",
     "The %s inside is too large; parsing refused"),
    (r"^文件里的部件数量异常，已拒绝解析$",
     "Odd number of parts inside; parsing refused"),
    (r"^有字符无法用 (.+) 表示，已跳过$",
     "Some characters cannot be encoded as %s; skipped"),
    (r"^正则表达式非法：(.+)$", "Bad regular expression: %s"),
    (r"^用 (.+) 写不回去：(.+)$", "Cannot write back as %s: %s"),
    (r"^第 (\d+) 页渲染失败$", "Page %s failed to render"),
    (r"^读不了这个文件：(.+)$", "Could not read this file: %s"),
    (r"^读不出这张图片：(.+)$", "Could not read this image: %s"),
    (r"^读不出这段音频的音量：(.+)$", "Could not measure this audio: %s"),
    (r"^读取 (.+) 失败：(.+)$", "Failed reading %s: %s"),
    (r"^输出目录里同名文件太多：(.+)$",
     "Too many files with that name in Output: %s"),
    (r"^这个格式的编码器不可用：(.+)$", "No encoder for this format: %s"),
    (r"^这个目录打不开：(.+)$", "Could not open this folder: %s"),
    (r"^这个表格读不了：(.+)$", "Could not read this sheet: %s"),
    # -- 确认框
    (r"^移除全部 (\d+) 个步骤？\n\n磁盘上的文件不会被改动。$",
     "Remove all %s steps?\n\nNothing on disk is touched."),
    (r"^会按相反顺序还原这 (\d+) 次执行的改动。\n\n继续吗？$",
     "This undoes %s runs in reverse order.\n\nContinue?"),
    (r"^会按相反顺序还原 (\d+) 项改动：改名改回去、移动的移回去、"
     r"删除的从备份恢复。\n\n继续吗？$",
     "This undoes %s changes in reverse order: renames go back, moves return, "
     "deletes come out of the backup.\n\nContinue?"),
    (r"^删除 (\d+) 条记录（含备份）。\n\n只删记录与备份，"
     r"已经处理好的文件不会被改动；删掉之后就不能再撤销对应的执行了。$",
     "Delete %s records (backups included).\n\nOnly records and backups go; "
     "processed files stay. Once deleted, those runs can no longer be undone."),
    (r"^记录文件正被占用或没有权限：\n(.*)$",
     "The record file is in use, or not writable:\n%s"),
    # （全角括号的兜底挪去了 `localize._PATTERNS` 的最末尾：它在这里会抢在
    #  全局表前面，把「发布里没有校验值清单（SHA256SUMS.txt）」改成半角括号
    #  却没翻译——看着像「改了一半」，而且让精确词条永远命中不了。）
)

# 「共 5 项：改名 2 · 移动 3」——尾巴是一串「名字 + 数量」，逐段查表
_DETAIL = re.compile(r"^共 (\d+) 项：(.*)$")


def _detail_line(match: re.Match) -> str:
    tail = " · ".join(translate(piece) or piece
                      for piece in match.group(2).split(" · "))
    return "%s changes: %s" % (match.group(1), tail)


# 只有这两条要查表拼名字，按 PATTERNS 里的下标接上

_COMPILED = tuple((re.compile(pattern), template)
                  for pattern, template in PATTERNS)


# 变更说明里的占位符（分目录名要跑起来才知道，界面上先写尖括号）
PLACEHOLDERS = (
    ("<扩展名>", "<ext>"), ("<年>", "<year>"), ("<月>", "<month>"),
    ("<大小>", "<size>"), ("<文件名>", "<name>"),
)


def _kind_count(match: re.Match) -> str:
    return "%s %s" % (TABLE.get(match.group(1), match.group(1)),
                      match.group(2))


def _step_title(match: re.Match) -> str:
    head = TABLE.get(match.group(1), match.group(1))
    label = translate(match.group(2)) or match.group(2)
    return "%s · %s" % (head, label)


def _replaces_steps(match: re.Match) -> str:
    name = translate(match.group(1)) or match.group(1)
    return '"%s" replaces the %s steps you have.\n\nContinue?' % (
        name, match.group(2))


def _failed_rows(match: re.Match) -> str:
    tail = "\n".join(translate(line) or line
                     for line in match.group(3).splitlines())
    return "%s done, %s failed.\n\n%s" % (match.group(1), match.group(2), tail)


def _peak_note(match: re.Match) -> str:
    name = TABLE.get(match.group(1), match.group(1))
    return "%s normalized to %s dB" % (name, match.group(2))


def _action_count(match: re.Match) -> str:
    return "%s %s" % (TABLE.get(match.group(1), match.group(1)),
                      match.group(2))


# 「图片 2」「改名 3」这类：名字要查表，数字照抄
_BY_NAME = (
    (re.compile(r"^(图片|文档|文本|音频|压缩包|其他) (\d+)$"), _kind_count),
    (re.compile(r"^(编辑步骤|添加步骤) · (.+)$"), _step_title),
    (re.compile(r"^「(.+)」会替换当前的 (\d+) 个步骤。\n\n继续吗？$"),
     _replaces_steps),
    (re.compile(r"^成功 (\d+) 项，失败 (\d+) 项。\n\n(.*)$"), _failed_rows),
    (re.compile(r"^(.+)归一到 ([\d.-]+) dB$"), _peak_note),
    (re.compile(r"^(改名|移动|复制|删除|写入|改写|建目录) (\d+)$"),
     _action_count),
)


def translate(text: str) -> str | None:
    """没命中返回 None，交给调用方继续查全局表。"""
    hit = TABLE.get(text)
    if hit is not None:
        return hit
    detail = _DETAIL.match(text)
    if detail is not None:
        return _detail_line(detail)
    for pattern, template in _COMPILED:
        match = pattern.match(text)
        if match is not None:
            return template % match.groups()
    for pattern, maker in _BY_NAME:
        match = pattern.match(text)
        if match is not None:
            return maker(match)
    # 「→ C:\…\out\<年>\<月>」：路径本身不动，只把占位符换成英文
    if "<" in text:
        out = text
        for zh, en in PLACEHOLDERS:
            out = out.replace(zh, en)
        if out != text:
            return out
    return None
