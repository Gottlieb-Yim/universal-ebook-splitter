# 架构说明（ARCHITECTURE）

## 1. 设计目标

1. **任何数量**：不预设合集书本数量，由证据驱动识别与拆分；超过 99 本时文件名序号自动扩展为 3 位及以上。
2. **跨 AI 平台**：核心是纯 Python 标准库 + CLI；模型能力只是 `AIProvider` 接口的可选插件。
3. **保守拆分**：宁可停下来请求人工确认，也不擅自切错。
4. **不编造、可溯源**：元数据逐字段记录来源，缺失就留空；封面缺失就保持缺失。
5. **可恢复、可审计**：任务目录即状态；`task.json` 记录方案、逐本检查点、输出哈希与验证摘要；失败保留日志与报告。

## 2. 数据流

```
输入文件 (epub/txt/azw3/mobi/azw/pdf/docx/html)
   │  engines/normalizer.py
   │    EPUB ─ 直接使用
   │    TXT  ─ 纯标准库确定性转换为工作用 EPUB
   │    其它 ─ Calibre ebook-convert → 工作用 EPUB（记录 limitations）
   ▼
工作用 EPUB（.work/normalize/…）
   │  engines/epub.py::EpubEngine.load
   │    spine → Unit；大文档按 h1/h2 切块（含被“劫持”到单 XHTML 的多书）、
   │    识别目录(NAV/NCX)、封面、图片引用、标题/ids；PDF 平铺输出提升标题
   ▼
SourceDocument { units, toc, metadata, cover, limitations }
   │  engines/detector.py::BookDetector.detect（第 1–3、5 层）
   │  ai/service.py::review_boundaries_with_ai（可选第 4 层）
   ▼
DetectionResult { mode, confidence, requires_review, candidates, spans, reasons, warnings }
   │  需要确认且无人工回调 → status=needs_review（退出码 2，不拆分）
   │  需要确认且有 --review-file / --review → apply_manual_review
   ▼
plan { spans, source: auto|ai_cross_checked|manual }
   │  core/metadata.py + core/enrichment.py（逐本）
   ▼
BookMetadata + cover_bytes + cover_status + warnings
   │  engines/epub.py::materialize_book（只读源包，按 span 抽取 docs + resources + toc）
   ▼
每本“原始 EPUB”（.work/split/*_raw.epub）
   │  core/converter.py::produce_output（epub 复制；其它经 Calibre；失败清理并标记该本 failed）
   ▼
交付候选成品（直接写入 output/）
   │  core/validator.py::validate_book（EPUB 直接解析；非 EPUB 经 ebook-meta + 回读 EPUB）
   ▼
PASS/WARNING → 交付到 output/；FAIL → 移入 rejected/ 不作为成品
   │  core/report.py（报告与全局副本；不再生成 ZIP）
   ▼
output/*.epub + output/YYYY-MM-DD_任务NNN/{covers,metadata,reports,task.json}（结束时询问是否删除工作文件）
```

## 3. 关键对象（`core/models.py`）

- `Unit`：内容单元（href、文本、word_count、headings、ids、image_refs、toc_labels、可选 content_bytes/synthetic_html/is_original_whole）。
- `SourceDocument`：单元列表、扁平 TOC、源元数据、封面字节、限制说明、归一化方式、`hijacked_units`、内部 `_epub` 句柄。
- `BoundaryCandidate`：`unit_index`、`score`、`strong`、`signals`、`evidence`、`title_hint`、`author_hint`、`confidence`、`source`。
- `BookSpan`：`index/start_unit/end_unit/title_hint/author_hint/confidence/evidence`。
- `DetectionResult`：`mode(single|multi|uncertain)`、`confidence`、`requires_review`、`candidates`、`spans`、`preamble_units`、`reasons`、`warnings`、`ai_used`、`ai_provider`。
- `BookMetadata`：全部书目字段 + `field_sources`、`missing_fields`、`pending_confirmation`、`cover_status`、`cover_source`、`cover_bytes_path`、`cover_ext`。
- `ValidationReport` / `ValidationCheck`：`checks[{name,status,detail}]`、`stats`、`overall`、可 `to_dict/from_dict`。
- `BookPlan`：检查点（`span`、`metadata`、`status`、`error`、`output_filename`、`output_format`、`raw_epub`、`output_hash`、`validation`、`warnings`）。

## 4. 边界评分（`engines/detector.py`）

`SIGNAL_WEIGHTS`：`book-marker=4.0`、`toc-book-group=3.5`、`toc-book-entry=3.25`、`copyright-page=3.0`、`ai-boundary=2.25`、`toc-generic-group=2.0`、`toc-part-group=1.75`、`part-marker=1.5`、`chapter-reset=1.25`、`title-page=1.0`、`ai-confirmed=0`（确认性加分另行处理）。

`STRONG_SIGNALS = {book-marker, copyright-page, toc-book-group, toc-book-entry}`。

`BoundaryCandidate.strong` 仅在存在强信号时为真；`part-marker` / `chapter-reset` / `ai-boundary` 只能提高可信度或提示，不足以单独产生边界。`finalize()` 是唯一产出 `spans` 的地方，保证决策口径统一。

纯图片合集（漫画/绘本）补充：顶层目录标签含共享前缀的编号卷册（`卷N`、`第N卷`、`Vol. N` 等，至少 2 个不同序号）时按 `toc-book-group`/`toc-book-entry` 强信号处理；最小长度门槛允许“词数 ≥ `min_words_per_book` 或 图片页数 ≥ `min_image_pages_per_book`”；图片页边界不吸收前一个零词图片页（避免把上一卷末页并入下一卷）。验证阶段纯图片书按图片页判定正文存在，重复检测退回正文图片字节集合签名。

## 5. 内容指纹（`core/utils.py::shingles`）

- 先 `compact_text`（小写，仅保留 ASCII 字母数字与 CJK 字符）去除标点与空白差异。
- 采用**内容定义锚点**：窗口 `c[i:i+size]` 的 CRC32 哈希能被 `step` 整除时取样。相同正文片段无论出现在什么偏移位置都会取到同一组 shingle，因此书名页长度不同、前文插入页眉、拼接另一本书等情况不会破坏覆盖率/重复度/串书计算。
- 用途：覆盖率（`coverage`）、重复书籍（同一 size/step 的 Jaccard ≥ `duplicate_jaccard`）、串书检测（更长窗口 `max(16, 2*size)` 且扣除与本书期望内容重叠的“残差”后计算外来内容占比 > 20%）。

## 6. 任务与恢复（`core/tasks.py`、`core/pipeline.py`）

- 任务目录原子递增创建（`YYYY-MM-DD_任务NNN`），`task.json` 字段含 `task_id/status/source/options/deliverables_dir/work_dir/normalization/limitations/analysis/review/plan/items/warnings/report/error`。
- `resume` 校验源 SHA-256；`plan` 已保存则复用；逐本检查：`status ∈ {done, warning}` 且文件存在、`output_hash` 匹配、目标格式一致 → 复用；否则只重做该本（先删除旧输出，失败品放 `rejected/`）。
- 最终状态按交付/失败集合计算；不再生成 ZIP；结束后询问是否删除任务工作目录、报告副本与日志（保留 output/ 中的电子书）。

## 7. 扩展点

| 扩展 | 位置 |
|---|---|
| 新输入格式 | `engines/normalizer.py`：`SUPPORTED_INPUTS`、`LIMITATIONS`、`DEFAULT_NORMALIZATION`、`normalize_source`；`config/default.json formats.*` |
| 新输出格式 | `core/converter.py`：`CONVERTIBLE_TARGETS`、`choose_target_format`、`conversion_warnings`；`core/validator.py::_load_any` 的回读路径（若 Calibre 可读则自动支持） |
| 新检测信号 | `engines/detector.py`：`SIGNAL_WEIGHTS` / `STRONG_SIGNALS` / 候选生成；在 `finalize` 中保持保守门槛 |
| 新 AI Provider | `ai/providers.py`：子类实现 `complete()`，注册 `create_provider` 与 `KEY_ENV`；`ai/prompts/` 可放专用提示词 |
| 新外部书目源 | `core/enrichment.py`：`_openlibrary` / `_googlebooks` 模式新增方法，在 `lookup` 顺序调用并保持 ISBN 校验与“只填写不覆盖” |
| 新验证项 | `core/validator.py::validate_book`（`ValidationReport.add`）；同步 `core/report.py` 展示与测试 |
