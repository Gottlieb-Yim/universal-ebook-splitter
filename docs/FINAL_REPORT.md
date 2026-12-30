# Universal Ebook Splitter — 最终开发与交付报告

> **版本说明**：第 1–10 节为 v0.1.0 交付时的基线记录（其中提到的 `books/` 目录、ZIP 打包、55 个用例均属 v0.1.0 行为，已在 v0.2.0 变更或废弃）；v0.2.0 的变更与最新测试结果见文末 **第 11 节**。

- 报告日期：2026-12-30
- 项目版本：`0.2.0`（基线章节对应 `0.1.0`）
- 工程根目录：`<仓库根目录>`（本报告中的路径均为相对路径）
- 运行环境：Windows（win32/nt），Git Bash；Python 3.13.x；Calibre 5.39.1
- 交付结论：核心流程（识别→保守决策/人工确认→拆分→元数据/封面→转换→验证→报告/ZIP→恢复/批量/复检）已实现并通过 55 个自动化用例；真实示例已产出到 `output/2026-12-30_任务001`（EPUB，3 本）与 `output/2026-12-30_任务002`（AZW3，3 本）。未验证事项见第 5 节，均未声称完成。

---

## 1. 实际路径与关键位置

| 内容 | 路径 |
|---|---|
| 工程根目录 | `<仓库根目录>` |
| CLI 入口 | `scripts\run.py` |
| 默认配置 | `config\default.json` |
| 核心模块 | `core\`（14 个 .py） |
| 识别/拆分引擎 | `engines\`（normalizer/epub/detector） |
| AI 接口与提示词 | `ai\`（base/providers/service/prompts） |
| 自动化测试 | `tests\`（4 个测试模块 + helpers/testutil） |
| 示例合集（合成） | `examples\demo_collection.epub`（3 本）、`demo_collection.html`（2 本） |
| 真实示例任务 001（EPUB） | `output\2026-12-30_任务001\` |
| 真实示例任务 002（AZW3） | `output\2026-12-30_任务002\` |
| 全局报告副本 | `reports\` |
| 任务日志 | `logs\` |
| 文档 | `README.md`、`AGENTS.md`、`WORKBUDDY.md`、`DEEPSEEK.md`、`DOUBAO.md`、`CODEX.md`、`GEMINI.md`、`CLAUDE.md`、`docs/ARCHITECTURE.md`、`docs/TEST_REPORT.md`、`docs/DEVELOPMENT_REPORT.md`、本文件 |

---

## 2. 完整目录树（省略 `cache/` 内部工作文件与 `__pycache__`）

```
Universal Ebook Splitter/
├─ ai\
│  ├─ prompts\
│  │  ├─ boundary_review_system.md
│  │  └─ boundary_review_user.md
│  ├─ __init__.py
│  ├─ base.py
│  ├─ providers.py
│  └─ service.py
├─ cache\                         # 运行时临时工作目录（cache/tmp 内可能残留开发期冒烟副本，可手动清理）
├─ config\
│  └─ default.json
├─ core\
│  ├─ __init__.py
│  ├─ calibre.py
│  ├─ config.py
│  ├─ converter.py
│  ├─ enrichment.py
│  ├─ epub_package.py
│  ├─ htmldom.py
│  ├─ metadata.py
│  ├─ models.py
│  ├─ pipeline.py
│  ├─ report.py
│  ├─ tasks.py
│  ├─ utils.py
│  └─ validator.py
├─ docs\
│  ├─ ARCHITECTURE.md
│  ├─ DEVELOPMENT_REPORT.md
│  ├─ FINAL_REPORT.md
│  └─ TEST_REPORT.md
├─ engines\
│  ├─ __init__.py
│  ├─ detector.py
│  ├─ epub.py
│  └─ normalizer.py
├─ examples\
│  ├─ demo_collection.epub        # 合成合法示例：3 本书合集
│  └─ demo_collection.html        # 合成合法示例：2 本书 HTML
├─ input\                         # 用户输入目录（空）
├─ logs\
│  ├─ 2026-12-30_任务001.log
│  └─ 2026-12-30_任务002.log
├─ output\
│  ├─ 2026-12-30_任务001\
│  │  ├─ books\
│  │  │  ├─ 01_The Example Book 1_Alice Example.epub
│  │  │  ├─ 02_The Example Book 2_Bob Sample.epub
│  │  │  └─ 03_The Example Book 3_Cara Test.epub
│  │  ├─ covers\   (3 个 .png)
│  │  ├─ metadata\ (3 个 .json)
│  │  ├─ reports\  (report.json, report.md)
│  │  ├─ ZIP\全部电子书.zip
│  │  └─ task.json
│  └─ 2026-12-30_任务002\
│     ├─ books\   (3 个 .azw3)
│     ├─ covers\  (3 个 .png)
│     ├─ metadata\ (3 个 .json)
│     ├─ reports\ (report.json, report.md)
│     ├─ ZIP\全部电子书.zip
│     └─ task.json
├─ reports\
│  ├─ 2026-12-30_任务001.json / .md
│  └─ 2026-12-30_任务002.json / .md
├─ scripts\
│  └─ run.py
├─ tests\
│  ├─ __init__.py
│  ├─ helpers.py
│  ├─ test_ai_metadata.py
│  ├─ test_cli_epub.py
│  ├─ test_formats_and_batch.py
│  ├─ test_validation_safety.py
│  └─ testutil.py
├─ README.md
├─ AGENTS.md
├─ CLAUDE.md
├─ CODEX.md
├─ DEEPSEEK.md
├─ DOUBAO.md
├─ GEMINI.md
└─ WORKBUDDY.md
```

---

## 3. 核心模块说明

| 模块 | 职责 | 关键点 |
|---|---|---|
| `engines/normalizer.py` | 输入格式检测与归一化为“工作用 EPUB” | EPUB 原生；TXT 纯标准库确定性转换（BOM/UTF-16/UTF-8/GB18030/Big5/CP1252 解码、标题识别、段落化）；AZW3/MOBI/AZW/PDF/DOCX/HTML 经 Calibre `ebook-convert`；为每种格式记录 `limitations`、`normalization` |
| `core/htmldom.py` | 纯标准库容错 HTML DOM | 解析/序列化、文本抽取、`split_body_into_chunks` 按主标题（h1/h2）切块，处理嵌套 `<section class="book">`、封面图块、连续标题等边界 |
| `core/epub_package.py` | EPUB 读取/校验/构建 | `EpubPackage` 校验 mimetype、解析 container/OPF/spine/NAV/NCX/封面/加密；非字体混淆加密抛 `DRMProtectedError`；`build_epub` 生成 EPUB3 + NCX（mimetype 不压缩、UTC 修改时间、固定时间戳）；ISBN 与作者排序工具 |
| `engines/epub.py` | 单元载入、切块、物化、回读 | 大文档切为虚拟 href 单元；`filter_toc` 裁剪到本书范围；`materialize_book` 复制选中单元、收集资源与本书封面、生成独立 EPUB；`read_epub_content` 供验证与复检 |
| `engines/detector.py` | 合集边界识别（五层交叉验证） | 正则词汇（英/中）、TOC 标注、候选生成（book/part 标记、版权页簇、章节重置、书名页）、相邻合并、封面吸收、加权打分与保守 `finalize`、`apply_ai_review`、`apply_manual_review` |
| `core/metadata.py` | 逐本元数据与封面 | 优先级：本书版权/书名页 > 源包元数据（仅单本）> 文件名（单本兜底）> 外部补全；逐字段 `field_sources`、`missing_fields`、`pending_confirmation`；封面：单本源封面 / 本书段内嵌图（≥2000B、排除合集封面哈希与已用哈希）/ 外部 / 保持缺失 |
| `core/enrichment.py` | 可选外部书目补全 | 默认关闭；Open Library → Google Books；只发 ISBN；返回记录 ISBN 必须匹配；只填空白字段，冲突只记录不覆盖；封面图片大小与文件头校验 |
| `ai/base.py`、`ai/providers.py`、`ai/service.py` | 可插拔 AI 语义审核 | `AIProvider` 抽象 + `NullProvider`；OpenAI 兼容（OpenAI/DeepSeek/自定义）、Anthropic、Gemini；Key 仅读环境变量；`redact_secrets`；`parse_boundary_response` 容错解析；`build_boundary_request` 预算内摘要；失败降级；AI 不能强制拆分 |
| `core/validator.py` | 质量验证 | 文件存在/可正常打开/格式正确/正文存在/章节完整/章节顺序/内容完整性/无明显截断/图片资源/目录导航/封面/元数据标题/作者/语言/完整性/写入回读/重复书籍/章节串书；非 EPUB 先 `ebook-meta` 再回读 EPUB；`standalone_validate` 供 `validate` 命令 |
| `core/converter.py` | 目标格式选择与产物生成 | `choose_target_format`（默认映射、AZW→AZW3 说明、`--format azw` 拒绝）；`produce_output`（EPUB 复制，其它 Calibre，失败清理残缺文件，拒绝覆盖） |
| `core/pipeline.py` | 编排与恢复 | 只读 `analyze_file`；`process_source` 任务创建/恢复校验、归一化、识别 + AI + 人工复核、逐本元数据/物化/转换/验证、`rejected/` 隔离、ZIP、报告、异常兜底、`.work` 清理 |
| `core/tasks.py`、`core/report.py` | 任务目录与报告 | `YYYY-MM-DD_任务NNN` 原子递增；`task.json`；`report.json`（结构化字段、逐本验证、ZIP 明细）与 `report.md`（中文可读报告）并复制到全局 `reports/` |
| `core/calibre.py` | Calibre 封装 | 工具路径探测（`CALIBRE_PATH`、PATH、默认安装目录）、带超时与日志的调用、`convert_to_epub`/`convert_ebook`/`get_cover`/`read_metadata`、DRM 错误识别、`environment_report` |
| `core/config.py`、`core/models.py`、`core/utils.py` | 基础 | 深度合并配置 + 环境变量覆盖；全部 dataclass 模型与异常码；哈希/文件名清理/原子写入/锚点 shingle/覆盖率/Jaccard |
| `scripts/run.py` | 统一 CLI | env/analyze/split/batch/validate/resume；`--format/--to`、`--review`、`--review-file`、`--online`、`--ai/--no-ai`、`--json`、`--recursive`、`--no-dedup`；中文提示；退出码 0/2/1 |

详细架构与扩展点见 `docs/ARCHITECTURE.md`。

---

## 4. 已实现功能清单（对应需求）

| 需求 | 状态 | 说明/证据 |
|---|---|---|
| 任意数量书籍识别与拆分（不设固定上限） | 已实现并测试 | 1/2/5/13 本端到端通过；序号超过 99 自动三位；无硬编码上限 |
| 自动识别数量、起止边界、逐本拆分、正文完整 | 已实现并测试 | 检测器 + 覆盖率 100% 示例；单 XHTML 多书可拆 |
| 五层识别（结构/目录/正文语义/AI/交叉验证） | 已实现 | `engines/detector.py` + `ai/service.py`；AI 仅确认或提示 |
| 无法准确判断不擅自拆分，输出置信度并请求确认 | 已实现并测试 | needs_review、退出码 2、`--review-file`/`--review`、报告原因与候选表 |
| 通用拆分：保留原文、章节结构、目录导航、图片、排版，不混书、不改写 | 已实现并测试 | `materialize_book` 原样复制单元与资源；独立验证串书/图片/目录/覆盖率 |
| 元数据字段与七步流程、来源优先级、来源记录、不编造 | 已实现并测试 | `core/metadata.py`；缺元数据用例断言留空、缺失字段、无来源伪造 |
| 独立封面（本书封面优先、不冒用合集封面、缺失保持缺失） | 已实现并测试 | 哈希排除合集封面与已用封面；缺封面用例覆盖 |
| 输出格式可配置、转换在拆分之后、转换后重新验证 | 已实现并测试 | epub/azw3/mobi/docx/txt 输出测试；PDF 见限制；`default_output` 可配 |
| 13+ 项验证与 PASS/WARNING/FAIL 报告 | 已实现并测试 | `core/validator.py`（实际 19 个命名检查项，覆盖要求 13 项）；截断/串书/错误封面/损坏用例 |
| 指定目录结构 | 已实现 | 见目录树；`docs/` 已含报告 |
| 统一 CLI 与 README 命令可直接运行 | 已实现并实测 | `scripts/run.py`；示例命令已真实执行 |
| 14 阶段流程与任务目录规范 | 已实现 | `docs/ARCHITECTURE.md` 数据流；`output/YYYY-MM-DD_任务NNN/` |
| 报告字段（JSON/Markdown） | 已实现 | 字段见 `reports/2026-12-30_任务001.md` |
| 安全保护（不改输入、不覆盖、不删用户文件、不绕 DRM、不上传、Key 不进日志、临时目录、失败留日志、恢复不重复生成） | 已实现并测试 | 多处测试断言输入哈希不变、旧任务哈希不变、`rejected/`、无 Key 泄漏、resume 哈希/复用、resume 拒绝源变化 |
| 批量处理与去重 | 已实现并测试 | `batch`、`--no-dedup`、`--recursive` |
| `validate` 独立复检 | 已实现并测试 | 目录/文件复检 + 跨文件重复 |
| 恢复 `resume` | 已实现并测试 | 待确认、已完成、缺成品重建、源变化拒绝 |
| AI Provider 抽象与多厂商预留、离线降级 | 已实现并测试（mock） | 5 类 Provider + 自定义网关；失败降级；真实 API 未验证 |
| 外部书目补全（默认关闭） | 已实现并测试（假 HTTP） | Open Library/Google Books；真实查询未验证 |
| 跨 Agent 文档 | 已实现 | README、AGENTS、6 个平台文件 |
| 自动化测试（标准库） | 已实现并全部通过 | 55 用例；见 `docs/TEST_REPORT.md` |

---

## 5. 未实现 / 未测试 / 当前环境不支持（如实清单）

**未实现：**
- 扫描版 PDF 的 OCR（无文本层 PDF 不在支持范围）。
- 移除 DRM（明确拒绝，不实现）。
- GUI；仅 CLI 与库调用。
- Linux/macOS 专门适配与打包安装脚本（代码仅用标准库与 `pathlib`，但未在这些系统测试）。
- PDF 输出成功路径未能在本机验证（见下）。

**已实现但未用真实环境验证（测试仅为 mock/本地假服务）：**
- 真实 Open Library / Google Books 请求（网络与返回格式可用性）。
- 真实 OpenAI / DeepSeek / Anthropic / Gemini / 自建网关调用（请求结构、解析、HTTP 错误包装、降级与 Key 脱敏已测）。
- 真实 TTY 下 `--review` 交互（非交互与 `--review-file` 已由自动化覆盖）。
- 50/100 本真实合集与超大单文件性能；13 本合成合集已通过。
- 中文真实电子书端到端；中文标记/作者启发式只做了简单单元验证（`第一卷/第二卷` 识别成功，`第一章` 不误判），中文作者提示可能误判。
- 复杂真实出版物：嵌套 EPUB3、固定版式、图片型漫画、多语言混排等。

**当前环境不支持/受限：**
- **PDF 作为输出**：本机 Calibre 5.39.1 转换 EPUB→PDF 失败（`Loading not complete after 60 seconds, aborting`）。工具报告“格式转换失败”，清理残缺文件，该书 `failed`，不伪造成品；任务状态 `partial`/`failed`，退出码 1。自动化用例 `test_pdf_target_either_validates_or_fails_cleanly` 在本机按干净失败分支通过。
- **旧式 AZW 作为输出**：不支持，`--format azw` 报错并提示 `azw3`；AZW 作为输入经 Calibre 归一化（测试样本由 MOBI 字节复制为 `.azw`）。
- **DOCX 封面回读**：可能为 WARNING（Calibre 回读未识别封面）；不判 FAIL、不假报 PASS。
- **TXT 输出**：不保留封面/目录/图片/版式，对应检查为 WARNING。
- 系统提示的 Python 路径版本号为 3.13.12，实际解释器报告 3.13.14（以 `env --json` 为准）。

---

## 6. 自动化测试报告（摘要）

- 命令：`python -m unittest discover -s tests -p "test_*.py"`
- 结果：**Ran 55 tests in 80.211s — OK**（0 失败、0 错误、0 跳过）
- 分布：`test_cli_epub.py` 8；`test_validation_safety.py` 15；`test_formats_and_batch.py` 14（含输出/输入格式各 4 个子测试）；`test_ai_metadata.py` 18。
- 覆盖：EPUB 单/多本、13 本、同文件多书、缺封面/元数据、重复书、截断/串书/损坏成品、DRM 与字体混淆、边界安全、人工确认与恢复、批量去重、validate 交叉重复、TXT/HTML/PDF/AZW3/MOBI/AZW/DOCX 输入、AZW3/MOBI/DOCX/TXT/PDF 输出路径、AI 解析/Provider 形状/降级/Key 脱敏、外部书目合并/ISBN 守卫/封面校验。
- 逐用例断言与已测/未测矩阵见 `docs/TEST_REPORT.md`。

---

## 7. Calibre 环境检测结果（`python scripts/run.py env --json`）

| 项 | 结果 |
|---|---|
| 平台 | win32 / nt |
| Python | 3.13.x（`<Python 解释器路径>`） |
| 工程根目录 | `<仓库根目录>` |
| Calibre 已安装 | 是，版本 `ebook-convert.exe (calibre 5.39.1)`，路径 `<Calibre 安装目录>` |
| 工具可用性 | `ebook-convert` 可用、`ebook-meta` 可用、`calibre-debug` 可用、`calibredb` 可用 |
| calibre-debug Python | 可用（`CALIBRE_PY_OK 3.8.5`） |
| 第三方 Python 包 | lxml/bs4/pytest/PIL/fitz/pypdf/docx/ebooklib/requests/yaml 均无（工程不依赖） |
| 目录可写性 | input/output/reports/logs/cache 全部 writable |
| 实测转换能力 | EPUB→AZW3/MOBI/DOCX/TXT 成功；PDF 输入（pdftohtml）成功；EPUB→PDF 失败（Qt/pdftohtml 60 秒加载超时） |

---

## 8. 各 AI Agent 平台调用方式

通用原则：所有平台都通过终端执行同一个 CLI，入口文件为 `README.md` 与 `AGENTS.md`；平台专属文件仅写兼容说明。

| 平台 | 入口文件 | 调用方式摘要 | 可选 AI Provider 配置 |
|---|---|---|---|
| WorkBuddy | `WORKBUDDY.md` | 对话中要求“运行 `python scripts/run.py split ...`”，用 Bash 工具在工程根目录执行；`analyze` 只读先行 | `EBS_AI_PROVIDER=deepseek` + `DEEPSEEK_API_KEY` 等，`--ai` |
| DeepSeek Harness / DeepSeek 终端 Agent | `DEEPSEEK.md` | 以仓库为工作目录，按 `AGENTS.md` 执行 `analyze/split/batch/validate/resume` | `EBS_AI_PROVIDER=deepseek`、`DEEPSEEK_API_KEY`（默认模型 `deepseek-chat`） |
| 豆包工作（Doubao） | `DOUBAO.md` | 终端执行统一 CLI；非交互边界用 `review.json` + `--review-file` | `provider=custom` + `EBS_AI_BASE_URL`、`EBS_AI_MODEL`、`EBS_AI_API_KEY`（OpenAI 兼容网关） |
| OpenAI Codex | `CODEX.md` | 仓库根目录启动会话，自动读取 `AGENTS.md`，命令行调用同一 CLI；离线沙箱可运行除 Calibre 转换外的流程 | `EBS_AI_PROVIDER=openai`、`OPENAI_API_KEY`（默认 `gpt-4o-mini`） |
| Google Antigravity / Gemini | `GEMINI.md` | 打开仓库为工作区，终端执行 CLI 与 unittest | `EBS_AI_PROVIDER=gemini`、`GEMINI_API_KEY`/`GOOGLE_API_KEY`（默认 `gemini-1.5-flash`） |
| Claude Agent / Claude Code | `CLAUDE.md` | 根目录会话，用 Bash 执行 CLI；修改后跑 unittest | `EBS_AI_PROVIDER=anthropic`、`ANTHROPIC_API_KEY`（默认 `claude-3-5-sonnet-latest`） |

PowerShell 示例（设置临时环境变量）：

```powershell
$env:EBS_AI_PROVIDER = "deepseek"
$env:DEEPSEEK_API_KEY = "sk-..."
python scripts/run.py split examples\demo_collection.epub --ai
```

命令示例（Git Bash / cmd 同样可用）：

```bash
python scripts/run.py analyze examples/demo_collection.epub
python scripts/run.py split examples/demo_collection.epub --format azw3
python scripts/run.py validate output/2026-12-30_任务001/books
python scripts/run.py batch input/ --recursive
python scripts/run.py resume output/2026-12-30_任务001
```

说明：`--review-file` 的 JSON 格式、`--config` 覆盖写法、AI 环境变量完整表见 `README.md` 第 3、10、11 节。

---

## 9. 最小实际运行示例（已在本机执行）

### 9.1 输入

`examples/demo_collection.epub`：用 `tests/helpers.py` 合成的合法 EPUB3 合集，3 本书（The Example Book 1/2/3，作者 Alice Example / Bob Sample / Cara Test，各 2 章，含独立封面与版权页/ISBN，以及合集封面和总目录）。

### 9.2 只读分析

```
> python scripts/run.py analyze examples/demo_collection.epub
文件        : examples\demo_collection.epub
格式        : epub（148170 字节）
归一化方式  : native
内容单元    : 9 个；目录条目 3 个；约 1396 词
默认输出    : epub
识别模式    : multi；置信度 0.95；需要人工确认=False
识别书籍数  : 3（候选方案 3 本）
  · 发现 3 个强边界候选，预计拆分为 3 本书。
  候选单元   0: 分数=5.00 强信号=是 《The Example Book 1》 Alice Example  [toc-generic-group, copyright-page, title-page]
  候选单元   3: 分数=5.00 强信号=是 《The Example Book 2》 Bob Sample  [toc-generic-group, copyright-page, title-page]
  候选单元   6: 分数=5.00 强信号=是 《The Example Book 3》 Cara Test  [toc-generic-group, copyright-page, title-page]
  方案：单元 0–2  《The Example Book 1》 作者：Alice Example
  方案：单元 3–5  《The Example Book 2》 作者：Bob Sample
  方案：单元 6–8  《The Example Book 3》 作者：Cara Test
```

### 9.3 拆分为 EPUB

```
> python scripts/run.py split examples/demo_collection.epub
创建任务 2026-12-30_任务001：examples\demo_collection.epub
[2026-12-30_任务001] 载入 9 个内容单元，共约 1396 词。
[2026-12-30_任务001] 识别结果：mode=multi confidence=0.95 requires_review=False 候选 3 个。
[2026-12-30_任务001] 第 1 本完成：状态 done，验证 PASS
[2026-12-30_任务001] 第 2 本完成：状态 done，验证 PASS
[2026-12-30_任务001] 第 3 本完成：状态 done，验证 PASS
任务：2026-12-30_任务001    状态：completed （完成）
  [done   ] 01_The Example Book 1_Alice Example.epub         《The Example Book 1》 PASS，覆盖率 100.0%
  [done   ] 02_The Example Book 2_Bob Sample.epub            《The Example Book 2》 PASS，覆盖率 100.0%
  [done   ] 03_The Example Book 3_Cara Test.epub             《The Example Book 3》 PASS，覆盖率 100.0%
ZIP：output\2026-12-30_任务001\ZIP\全部电子书.zip
```

产物：`books/` 3 个 EPUB、`covers/` 3 个独立 PNG、`metadata/` 3 个 JSON（含 `field_sources`）、`reports/report.json` 与 `report.md`、`ZIP/全部电子书.zip`、`task.json`。

### 9.4 拆分并转换为 AZW3

```
> python scripts/run.py split examples/demo_collection.epub --format azw3
创建任务 2026-12-30_任务002：…
任务：2026-12-30_任务002    状态：completed （完成）
  [done   ] 01_The Example Book 1_Alice Example.azw3         《The Example Book 1》 PASS，覆盖率 100.0%
  [done   ] 02_The Example Book 2_Bob Sample.azw3            《The Example Book 2》 PASS，覆盖率 100.0%
  [done   ] 03_The Example Book 3_Cara Test.azw3             《The Example Book 3》 PASS，覆盖率 100.0%
```

### 9.5 独立复检

```
> python scripts/run.py validate output/2026-12-30_任务001/books
[PASS   ] …\01_The Example Book 1_Alice Example.epub
[PASS   ] …\02_The Example Book 2_Bob Sample.epub
[PASS   ] …\03_The Example Book 3_Cara Test.epub
验证完成：共 3 个文件；PASS 3，WARNING 0，FAIL 0
```

### 9.6 测试

```
> python -m unittest discover -s tests -p "test_*.py"
Ran 55 tests in 80.211s
OK
```

---

## 10. 安全与数据声明

- 输入文件只读；示例输入 SHA-256 在拆分前后不变（测试断言）。
- 所有产物都在新任务目录；从不覆盖已有任务或文件（重复运行生成 任务003…）。
- 没有删除或移动任何用户文件；FAIL 成品只移入本任务 `rejected/`。
- 未绕过任何 DRM；DRM 文件被识别并拒绝。
- 默认不联网：`--online` 默认关闭，AI 默认关闭；没有上传书籍内容的功能；外部查询只发送 ISBN。
- API Key 只来自环境变量；日志、报告、清单中不存在明文 Key（自动化用例遍历任务目录/日志/报告验证）。
- 未伪造任何成功状态：PDF 输出失败、重复书、缺元数据、DRM、损坏文件等均如实写入报告并以退出码/状态体现。

---

## 11. v0.2.0 更新说明（2026-12-30）

> 本节为 v0.2.0 的权威变更记录；与上文基线描述冲突时以本节及 `CHANGELOG.md` 为准。

### 11.1 修复

- **合集封面泄漏**：漫画等以图片页为主的合集，其封面页/封面图片不再被并入某一本单书；拆分物化时跳过合集级封面页，单本内容中指向合集封面的图片引用一并移除，合集封面资源不再写入单本 EPUB。
- **合集元数据隔离**：多本合集拆分时严格隔离合集元数据（书名、作者、出版社、日期、简介、主题、版权、标识符、系列、封面），仅共享语言字段。
- **纯图片漫画合集拆分**：支持按顶层目录卷册系列拆分（如 `名侦探柯南 卷1`–`卷8`，同一前缀至少 2 个不同序号）；纯图片书按图片页数（`detection.min_image_pages_per_book`，默认 5）判断最小长度；验证阶段按图片页判定正文存在，并以图片字节集合签名做重复检测，修复 0 词图片书被误判“正文过短/重复”而无法交付的问题。

### 11.2 变更

- **输出目录调整**：拆分后的电子书直接输出到 `output/`（重名自动追加后缀，不覆盖已有文件）；`covers/`、`metadata/`、`reports/`、`task.json` 等工作过程文件仍位于 `output/YYYY-MM-DD_任务NNN/`。
- **结束清理询问**：拆分结束后列出工作过程文件并询问是否删除（`y/N`）；`--cleanup` 直接清理，`--keep-work` 跳过询问保留，`--json` 模式不交互。清理只删除工作目录、报告副本与日志，保留 `output/` 中的电子书。
- **移除 ZIP 打包**：删除拆分后生成 ZIP 压缩包的全部代码、配置项、报告章节与 CLI 输出。

### 11.3 自动化测试（v0.2.0）

- 命令：`python -m unittest discover -s tests -p "test_*.py"`
- 结果：**Ran 62 tests in 96.026s — OK**（62/62 通过，0 失败，0 错误，0 跳过）
- 新增：`tests/test_v020_requirements.py`（6 个用例：漫画式合集封面/元数据隔离、输出目录与清理询问等）、`tests/test_image_only_comics.py`（1 个用例：纯图片卷册合集、0 词正文拆分回归）。
- 真实样本验证：使用《名侦探柯南（第1部：卷1-卷8）》AZW3 实测，8 卷全部拆出且各自独立封面，无合集封面/元数据泄漏；纯图片卷无文字层，作者/出版社/日期/ISBN 按规则留空并标记 WARNING。
- 逐用例说明见 `docs/TEST_REPORT.md` 第 5 节。

### 11.4 仓库说明

- 本仓库不包含真实版权电子书与拆分产物：`input/`、`output/`、`logs/`、`reports/`、`cache/` 仅保留 `.gitkeep` 占位，示例文件为 `examples/` 下的合成样本。
