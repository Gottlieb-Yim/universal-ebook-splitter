# Universal Ebook Splitter

通用智能电子书合集识别、自动拆分、元数据补全、格式转换、质量验证与批量管理工具。

- 版本：`0.2.0`（见 `config/default.json`）
- 核心实现：纯 Python 标准库（无需 `pip install`，离线可用）+ 可选本地 Calibre 命令行工具
- 跨 AI 平台：核心逻辑不绑定任何模型厂商；AI 只是可选增强层，不可用时自动降级到本地规则引擎
- 运行平台：Windows 已验证（Windows 10/11 + Git Bash / PowerShell / cmd 均可）；Linux/macOS 未实测

> 本项目不会修改原始电子书、不会覆盖已有输出、不会绕过 DRM、不会把书上传到网络。
> 外部书目查询与 AI 审核默认关闭，必须显式启用。

---

## 1. 环境要求

| 项目 | 要求 | 本机检测结果（`python scripts/run.py env`） |
|---|---|---|
| Python | 3.9+，仅标准库 | 3.13.x（以 `python scripts/run.py env` 实测为准） |
| Calibre | 可选但强烈建议（非 EPUB 输入/输出转换） | 默认安装目录；`ebook-convert` / `ebook-meta` / `calibre-debug` / `calibredb` 需可用 |
| 第三方 Python 包 | **不需要**（lxml/bs4/pytest 等均未安装） | — |
| 网络 | 拆分本身完全离线 | — |

- 如果 `python` 不在 PATH，请使用 `py -3` 或完整路径，例如：
  `"<Python 解释器完整路径>" scripts/run.py env`
- Calibre 不在默认路径时，可设置环境变量 `CALIBRE_PATH` 指向 Calibre 安装目录（含 `ebook-convert.exe` 的目录）。

---

## 2. 快速开始（命令均可直接运行）

以下命令在工程根目录下执行（cmd / PowerShell / Git Bash 均可）：

```bash
python scripts/run.py env
python scripts/run.py analyze examples/demo_collection.epub
python scripts/run.py split examples/demo_collection.epub
python scripts/run.py split examples/demo_collection.epub --format azw3
python scripts/run.py analyze examples/demo_collection.html
python scripts/run.py batch examples/
python scripts/run.py validate output/
python scripts/run.py resume output/2026-12-30_任务001
```

- `split` 拆分后的电子书直接写入 `output/` 文件夹（重名时自动追加 `_2` 等后缀，绝不覆盖旧文件）；工作过程文件放在 `output/YYYY-MM-DD_任务NNN/`，结束后会询问是否删除这些工作文件。
- 退出码：`0` 完成/含警告完成；`2` 需要人工确认（未擅自拆分）；`1` 失败/部分失败/参数错误。
- `analyze` 只读：不创建任务目录、不修改输入。
- `split --json`、`resume --json`、`analyze --json` 的 stdout 为纯 JSON（`split/resume` 的进度日志走 stderr）。

示例合集的来源：`examples/` 下是用纯标准库合成的合法无版权电子书（`tests/helpers.py` 生成），仅用于演示与测试，不是真实出版物。

---

## 3. CLI 参考

```
python scripts/run.py <命令> [参数] [公共选项]
```

| 命令 | 作用 | 主要参数 |
|---|---|---|
| `env` | 检查 Python、Calibre、可选包、目录可写性 | `--json` |
| `analyze <文件>` | 只读分析结构、识别候选边界、置信度、内容单元 | `--json`、`--online`、`--ai` / `--no-ai` |
| `split <文件>` | 拆分单本合集/单本书，成品直接写入 `output/`，生成工作目录与报告，结束后询问是否清理工作文件 | `--format/--to <目标>`、`--review`、`--review-file <JSON>`、`--cleanup` / `--keep-work`、`--online`、`--ai` / `--no-ai`、`--json` |
| `batch <目录或文件>` | 批量拆分目录内受支持文件 | `--format`、`--recursive`、`--no-dedup`、`--review`、`--review-file`、`--cleanup` / `--keep-work`、公共选项 |
| `validate <文件或目录>` | 无源独立复检成品（结构/目录/封面/元数据/跨文件重复） | `--json` |
| `resume <任务目录>` | 恢复待确认/部分失败/被清理过成品的任务 | `--review`、`--review-file <JSON>`、`--cleanup` / `--keep-work`、`--json` |

公共选项：`--config <JSON>`（与默认配置深度合并）、`--online`、`--ai`、`--no-ai`、`--json`。

### 目标格式 `--format`

- 可选值：`epub`（默认推荐）、`azw3`、`mobi`、`docx`、`txt`、`pdf`
- `--format azw` 会被明确拒绝并提示改用 `azw3`（旧式 AZW 只作为输入容器识别，不作为输出）。
- 不指定 `--format` 时的默认输出：EPUB→EPUB、AZW3→AZW3、MOBI→MOBI、AZW→AZW3、PDF/DOCX/HTML/TXT→EPUB。
- 转换发生在**拆分完成之后**：每本书记录“拆分原始 EPUB → 目标格式 → 回读验证”。
- 输出格式可写进用户配置：`formats.default_output`、`formats.convertible_targets`。

### 人工确认（`--review` / `--review-file`）

当检测器无法确定边界时（`mode=uncertain`、候选不足、置信度低于阈值、AI 与本地不一致等），`split`：
不拆分任何书、`output/` 中不产生成品、不生成 ZIP 或打包文件、报告写明原因，退出码 `2`。

提供人工边界的方式：

```json
{
  "boundaries": [
    {"unit_index": 0, "title_hint": "书名一", "author_hint": "作者甲"},
    {"unit_index": 3, "title_hint": "书名二", "author_hint": "作者乙"}
  ]
}
```

- 也接受 `{"spans": [...]}`、`{"books": [...]}` 或直接数组；`unit_index` 可写作 `start_unit`。
- 第一个边界必须是 `0`（或显式把前置内容归入某本书），且边界必须严格递增，否则报错并保持失败状态。
- `--review` 为交互式（需要在真实终端中运行）；非交互环境（IDE、CI、Agent 工具）请使用 `--review-file`。
- 单元列表可通过 `python scripts/run.py analyze <文件> --json` 的 `units` 字段查看（`index` 从 0 开始）。

### 批量与恢复

- `batch` 跳过不支持的扩展名并打印清单；跳过内容 SHA-256 完全相同的重复源文件（`--no-dedup` 关闭）；单个文件失败不影响其他文件；退出码取最严重结果（1 > 2 > 0）。
- `resume` 读取任务目录的 `task.json`：源文件 SHA-256 变化时拒绝恢复；已保存且哈希一致的成品直接复用（不重复转换、不重写）；缺失或被改动的成品只重做对应书籍；未确认的任务仍保持待确认（退出码 2）直到提供 `--review-file`。
- `batch --json` 会先输出人类可读汇总，再在末尾附加 JSON 数组。

---

## 4. 工程目录

```
Universal Ebook Splitter/
├─ README.md                 # 本文件：总说明
├─ AGENTS.md                 # 通用 AI Agent 执行规范（任何平台适用）
├─ WORKBUDDY.md / DEEPSEEK.md / DOUBAO.md / CODEX.md / GEMINI.md / CLAUDE.md  # 平台兼容说明
├─ config/default.json       # 默认配置
├─ core/                     # 公共基础设施
│  ├─ config.py              # 配置加载、深度合并、环境变量覆盖
│  ├─ models.py              # 数据模型（Unit/BookMetadata/DetectionResult/ValidationReport/BookPlan…）
│  ├─ utils.py               # 哈希、文件名清理、文本归一化、锚定 shingle、覆盖率/Jaccard、原子写入
│  ├─ htmldom.py             # 纯标准库容错 HTML DOM：解析、序列化、按主标题切块
│  ├─ epub_package.py        # EPUB 读取/校验/构建（OPF、NAV、NCX、封面、DRM 检测）
│  ├─ calibre.py             # Calibre 命令行封装（转换、元数据、封面、环境检测）
│  ├─ tasks.py               # 任务目录 YYYY-MM-DD_任务NNN 与 task.json
│  ├─ converter.py           # 目标格式选择、转换与告警、转换失败清理
│  ├─ metadata.py            # 逐本元数据构建、来源溯源、封面选择
│  ├─ enrichment.py          # 可选外部书目补全（Open Library / Google Books，仅 ISBN）
│  ├─ validator.py           # 拆分后质量验证（结构/内容/顺序/图片/目录/封面/元数据/重复/串书）
│  ├─ report.py              # report.json / report.md 生成
│  ├─ pipeline.py            # 14 阶段处理流程、检查点恢复、异常兜底
│  └─ __init__.py
├─ engines/                  # 领域引擎
│  ├─ normalizer.py          # 输入格式检测与归一化为“工作用 EPUB”（TXT 原生转换、其余经 Calibre）
│  ├─ epub.py                # EPUB 载入、切块、目录过滤、按范围物化成品、回读内容
│  └─ detector.py            # 合集边界识别（五层机制、打分、保守决策、人工边界、AI 融合）
├─ ai/                       # 可选 AI 语义审核层
│  ├─ base.py                # AIProvider 抽象、NullProvider、响应解析
│  ├─ providers.py           # OpenAI 兼容（OpenAI/DeepSeek/自定义）、Anthropic、Gemini
│  ├─ service.py             # 构造请求、调用 Provider、融合检测结果、失败降级
│  └─ prompts/               # 系统/用户提示词模板
├─ scripts/run.py            # 统一 CLI 入口
├─ tests/                    # unittest 自动化测试（标准库）
├─ examples/                 # 合成的合法示例电子书（演示用）
├─ input/                    # 用户输入目录（默认）
├─ output/                   # 任务输出目录
├─ reports/                  # 全局报告副本
├─ logs/                     # 任务日志
├─ cache/                    # 临时工作目录（默认任务结束即清理）
└─ docs/                     # 架构说明、测试报告、最终开发报告
```

---

## 5. 处理流程（14 阶段）

| # | 阶段 | 实现位置 |
|---:|---|---|
| 1 | 输入校验（存在/非空/格式受支持/非 DRM） | `pipeline.process_source`、`normalizer`、`epub_package` |
| 2 | 归一化为工作用 EPUB（TXT 原生；AZW3/MOBI/AZW/PDF/DOCX/HTML 经 Calibre） | `engines/normalizer.py` |
| 3 | 结构解析：spine、目录（NAV/NCX）、标题、图片、链接、封面 | `engines/epub.py`、`core/epub_package.py` |
| 4 | 内容切块：按 h1/h2（及提升后的平铺标题行）切分内容单元，记录来源/限制 | `core/htmldom.py`、`epub.promote_flat_headings` |
| 5 | 合集边界识别（五层交叉验证） | `engines/detector.py` |
| 6 | 可选 AI 语义审核（仅确认/提议，不能强制不安全拆分） | `ai/service.py`、`detector.apply_ai_review` |
| 7 | 保守决策：自动拆分 / 暂停等待人工确认 | `detector.finalize`、`pipeline.process_source` |
| 8 | 任务目录与清单 `task.json` 创建/恢复 | `core/tasks.py` |
| 9 | 逐本元数据构建与来源记录（不编造） | `core/metadata.py`、`core/enrichment.py` |
| 10 | 逐本封面选择（本书内嵌封面优先，缺失保持缺失） | `core/metadata.py` |
| 11 | 逐本物化：保留原文、目录导航、图片资源、链接；生成原始 EPUB | `engines/epub.py`、`core/epub_package.py` |
| 12 | 输出格式转换（拆分之后进行；逐本失败不影响其他本） | `core/converter.py` |
| 13 | 逐本质量验证（结构与内容、转换后回读、重复与串书） | `core/validator.py` |
| 14 | 报告、状态判定、日志、缓存清理、询问删除工作文件、恢复支持 | `core/report.py`、`pipeline`、`scripts/run.py` |

---

## 6. 智能合集识别（五层机制）

1. **文件结构层**：spine 文档/单元数量与顺序、独立标题页、版权页簇（书名页+版权页合并）、封面吸收（Calibre 转换产生的零词纯图封面页并入紧邻的下一本书）。
2. **目录章节层**：解析 EPUB3 NAV 与 EPUB2 NCX；顶层分组对应 book/part 时的不同权重；顶层连续编号的卷册系列（如 `名侦探柯南 卷1`–`卷8`、`Series Vol. 1`–`Vol. 8`，同一前缀下至少 2 个不同序号）按 `toc-book-group` 强信号识别，适配目录标签带系列名前缀的漫画合集；`toc-generic-group` 仅作辅助。
3. **正文语义层**：`Book N` / `Volume N` / `第X卷(部/册/辑)` / `Part` / `Chapter` / `第X章(节/回)` 标题；章节编号重新从 1 开始（`chapter-reset`）；作者署名、版权/ISBN 标记；平铺无标题的 PDF 重排输出会按独立标题行提升为 h1/h2。
4. **AI 辅助层**（可选，默认关闭）：把单元摘要、标题、目录标签、启发式分数/信号与截断摘录发给 Provider，要求返回 JSON 边界建议；解析失败/网络失败/无 Key 均降级并记录警告。
5. **交叉验证层**：候选边界按信号加权打分（强信号：`book-marker`、`copyright-page`、`toc-book-group`、`toc-book-entry`；`part-marker`、`chapter-reset`、`ai-boundary` 等为弱信号）。

决策规则（`config/default.json → detection`）：

- 弱信号单独出现**绝不**触发拆分（例如只有 Part/篇/卷 标记或章节重新编号）。
- 自动拆分需要：至少 2 个达到 `min_boundary_score`（默认 3.0）的强候选；每本书正文词数 ≥ `min_words_per_book`（默认 200）**或**图片页数 ≥ `min_image_pages_per_book`（默认 5，纯图片漫画/绘本没有可提取文字时使用）；综合置信度 ≥ `auto_confirm_threshold`（默认 0.75）；AI 未提出异议。
- 不满足时：`requires_review=true`、不自动拆分，输出原因与置信度，等待人工确认。
- 只有一个前置书名页/版权页信号（单元 0–2）时按单本书处理；唯一强边界若出现在靠后位置则判为不确定。
- AI 与本地边界集合不一致、AI 新增多个本地不支持的边界 → 强制进入人工确认；AI 单独永远不能把弱边界变成自动拆分。
- 前缀内容处理：首个强边界之前的内容作为合集级前置内容（如合集总封面、总目录），不归属任何单书；单本合集/单本书保留全部内容。

---

## 7. 元数据与封面

- 字段：`Title / Authors / Author Sort / Contributors / Publisher / Published Date / ISBN / Language / Tags / Series / Series Index / Comments / Cover / Identifiers / Rights / Source`。
- 优先级：本书段内版权页/书名页 > 源包元数据（仅对单本书权威）> 源文件名（仅单本兜底）> 可选外部书目（按本地发现的 ISBN 查询）。
- **严禁编造**：查不到的字段留空并写入 `missing_fields`；无法确认的书名使用占位 `待确认书名 NN` 并写入 `pending_confirmation`；每个字段在 `field_sources` 记录来源；冲突时保留本地值并记录 `pending_confirmation`。
- 多本书合集不会把合集元数据（合集书名、合集作者、合集出版社、合集 ISBN、合集简介/主题/版权、合集封面）当作单本元数据；语言可标注为 `source_metadata_shared`。纯图片卷册的书名来自目录卷名，因没有文字层可提取作者/出版社等字段，这些字段按规则如实留空（不借用合集元数据），报告标记 WARNING 但仍交付。
- 合集封面页防护：位于正文前或首本内的合集封面页/图片会被识别并从拆分后的单本内容中移除（包括仅引用合集封面的图片页与内嵌 `<img>` 引用），漫画等以图片页为主的合集也不会把合集封面带入某一本。
- 封面：单本优先保留原始封面；合集优先取本书段前 3 个单元中低文字量（≤80 词）的内嵌图片，≥2000 字节，排除合集封面哈希与已被其他书使用的封面；其次（仅 `--online` 且启用时）用已校验 ISBN 查询外部封面；都没有则保持缺失（`cover_status=missing`），绝不拿合集总封面冒充。
- 外部补全（`core/enrichment.py`）：Open Library 优先，Google Books 兜底；仅发送 ISBN；校验返回记录的 ISBN 与查询一致，否则丢弃并警告；只填空字段，不覆盖本地字段；默认关闭。

---

## 8. 输出与验证

输出目录结构（不再生成 ZIP 压缩包）：

```
output/
├─ 01_书名_作者.epub / .azw3 / .mobi / .docx / .txt / .pdf   # 拆分后的电子书成品（直接位于 output/）
└─ YYYY-MM-DD_任务NNN/          # 工作过程文件（可选保留；结束时询问是否删除）
   ├─ covers/                   # 每本书的独立封面图片
   ├─ metadata/                 # 每本书的元数据 JSON（含 metadata_export 与 field_sources）
   ├─ reports/                  # report.json / report.md
   ├─ rejected/                 # 仅在验证 FAIL 时出现：被隔离的成品
   └─ task.json                 # 任务清单、方案、逐本检查点与输出哈希
```

- 拆分结束后 CLI 会列出工作过程产生的文件并询问“是否删除工作过程产生的其他文件？[y/N]”：回答 `y` 只删除工作目录、全局 `reports/` 副本与任务日志，`output/` 中的电子书成品保留；回答否或直接回车则保留（可按需 `resume`）。也可用 `--cleanup` 直接删除，或用 `--keep-work` 跳过询问直接保留；`--json` 模式不进行交互询问。

验证项（`core/validator.py`，逐本写入报告；结果 `PASS / WARNING / FAIL`）：

文件存在、可正常打开、格式正确、正文存在（纯图片书按图片页存在判定，期望 ≥3 张且实到 ≥80% 时 PASS）、章节完整、章节顺序、内容完整性（期望内容 shingle 覆盖率）、无明显截断（覆盖率与长度比）、图片资源、目录导航、封面、元数据-标题、元数据-作者、元数据-语言、元数据-完整性、元数据-写入回读、重复书籍（与其他成品 Jaccard ≥ 0.85 判 FAIL；无文字 shingle 的纯图片书改用正文图片字节集合签名判定）、章节串书（残差长 shingle 占比 > 20% 判 FAIL）。

- 非 EPUB 成品：先 `ebook-meta` 读取，再用 Calibre 回读为 EPUB 后检查同一套内容/结构项（验证在任务 `.work` 目录进行，结束后清理）。
- 验证 FAIL 的书：移入 `rejected/`，`output_filename` 记为 `rejected/...`，任务状态变为 `partial`（有其他成功本）或 `failed`（全部失败），退出码 1，不作为成品留在 `output/`。
- `validate` 命令可在没有源文件的情况下复检任意成品目录，并检测同一批次内的重复内容。
- 内容样本使用“内容定义锚点”shingle（按窗口自身哈希取样），即使正文前有不同长度的书名页也能稳定计算覆盖率与重复度。

状态：`completed` / `completed_with_warnings` / `partial` / `needs_review` / `failed`。

---

## 9. 支持格式与限制

| 格式 | 作为输入 | 作为输出 | 说明与限制 |
|---|---|---|---|
| EPUB | 原生解析与拆分 | 直接生成 EPUB3（兼容 NCX） | 保留原文、标题结构、图片、目录导航、内部链接（跨书链接可能失效并在独立复检中提示） |
| AZW3 | Calibre 归一化为 EPUB | 可转换 | 转换可能重排复杂样式；保留封面/元数据尽力而为 |
| MOBI | Calibre 归一化为 EPUB | 可转换 | 同上；旧式 MOBI7 结构信息有限 |
| AZW | Calibre 归一化为 EPUB | 不允许（报错并提示 azw3；默认输出映射为 azw3） | 旧式容器，仅作输入 |
| PDF | Calibre `pdftohtml` 重排 → EPUB → 切块 | 可尝试转换 | 仅支持带文本层的 PDF（不支持扫描件 OCR）；PDF 输出本机 Calibre 失败，见下 |
| DOCX | Calibre → EPUB | 可转换 | 复杂排版/脚注样式经 Calibre 重排可能变化；封面回读为尽力而为（未检出记 WARNING） |
| HTML/HTM | Calibre → EPUB | —（输入默认输出 EPUB） | 单文件 HTML 会被切块识别多书 |
| TXT | 纯标准库原生转换为 EPUB（按 Book/Chapter/Part/第X章 等切分） | 可转换 | 编码自动识别（UTF-8/UTF-16/GB18030/Big5/CP1252 等）；TXT 输出不保留封面/目录/图片/版式（逐项 WARNING 说明） |
| 其他（FB2、扫描版 PDF 等） | 不支持，明确报错 `UNSUPPORTED_FORMAT` / `CORRUPT_FILE` | — | 不会静默当成成功 |

DRM：检测到加密（EPUB `META-INF/encryption.xml` 中非字体混淆算法、或 Calibre 报告 DRM 错误）时抛出 `DRM_PROTECTED`，拒绝处理，**不尝试绕过**。字体混淆（`idpf.org/2008/embedding` 等）不属于 DRM，正常处理。

---

## 10. 配置

`config/default.json` 为默认配置；用 `--config my.json` 传入覆盖项（深度合并，只写想改的键）；部分项可被环境变量覆盖。

关键配置：

| 键 | 默认 | 说明 |
|---|---|---|
| `paths.input/output/reports/logs/cache` | 相对工程根目录 | 运行目录 |
| `formats.default_output` | 见上表 | 各输入格式默认输出 |
| `formats.convertible_targets` | `epub,azw3,mobi,pdf,docx,txt` | 允许的转换目标 |
| `formats.calibre_timeout_seconds` | 300 | Calibre 单次调用超时 |
| `detection.min_words_per_book` | 200 | 自动拆分时每本书的最小词数 |
| `detection.min_image_pages_per_book` | 5 | 纯图片书的最小正文图片页数（与词数门槛二选一满足） |
| `detection.min_boundary_score` | 3.0 | 强候选最低分 |
| `detection.auto_confirm_threshold` | 0.75 | 自动拆分最低置信度 |
| `detection.review_threshold` | 0.55 | 置信度低于该值判为 `uncertain` |
| `validation.coverage_pass / coverage_warn` | 0.97 / 0.90 | 内容覆盖率阈值 |
| `validation.duplicate_jaccard` | 0.85 | 重复书籍判定 |
| `validation.shingle_size / shingle_step` | 8 / 4 | 内容指纹窗口（锚点采样平均间隔 step） |
| `metadata.online_lookup` | false | 外部书目补全总开关（`--online` 或 `EBS_ONLINE_LOOKUP=1` 开启） |
| `metadata.cover_lookup` | true | 在线补全开启时是否也查封面 |
| `metadata.sources` | `openlibrary, googlebooks` | 外部书目来源及顺序 |
| `ai.enabled / provider / model / base_url` | false / none / 空 / 空 | AI 审核配置（`--ai` 或 `EBS_AI_ENABLED=1` 开启） |

环境变量：`EBS_AI_ENABLED`、`EBS_AI_PROVIDER`、`EBS_AI_MODEL`、`EBS_AI_BASE_URL`、`EBS_ONLINE_LOOKUP`、`CALIBRE_PATH`；各 Provider 的 API Key 见下节。

---

## 11. AI Provider 接入（可选）

统一接口 `ai.base.AIProvider`：`is_available()` 与 `complete(system_prompt, user_prompt) -> str`。核心流程只依赖该接口，不 import 任何厂商 SDK。

| Provider (`ai.provider`) | 默认端点 | 默认模型 | API Key 环境变量（按优先级） |
|---|---|---|---|
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` | `EBS_AI_API_KEY`、`OPENAI_API_KEY` |
| `deepseek` | `https://api.deepseek.com/v1` | `deepseek-chat` | `EBS_AI_API_KEY`、`DEEPSEEK_API_KEY` |
| `anthropic` / `claude` | `https://api.anthropic.com/v1` | `claude-3-5-sonnet-latest` | `EBS_AI_API_KEY`、`ANTHROPIC_API_KEY` |
| `gemini` / `google` | `https://generativelanguage.googleapis.com/v1beta` | `gemini-1.5-flash` | `EBS_AI_API_KEY`、`GEMINI_API_KEY`、`GOOGLE_API_KEY` |
| `custom`（任意 OpenAI 兼容网关） | `EBS_AI_BASE_URL` 或 `ai.base_url` | 需在配置中指定 `ai.model` | `EBS_AI_API_KEY` |
| `none` | — | — | 不调用任何 AI |

示例（Git Bash）：

```bash
export EBS_AI_PROVIDER=deepseek
export DEEPSEEK_API_KEY="你的 Key"
python scripts/run.py split input/book.epub --ai
# 或者不传 --ai，改为配置 ai.enabled=true / 环境变量 EBS_AI_ENABLED=1
```

- API Key **只从环境变量读取**，不写入任何配置文件；日志/报告中出现的已知 Key 值会被 `redact_secrets` 替换为 `***`（自动化测试覆盖了“失败调用后全目录无 Key 泄漏”）。
- AI 结果只用于确认本地强边界或作为弱候选/人工确认提示；解析失败、超时、HTTP 错误、未配置 Key 时均降级到本地规则引擎并在报告警告中说明。
- 提示词模板在 `ai/prompts/`（`boundary_review_system.md`、`boundary_review_user.md`，占位符 `{{REQUEST_JSON}}`）。
- 新增 Provider：在 `ai/providers.py` 实现 `complete()`，在 `create_provider()` 注册名称并在 `KEY_ENV` 声明 Key 环境变量即可；无需改动检测/拆分核心。

---

## 12. 安全与数据保护

- 原始文件只读打开，测试断言拆分前后 SHA-256 不变。
- 输出永不覆盖：新任务使用递增编号目录；成品文件名冲突时追加 `_2`；`produce_output` 拒绝写入已存在路径。
- 不删除用户文件；只清理本任务自己的 `.work` 临时目录（`processing.keep_staging=true` 可保留用于排查）。
- FAIL 成品移入 `rejected/` 而非删除；输入目录、不支持文件保持原样。
- 不绕过 DRM；不联网上传书籍内容；外部查询默认关闭且只发送 ISBN。
- AI 关闭时零网络请求；测试中通过替换 HTTP 层验证，不产生真实外网调用。
- 失败时保留日志、`task.json` 与报告，便于 `resume` 或排查。

---

## 13. 测试

```bash
python -m unittest discover -s tests -p "test_*.py" -v
# 或按模块
python -m unittest tests.test_cli_epub -v
python -m unittest tests.test_validation_safety -v
python -m unittest tests.test_formats_and_batch -v
python -m unittest tests.test_ai_metadata -v
python -m unittest tests.test_v020_requirements -v
python -m unittest tests.test_image_only_comics -v
```

- 仅用标准库 `unittest`；测试工作区创建在系统临时目录 `%TEMP%/universal_ebook_splitter_tests`，自动清理，不污染工程目录。
- 最新结果：**62 个用例全部通过**（约 100 秒；其中多格式/转换用例需要本机 Calibre）。详见 `docs/TEST_REPORT.md`。
- 合成样本（`tests/helpers.py`）：EPUB（每个 fixture 独立生成，非调用生产 `build_epub`）、TXT、HTML、PDF、以及经 Calibre 生成的 AZW3/MOBI/AZW/DOCX 输入。

---

## 14. 已知限制（如实声明）

已实现并经自动化测试或本机真实命令验证的功能见 `docs/TEST_REPORT.md`；以下为**未验证或受环境限制**的事项：

1. **PDF 作为输出**：本机 Calibre 5.39.1 转换 EPUB→PDF 失败（`Loading not complete after 60 seconds, aborting`，与 pdftohtml/Qt 相关）。工具会逐本标记“格式转换失败”、清理残缺文件、不伪造扩展名，并给出 `partial`/`failed` 与退出码 1；换到 Calibre 正常的机器上该路径应可用，但未在本机成功验证。
2. **真实在线书目查询**：本机无 pip 网络且未对 Open Library / Google Books 发起真实请求；`EnrichmentService` 的请求地址、JSON 解析、ISBN 校验与合并不覆盖逻辑均用本地假 HTTP 层测试；真实服务可用性/限流未验证。
3. **真实 AI API 调用**：各 Provider 的请求格式/响应解析用 mock 测试；真实联网调用未验证（无网络与 Key）。失败降级与 Key 不泄漏已用不可达本地端点验证。
4. **规模**：合成合集实测 1、2、5、13 本端到端通过；没有硬编码上限（两位编号自动扩为三位），但 50/100 本真实合集未测试；超大单文件性能未评估。
5. **真实出版物多样性**：复杂嵌套 EPUB3、固定版式（FXL）、多语言混排、扫描版 PDF（无文本层，不支持 OCR）、漫画/图册等未验证；中文标记规则（第X卷/章）仅做了简单单元验证，未用真实中文电子书做端到端验证，中文作者署名启发式可能误判，需人工核对元数据。
6. **DOCX 封面回读**：Calibre 输出 DOCX 后回读封面可能是 WARNING（尽力而为），不是 FAIL。
7. **旧式 AZW/MOBI7**：仅通过 Calibre 归一化处理，转换可能丢失部分排版与脚注样式；`test_azw3_mobi_azw_docx_inputs` 中的 `.azw` 样本由 MOBI 字节复制而来（容器相同），未使用带 DRM 的真实 AZW 文件。
8. **`validate` 独立复检**：不校验目录正确性（无源可比对章节顺序），章节顺序/覆盖率等仅在拆分流程中验证。
9. **只读/权限/磁盘满/损坏文件等异常路径**：覆盖了损坏 EPUB、空 TXT、不支持格式、DRM、缺失文件；磁盘写满或权限拒绝未专门模拟。
10. **交互式 `--review` 终端输入**：自动化测试覆盖 `--review-file` 与非 TTY 下拒绝；真实 TTY 交互只做过人工冒烟，无自动化用例。
11. **运行产物**：仓库不包含 `cache/`、`output/`、`logs/`、`reports/` 的运行内容；这些目录在首次运行时自动创建，请勿将个人电子书或任务产物提交到版本库。

---

## 15. 跨 AI Agent 平台

核心流程全部可通过 CLI 独立执行，不依赖任何平台。各平台接入说明：

| 平台 | 说明文件 | 典型调用方式 |
|---|---|---|
| 任意 Agent / 通用规范 | [`AGENTS.md`](AGENTS.md) | 先读 AGENTS.md 与 README.md，再在终端执行 `python scripts/run.py …` |
| WorkBuddy | [`WORKBUDDY.md`](WORKBUDDY.md) | 对话中直接要求运行 `split/analyze/…`，或阅读 AGENTS.md 后调用 Bash |
| DeepSeek Harness（或同类终端 Agent） | [`DEEPSEEK.md`](DEEPSEEK.md) | 将仓库作为工作目录，执行同一套 CLI；AI 审核可选 `provider=deepseek` |
| 豆包工作 / 豆包 Agent | [`DOUBAO.md`](DOUBAO.md) | 同上；通过终端工具运行 CLI，或配置 OpenAI 兼容网关 |
| OpenAI Codex | [`CODEX.md`](CODEX.md) | 在仓库根目录 `codex` 会话中按 AGENTS.md 执行 |
| Google Antigravity / Gemini | [`GEMINI.md`](GEMINI.md) | 同上；AI 审核可选 `provider=gemini` / `google` |
| Claude Agent / Claude Code | [`CLAUDE.md`](CLAUDE.md) | 同上；AI 审核可选 `provider=anthropic` / `claude` |

平台文件只包含该平台的兼容说明与入口，不复制或改动核心规则。

详细交付材料见：

- `docs/FINAL_REPORT.md`：最终开发与交付报告（路径、目录树、模块说明、已实现/未实现清单、环境结果、示例运行、各平台调用、最小示例）
- `docs/ARCHITECTURE.md`：架构与扩展点
- `docs/TEST_REPORT.md`：测试报告（用例矩阵、已测/未测/环境不支持）
- `docs/DEVELOPMENT_REPORT.md`：开发过程记录（关键问题与修复、设计取舍）

---

## 16. 许可证与贡献

- 本项目基于 [MIT License](LICENSE) 开源。
- 参与贡献前请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`AGENTS.md`](AGENTS.md)；版本变更记录见 [`CHANGELOG.md`](CHANGELOG.md)。
- 请不要提交任何 API Key、真实电子书或运行产物（详见 `.gitignore` 与 `CONTRIBUTING.md`）。
