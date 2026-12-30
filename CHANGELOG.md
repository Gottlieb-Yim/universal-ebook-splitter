# 变更记录（Changelog）

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 格式，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [0.2.0] - 2026-12-30

### 修复

- 修复漫画等以图片页为主的合集拆分后，合集封面页/合集封面图片被并入某一本单书的问题：识别合集级封面页并在拆分物化时跳过；单本内容中指向合集封面的图片引用一并移除，合集封面资源不再写入单本 EPUB。
- 多本合集拆分时严格隔离合集元数据（书名、作者、出版社、日期、简介、主题、版权、标识符、系列、封面），仅共享语言字段。
- 支持纯图片漫画合集按顶层目录卷册系列拆分：识别 `名侦探柯南 卷1`–`卷8` 等带系列名前缀的卷册条目（同一前缀至少 2 个不同序号）；纯图片书按图片页数判断最小长度，验证阶段按图片页判定正文存在并用图片字节集合签名做重复检测，修复 0 词图片书被判“正文过短/重复”而无法交付的问题。

### 变更

- 拆分后的电子书直接输出到 `output/` 文件夹（重名自动追加后缀，不覆盖已有文件）；`covers/`、`metadata/`、`reports/`、`task.json` 等工作过程文件仍放在 `output/YYYY-MM-DD_任务NNN/`。
- 拆分结束后列出工作过程文件并询问是否删除（`y/N`）；`--cleanup` 可直接清理工作文件，`--keep-work` 可跳过询问保留，`--json` 模式不交互。清理只删除工作目录、报告副本与日志，保留 `output/` 中的电子书。
- 删除拆分后生成 ZIP 压缩包的全部代码、配置项、报告章节与 CLI 输出。
- 新增漫画式合集封面/元数据隔离、输出目录与清理询问测试；新增纯图片卷册合集（中文卷册 TOC、0 词正文）拆分回归测试。

## [0.1.0] - 2026-12-30

### 新增

- 统一 CLI（`python scripts/run.py`）：`env`、`analyze`、`split`、`batch`、`validate`、`resume` 六个命令。
- 合集识别引擎：文件结构层、目录章节层、正文语义层、可选 AI 辅助层、交叉验证层五层机制，保守决策并在不确定时要求人工确认（`--review` / `--review-file`）。
- 输入格式归一化：EPUB 原生解析，AZW3 / MOBI / AZW / PDF / DOCX / HTML 经 Calibre 归一化，TXT 纯标准库原生转换；检测到 DRM 时拒绝处理，不绕过。
- 逐本元数据与封面构建：字段来源可追溯（`field_sources`）、不编造缺失字段、合集元数据不冒充单本元数据。
- 可选外部书目补全（Open Library / Google Books，仅发送 ISBN，默认关闭）与可选 AI 语义审核（OpenAI / DeepSeek / Anthropic / Gemini / OpenAI 兼容网关，默认关闭，失败自动降级）。
- 输出格式转换（EPUB / AZW3 / MOBI / DOCX / TXT / PDF）、逐本质量验证（结构、内容覆盖率、目录、封面、元数据、重复与串书检测）、任务报告与 ZIP 打包。
- 任务目录与断点恢复（`resume`）、批量处理（`batch`）、无源独立复检（`validate`）。
- 纯 Python 标准库实现（Python 3.9+），仅非 EPUB 格式转换需要本机 Calibre；跨 AI Agent 平台说明（`AGENTS.md` 及各平台入口文件）。
- 自动化测试：55 个 `unittest` 用例，覆盖 CLI、格式转换、验证安全与 AI/元数据（合成样本，无版权内容）。

### 已知限制

- PDF 输出依赖本机 Calibre，在部分环境（如 Calibre 5.39.1 + Qt/pdftohtml）可能失败并给出 `partial` / 退出码 1，不会伪造成功。
- 真实在线书目查询与真实 AI API 调用仅通过 mock 验证，未做联网实测；仅支持带文本层的 PDF（不支持扫描件 OCR）。
- 详细限制见 `README.md` 第 14 节与 `docs/TEST_REPORT.md`。
