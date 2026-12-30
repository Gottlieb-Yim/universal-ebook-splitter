# 测试报告（TEST_REPORT）

> **版本说明**：第 1–4 节为 v0.1.0 基线记录（其中 `books/` 目录、ZIP 打包、55 个用例均为 v0.1.0 行为）；v0.2.0 的测试结果与新增用例见 **第 5 节**。

- 测试日期：2026-12-30
- 测试命令：`python -m unittest discover -s tests -p "test_*.py"`
- 最近一次全量结果（v0.1.0 基线）：**Ran 55 tests in 80.211s — OK（55/55 通过，0 失败，0 错误，0 跳过）**
- 最新全量结果（v0.2.0）：**Ran 62 tests in 96.026s — OK（62/62 通过）**，见第 5 节
- 测试框架：Python 标准库 `unittest`（环境无 pip 网络，未安装 pytest）
- 测试工作区：`%TEMP%/universal_ebook_splitter_tests/<name>_xxxx`（每个用例独立，`addCleanup` 清理；不污染工程 `output/`）
- 子进程方式：多数端到端用例通过 `sys.executable scripts/run.py ... --config <临时配置>` 真实调用 CLI，并清除宿主环境中的 `EBS_AI_*`、各厂商 API Key、`CALIBRE_PATH`、`EBS_ONLINE_LOOKUP`，避免环境干扰。

环境：Windows（win32/nt）、Python 3.13.x、Calibre 5.39.1（默认安装目录，`ebook-convert/ebook-meta/calibre-debug/calibredb` 可用，`calibre-debug` 内嵌 Python 3.8.5）。

## 1. 用例统计

| 测试模块 | 用例数 | 耗时（约） | 覆盖重点 |
|---|---:|---:|---|
| `tests/test_cli_epub.py` | 8 | 约 14 秒 | EPUB 端到端：只读分析、单本、2/5/13 本合集、同 XHTML 多书、缺封面、重复运行不覆盖 |
| `tests/test_validation_safety.py` | 15 | 约 7 秒 | 检测安全（Part/章节不误拆、单候选靠后需确认）、人工边界、resume、重复隔离、缺元数据不编造、DRM、损坏/空/不支持、验证器直接测试（截断/串书/损坏/封面错） |
| `tests/test_formats_and_batch.py` | 14（含输出/输入格式各 4 个子测试） | 约 68 秒 | 环境 JSON、帮助、输出格式 azw3/mobi/docx/txt 转换+回读、`--format azw`/`rtf` 拒绝、PDF 输出诚实失败、TXT/HTML/PDF/AZW3/MOBI/AZW/DOCX 输入、批量去重与跳过、validate 交叉重复、resume 只重建缺失成品、源变化拒绝恢复、配置深度合并 |
| `tests/test_ai_metadata.py` | 18 | 约 6 秒 | AI 响应解析/围栏 JSON/异常、Provider 工厂与可用性、OpenAI/DeepSeek/Custom/Anthropic/Gemini 请求形状与解析（mock `_post_json`）、错误包装、Key 脱敏、空 Provider、提示词模板、AI 请求预算、AI 确认/不一致强制复核/AI 不能强制拆分/AI 失败降级、CLI 失败 AI 调用降级且全目录无 Key、外部书目默认关闭、Open Library 合并与冲突保留、Google Books 兜底与 ISBN 守卫、封面校验与回退、MetadataManager 外部补全与外部封面/关闭时保持缺失 |
| **合计** | **55** | **80.2 秒** | |

## 2. 逐项覆盖矩阵

### 2.1 合集识别与拆分（EPUB，`test_cli_epub.py`）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_analyze_is_read_only_and_reports_boundaries` | `--json` 输出 mode=multi、2 本、6 单元、3 本候选；输入 SHA 不变；不创建任务目录 | 通过 |
| `test_single_epub_split_preserves_metadata_cover_and_input` | 单本保留标题/作者/系列/封面字节；任务子目录 books/covers/metadata/reports/ZIP 齐全；报告与 metadata JSON 写入；输入不变 | 通过 |
| `test_two_book_epub_split_independent_metadata_and_covers` | 两本独立元数据/封面（互异且不是合集封面）；无串书；输入不变；ZIP 含 2 本 | 通过 |
| `test_five_book_epub_split_has_no_fixed_book_limit` | 5 本全部 delivered；index 1..5；文件名 `01_`..`05_`；ZIP 5 项；marker 隔离；覆盖率 1.0 | 通过 |
| `test_single_xhtml_containing_several_books_is_split` | 单 XHTML 多 `<section class="book">`：`hijacked_units=True`；2 本；marker 不串书 | 通过 |
| `test_missing_cover_is_kept_missing_not_fabricated` | 无封面：status=warning、cover_status=missing、缺失字段含 cover、验证“封面”PASS 且说明未冒充；EPUB 内无默认封面；covers/ 为空 | 通过 |
| `test_thirteen_book_collection_is_fully_split` | 13 本全部 done；标题/作者逐本正确；序号 01..13；ZIP 13 项；首末本 marker 隔离；cover 13 个 | 通过 |
| `test_repeat_run_never_overwrites_previous_task` | 多次 split 生成递增任务号（任务001/002/003）；首个任务成品哈希不变 | 通过 |

### 2.2 安全、人工确认与验证（`test_validation_safety.py`）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_part_markers_alone_never_trigger_split` | Part I/II + 章节重置 → 仍 single，不拆分，理由说明分部不足 | 通过 |
| `test_chapters_only_single_book` | 仅章节无 book 标记 → single、无候选 | 通过 |
| `test_lone_late_boundary_requires_review` | 唯一强边界在单元 3 → uncertain、requires_review、spans 空 | 通过 |
| `test_manual_review_requires_boundary_zero_and_ordered` | 首边界非 0 抛 ValueError；合法边界生成 2 spans | 通过 |
| `test_ambiguous_collection_pauses_then_review_file_splits` | 第一本无版权页：退出码 2、status=needs_review、items 空、books 空、无 ZIP、输入哈希不变、报告 reasons 含“人工确认”、analyze --json 列出 6 单元；`--review-file` 后 completed_with_warnings、2 本标题正确、review.completed=true | 通过 |
| `test_resume_pending_task_with_review_file` | 待确认任务 resume 无方案仍退出 2 且不新建任务；带 `--review-file`（spans 格式）复用同一任务目录完成 2 本 | 通过 |
| `test_resume_completed_task_reuses_outputs_without_reprocessing` | 已完成任务 resume：stdout/日志含“跳过重复处理”“复用已保存的拆分方案”；成品哈希不变；books 仅 1 个 epub；ZIP 存在 | 通过 |
| `test_duplicate_books_flagged_and_excluded` | 同文不同书名/ISBN：退出码 1；status=partial；第二本 failed；验证“重复书籍”FAIL 且含“重复度”；books 仅第一本；第二本位于 `rejected/`；ZIP 仅第一本；`zip.excluded` 正确 | 通过 |
| `test_missing_metadata_is_left_empty_not_fabricated` | 无作者/出版社/日期/ISBN/封面：authors=[]、缺失字段齐全、field_sources 无 authors；标题 PASS、作者 WARNING；封面缺失；即使有合集封面也不冒用 | 通过 |
| `test_drm_epub_rejected_and_font_obfuscation_allowed` | AES 加密 EPUB：analyze/split 退出 1、`DRM_PROTECTED`、books 空；字体混淆（embedding）允许 analyze | 通过 |
| `test_corrupt_empty_and_unsupported_inputs` | 损坏 EPUB→CORRUPT_FILE、空 TXT→CORRUPT_FILE、FB2→UNSUPPORTED_FORMAT、不存在文件→退出 1 | 通过 |
| `test_truncated_output_fails_coverage_and_chapter_checks` | 截断成品：overall=FAIL；内容完整性/无明显截断/章节顺序 FAIL；封面仍 PASS | 通过 |
| `test_cross_book_contamination_detected` | 把两本书装进一本并当作第一本验证：章节串书 FAIL、重复书籍 PASS、overall FAIL | 通过 |
| `test_corrupt_epub_output_fails_early` | 损坏成品：overall=FAIL；检查顺序为 文件存在 PASS → 可正常打开 FAIL → 格式正确 FAIL 后立即终止，不编造后续检查 | 通过 |
| `test_output_with_wrong_cover_bytes_fails` | 期望封面字节与嵌入不符：封面 FAIL、overall FAIL | 通过 |

### 2.3 格式、批量、校验与恢复（`test_formats_and_batch.py`，需要 Calibre；无 Calibre 则跳过）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_env_json_and_help` | `env --json` 字段齐全；`--help` / `split --help` 不需配置即可运行并列出命令与选项 | 通过 |
| `test_supported_targets_are_converted_and_revalidated` | 单本 EPUB → azw3/mobi/docx/txt：退出 0；成品存在且扩展名正确；验证 PASS/WARNING；覆盖率 ≥95%；“可正常打开”PASS；ZIP 存在；TXT 封面 WARNING；AZW3/MOBI 封面 PASS；DOCX 封面 PASS 或 WARNING（回读尽力而为）；整体状态 done 或 warning | 通过 |
| `test_unsupported_output_format_is_rejected_before_task_creation` | `--format azw` / `rtf`：退出 1、`UNSUPPORTED_OUTPUT_FORMAT`、提示 azw3、不创建任务目录 | 通过 |
| `test_pdf_target_either_validates_or_fails_cleanly` | `--format pdf`（超时 30s）：要么成功且验证 PASS/WARNING；要么退出 1、该书 failed、错误含“格式转换失败”、books 无 pdf、无 ZIP。实测本机为后者（Calibre PDF 引擎不可用） | 通过（按失败分支） |
| `test_txt_input` / `test_html_input` / `test_pdf_input` | 2 本合集由 TXT/HTML/PDF 输入拆分：2 本均交付且验证 PASS/WARNING、覆盖率 ≥95% | 通过 |
| `test_azw3_mobi_azw_docx_inputs` | 由 2 本合集经 Calibre 生成 azw3/mobi/docx 输入（azw 为同容器 MOBI 字节）；4 种输入各拆出 2 本均交付、覆盖率 ≥95%；AZW3 输入标题正确；AZW 输入默认输出 azw3 且 options.target_notes 记录映射说明 | 通过 |
| `test_batch_skips_unsupported_and_duplicate_sources` | 批量目录含已支持单本/双本、重复哈希副本、fb2、md：退出 0；跳过重复源 1 个、不支持 2 个；生成 2 个任务（1 本与 2 本），各自 completed*、ZIP 存在；输入文件原样保留 | 通过 |
| `test_batch_no_dedup_processes_identical_files_twice` | `--no-dedup` 不跳过重复：生成 2 个任务 | 通过 |
| `test_validate_command_and_cross_file_duplicates` | 对任务 books 运行 validate：退出 0、结果 1 项、PASS/WARNING；两份相同成品：第二份“重复书籍”FAIL 且退出 1；损坏文件 validate 退出 1 且输出 FAIL | 通过 |
| `test_resume_rebuilds_only_the_missing_output` | split `--json` stdout 为纯 JSON；删除第二本后 resume：退出 0、日志含跳过第 1 本与“处理第 2/2 本”、第 1 本哈希与 mtime 不变、第 2 本重建、报告 completed、books 恰 2 本 | 通过 |
| `test_resume_rejects_changed_source_file` | 修改源文件后 resume：退出 1、提示“源文件内容已变化”、任务状态与记录哈希不变 | 通过 |
| `test_custom_config_is_deep_merged` | 用户配置只覆盖指定键，其余默认值保留 | 通过 |

### 2.4 AI 与元数据（`test_ai_metadata.py`，全部使用本地假 HTTP / 假 Provider，无真实外网调用）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_parse_boundary_response_variants` | 纯 JSON、`json` 围栏、前后夹带说明文字、`boundaries` 字段均可解析；重复索引/越界/非整数/非对象被忽略；置信度夹到 [0,1]；空串/非 JSON/缺 books 抛 `AIProviderError` | 通过 |
| `test_provider_factory_and_availability` | provider=none/未启用→NullProvider；openai/deepseek/custom/anthropic/gemini 映射正确；无 Key 均不可用；DeepSeek 用 `DEEPSEEK_API_KEY` 时可用且默认模型/端点正确；显式 provider 参数可覆盖禁用配置 | 通过 |
| `test_http_providers_request_shapes_and_parsing` | mock `_post_json`：OpenAI 兼容 Bearer 头与 messages；DeepSeek 默认端点/模型；Custom 读取 `EBS_AI_BASE_URL`/模型；Anthropic `x-api-key`、`anthropic-version`、system 字段与 content 解析；Gemini URL 带 key、systemInstruction/contents 与 candidates 解析 | 通过 |
| `test_http_error_is_wrapped_as_provider_error` | 不可达本地端点→`AIProviderError`（Request failed/HTTP） | 通过 |
| `test_redact_secrets_and_null_provider` | 已知 Key 值被替换为 `***`；NullProvider 不可用且 `analyze_boundaries` 返回 error、不崩溃 | 通过 |
| `test_analyze_boundaries_uses_prompt_templates` | 用户提示包含请求 JSON（`"unit_count": 5`）；系统提示来自仓库模板；非法响应/Provider 异常被记录为 error 而非抛出 | 通过 |
| `test_build_request_is_bounded` | 请求含全部单元字段与候选列表，摘录长度受预算约束 | 通过 |
| `test_ai_confirmation_of_local_boundaries` | AI 对本地强边界逐一确认：ai_used=true、无需复核、multi、2 spans、含 ai-confirmed 加入，无 ai-boundary 弱候选 | 通过 |
| `test_ai_disagreement_forces_review` | AI 只确认部分边界或提出本地不支持的边界：requires_review=true、警告含“不一致” | 通过 |
| `test_ai_cannot_force_split_of_single_book_or_ambiguous_collection` | 单本/模糊合集上 AI 提议额外边界：降级为 uncertain 或需复核，AI 新边界仅为非强候选 | 通过 |
| `test_ai_failures_degrade_to_local_engine` | Provider 抛异常、返回非 JSON、启用但无 Key：spans 与本地基线一致并告警“降级/未配置”；AI 关闭时 ai_used=false | 通过 |
| `test_container_carries_no_guessed_vendor_logic` | 纯本地检测不启用 AI 即得到 2 spans | 通过 |
| `test_failed_ai_call_degrades_and_never_leaks_key` | CLI 启用 deepseek 指向 `http://127.0.0.1:9`：仍 completed、1 本交付、告警含 AI 降级；stdout/stderr/任务目录/日志/报告全部不含 API Key 明文 | 通过 |
| `test_disabled_by_default` | 默认 `online_lookup=false`：lookup/fetch_cover 不发请求 | 通过 |
| `test_openlibrary_lookup_and_fill_only_merge` | URL 含 `ISBN:<isbn>`、User-Agent；日期清洗；占位标题被填充并记 field_sources=openlibrary；已有本地标题/作者/出版社/评论不被覆盖且记录 pending_confirmation 冲突；记录 ISBN 与本地不一致时不合并 | 通过 |
| `test_googlebooks_fallback_and_isbn_guard` | Open Library 404 时回退 Google Books；跳过第一个不匹配 ISBN 的条目；字段映射正确；记录 ISBN 与查询不一致时丢弃并警告；非 13 位 ISBN 不请求 | 通过 |
| `test_cover_fetch_validates_images_and_falls_back` | Open Library 返回合法 PNG（≥2000B）→ `(bytes,'png','openlibrary_cover')`；过小图片被拒后走 Google Books 缩略图并升级为 https；cover_lookup 关闭或 ISBN 非法不请求 | 通过 |
| `test_metadata_manager_uses_enrichment_and_external_cover` | 启用补全且本地无封面：外部封面作为 external（cover_status/source 记录），本地出版信息与标签优先；关闭补全：封面保持 missing，pending 记录 external_lookup_disabled | 通过 |

## 3. 本机真实命令示例（非测试框架，产生 `output/` 中的交付示例）

| 命令 | 结果 |
|---|---|
| `python scripts/run.py env --json` | 退出 0；Calibre 5.39.1 已安装、4 个工具可用、calibre-debug Python 3.8.5 可用；所有目录可写 |
| `python scripts/run.py analyze examples/demo_collection.epub` | 退出 0；9 个单元、3 个目录条目、约 1396 词；mode=multi、置信度 0.95、3 本、3 个候选分数 5.00（toc-generic-group + copyright-page + title-page） |
| `python scripts/run.py split examples/demo_collection.epub` | 退出 0；任务 `output/2026-12-30_任务001`；3 本全部 done、验证 PASS、覆盖率 100.0%；生成 books/covers/metadata/reports/ZIP |
| `python scripts/run.py split examples/demo_collection.epub --format azw3` | 退出 0；任务 `output/2026-12-30_任务002`；3 本全部 done、验证 PASS、覆盖率 100.0%；成品为 `.azw3` |
| `python scripts/run.py validate output/2026-12-30_任务001/books` | 退出 0；3 个 EPUB 全部 PASS |

## 4. 已测 / 未测 / 环境不支持（如实声明）

### 已测（自动化 55/55 通过）

- EPUB：单本、2/5/13 本合集、单 XHTML 多书、缺失封面、缺失元数据、重复书、截断/串书/错误封面/损坏成品验证。
- TXT、HTML、PDF、AZW3、MOBI、AZW、DOCX 作为输入（2 本合集）端到端拆分为 EPUB。
- 输出格式：EPUB 直接交付；AZW3、MOBI、DOCX、TXT 经 Calibre 转换并回读验证。
- 边界安全：Part/章节不误拆、单靠后边界需确认、人工边界校验（首边界必须 0 且递增）、`--review-file`（boundaries/spans 两种格式）、`analyze --json` 单元列表。
- 失败与恢复：needs_review 退出码 2、`--format` 非法提前拒绝、损坏/空/不支持/DRM 输入、重复书隔离到 `rejected/` 且不入 ZIP、resume 复用已完成成品（哈希与 mtime 不变）、只重建缺失成品、源文件变化拒绝恢复。
- 批量：跳过不支持与哈希重复源、`--no-dedup`、`validate` 跨文件重复检出。
- 元数据与补全：不编造、来源记录、封面选择/排除合集封面/缺失保持、Open Library + Google Books 假 HTTP 测试、外部封面校验与回退。
- AI：解析、各 Provider 请求形状与响应解析（mock）、确认/不一致/不能强制拆分/失败降级、Key 不落日志/报告、默认关闭。
- 配置：深度合并、`--config`、环境变量清理后测试不受宿主影响。

### 未测（未验证，不声称完成）

- 真实 Open Library / Google Books 网络请求（当前无网络）：仅以本地假 HTTP 验证逻辑。
- 真实 OpenAI / DeepSeek / Anthropic / Gemini / 自定义网关调用：仅 mock 请求形状与不可达端点降级。
- 真实出版物（尤其复杂 EPUB3、固定版式、多语言、扫描 PDF、漫画）：未测试。
- 中文真实电子书端到端：中文正则只做了简单单元验证（`第一卷`/`第二卷` 能识别并拆分，`第一章` 不误判；但作者提示启发式可能误判），未纳入自动化用例与真实样本。
- 50/100 本以上规模与超大单文件性能、内存：未测试（13 本通过，代码无硬编码上限）。
- 交互式 `--review` 在真实 TTY 中的自动化测试（仅人工冒烟）；磁盘满、权限拒绝、只读文件系统等异常。
- Linux/macOS 平台。

### 当前环境不支持 / 限制

- **PDF 作为输出**：本机 Calibre 5.39.1 EPUB→PDF 失败（`Loading not complete after 60 seconds, aborting`）。工具按规则清理残缺文件并将该本标记为 `failed`（错误含“格式转换失败”），不生成假 PDF；自动化用例 `test_pdf_target_either_validates_or_fails_cleanly` 在本机走“干净失败”分支并通过。
- **PDF 作为输入**：仅文本层 PDF 可用（依赖 Calibre `pdftohtml` 重排）；扫描件无 OCR。
- **旧式 AZW**：只作为输入经 Calibre 归一化；不能作为输出；测试样本由 MOBI 字节复制为 `.azw`。
- **DOCX 封面回读**：Calibre DOCX 回读可能检不出封面，验证按 WARNING 如实报告（不判 FAIL、也不伪称 PASS）。
- **TXT 输出**：不保留封面/目录/图片/版式，验证给出相应 WARNING。
- **DRM 文件**：拒绝处理（`DRM_PROTECTED`），不尝试移除。

### 环境偏差说明

- 系统信息显示 Python 可执行文件来自 `…\python\versions\3.13.12\python.exe`，实际 `python_version` 报告为 `3.13.14`；以 `env --json` 实际输出为准。
- 工程 `cache/tmp/` 中可能残留开发期冒烟测试的工作副本（沙箱对单次批量删除 >50 项有限制，未强行清理），不影响功能与测试；可手动删除。

---

## 5. v0.2.0 测试结果与新增用例

### 5.1 全量结果

- 命令：`python -m unittest discover -s tests -p "test_*.py"`
- 结果：**Ran 62 tests in 96.026s — OK**（62/62 通过，0 失败，0 错误，0 跳过）
- 用例分布：`test_cli_epub.py` 8、`test_validation_safety.py` 15、`test_formats_and_batch.py` 14、`test_ai_metadata.py` 18、`test_v020_requirements.py` 6、`test_image_only_comics.py` 1（合计 62）。
- 说明：上文第 2 节中 v0.1.0 时期关于 `books/` 子目录与 `ZIP/全部电子书.zip` 的断言，在 v0.2.0 已改为“成品直接输出到 `output/`、不再生成 ZIP、结束时询问是否删除工作文件”；对应断言已在原测试模块中同步更新。

### 5.2 新增用例（`tests/test_v020_requirements.py`，6 个）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_split_comics_drop_collection_cover_and_metadata` | 图片页为主的漫画式合集拆分：合集封面页/封面图片不进入任何单本；单本不继承合集书名/作者/出版社/ISBN/简介等元数据（仅语言可共享）；各单本封面独立 | 通过 |
| `test_materialize_strips_collection_cover_even_inside_span` | 合集封面页即使落在某本书的 span 内，物化时也被跳过；单本内容中指向合集封面的图片引用被移除，合集封面资源不写入单本 EPUB | 通过 |
| `test_yes_answer_deletes_work_files_and_keeps_output_ebooks` | 结束时回答 `y`：删除工作目录、全局报告副本与日志；`output/` 中的电子书成品保留 | 通过 |
| `test_no_answer_keeps_work_files_but_books_still_in_output` | 回答 `n`/回车：保留工作文件；电子书成品仍直接位于 `output/` | 通过 |
| `test_cleanup_flag_with_json_keeps_stdout_pure_and_removes_work` | `--cleanup --json`：stdout 为纯 JSON（无交互提示混入），工作文件被清理，成品保留 | 通过 |
| `test_keep_work_flag_skips_prompt` | `--keep-work`：跳过清理询问，工作文件保留 | 通过 |

### 5.3 新增用例（`tests/test_image_only_comics.py`，1 个）

| 用例 | 断言要点 | 结果 |
|---|---|---|
| `test_prefixed_chinese_volume_series_splits_without_collection_leaks` | 纯图片、0 词正文、带前缀中文卷册目录（`… 卷1`–`卷N`）的合集：按顶层卷册系列拆分为 N 本；每本以图片页判定正文存在并通过验证；重复检测按图片字节集合签名不误报；无合集封面/元数据泄漏 | 通过 |

### 5.4 真实样本验证（非自动化套件）

- 样本：《名侦探柯南（第1部：卷1-卷8）》AZW3（真实版权文件，未纳入仓库）。
- 结果：8 卷全部拆分交付到 `output/`，各自独立封面，无合集封面或合集元数据泄漏；交互式清理询问正常。
- 已知：纯图片卷无文字层，`authors/publisher/date/isbn` 按“不编造”原则留空并标记 WARNING。
