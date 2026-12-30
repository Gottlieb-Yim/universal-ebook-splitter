# AGENTS.md — Universal Ebook Splitter 通用 Agent 规范

本文件对任何 AI Agent 平台（WorkBuddy、Codex、Claude、Gemini、DeepSeek、豆包等）通用。
平台专属说明见同目录的 `WORKBUDDY.md`、`CODEX.md`、`CLAUDE.md`、`GEMINI.md`、`DEEPSEEK.md`、`DOUBAO.md`，它们只描述入口差异，不覆盖本文件规则。

## 1. 先做什么

1. 阅读 `README.md`（命令、配置、限制）与相关源码后再动手；不要凭猜测调用参数。
2. 检查环境：`python scripts/run.py env`（或 `env --json`）。需要 Python 3.9+；非 EPUB 处理需要本机 Calibre。
3. 运行测试确认基线：`python -m unittest discover -s tests -p "test_*.py"`（约 80 秒，首次跑多格式用例需要 Calibre）。

## 2. 执行任务的默认流程

- 分析：`python scripts/run.py analyze <输入> [--json]` —— 只读，不改输入，不创建任务目录。
- 拆分：`python scripts/run.py split <输入> [--format epub|azw3|mobi|docx|txt|pdf]`。
- 批量：`python scripts/run.py batch <目录或文件> [--recursive] [--no-dedup]`。
- 复检：`python scripts/run.py validate <文件或目录>`。
- 恢复：`python scripts/run.py resume <output/YYYY-MM-DD_任务NNN> [--review-file <JSON>]`。
- 退出码：`0` 成功（含警告）；`2` 需要人工确认；`1` 失败/部分失败/参数错误。
- 遇到 `needs_review`（退出码 2）：向用户展示 `report.md` 中的原因与 `analyze --json` 的单元列表，取得用户确认后写入 `review.json` 并用 `--review-file` 重新运行或 `resume`。**不要自行编造边界并声称已自动拆分。**

## 3. 硬性规则

- **不修改、不移动、不删除用户输入文件**；拆分后的电子书直接输出到 `output/`（重名自动加后缀，不覆盖），工作过程文件放在 `output/YYYY-MM-DD_任务NNN/`，结束后询问是否删除工作文件。
- **不生成 ZIP 打包**：拆分结果只保留电子书成品，不创建 `全部电子书.zip`。
- **不编造元数据**：缺失字段保持为空并出现在 `missing_fields`；不要用推测值填充标题/作者/出版社/ISBN/日期/封面。
- **不把合集元数据或合集封面当作单本书的元数据/封面**。
- **不绕过 DRM**；遇到 `DRM_PROTECTED` 停止并告知用户。
- **不上传书籍内容**；`--online` 仅发送 ISBN 且需用户同意；AI 审核仅在用户要求时用 `--ai` 或配置开启。
- **不把 API Key 写入任何文件、命令输出、报告或提交**；只通过环境变量传入（见 README §11）。
- **AI 不能强制拆分**：不要绕过检测器阈值手动把 `requires_review=false` 强改；需要人工边界时走 `--review-file`。
- **修改后必须测试**：至少运行受影响模块的 unittest；不得把未运行的测试或未验证的功能报告为“已完成”。
- 报告中如实区分：已实现且已测 / 已实现但未测 / 环境不支持 / 未实现。

## 4. 修改代码时的约定

- 仅使用 Python 标准库（环境无 pip 网络）；不要新增第三方依赖。
- 保持模块分层：`core/` 公共基础、`engines/` 格式与识别引擎、`ai/` 可插拔 Provider、`scripts/run.py` CLI 薄层。
- 新增输入/输出格式：扩展 `engines/normalizer.py`（`SUPPORTED_INPUTS`、`LIMITATIONS`、`normalize_source`）与 `core/converter.py`（`CONVERTIBLE_TARGETS`、`choose_target_format`、`conversion_warnings`），同步更新 `config/default.json`、README 的限制表与测试。
- 新增 AI Provider：实现 `ai/base.py` 的 `AIProvider.complete()`，在 `ai/providers.py` 的 `create_provider()` 与 `KEY_ENV` 注册，补 mock 测试；核心逻辑不得 import 厂商 SDK。
- 文本处理不要假设字符偏移/固定步长可跨编辑对齐；内容指纹使用 `core/utils.shingles`（锚点采样）。
- 测试用 `tests/testutil.Workspace` 创建隔离工作区；不要写死任何本机绝对路径；测试样本由 `tests/helpers.py` 合成，不下载版权书。
- 面向用户的日志与报告用简体中文；代码标识符与注释用英文。

## 5. 安全操作

- 不执行 `rm -rf`、`del /S` 等批量删除；不修改 `output/` 中已有成品或未确认删除的任务（恢复用 `resume`）；只有用户明确回答删除工作文件（或指定 `--cleanup`）时才清理任务工作目录、报告副本与日志，绝不删除 `output/` 中的电子书。
- 清理临时缓存仅限 `cache/tmp` 下本工具生成的内容，且先确认路径。
- 发现输入损坏、格式不支持、DRM、Calibre 不可用：直接报告错误码与原因，不要伪造成功或扩展名。

## 6. 完成定义

一次任务只有在以下条件都满足时才算完成：
1. 命令退出码与任务状态符合预期；
2. `report.json/report.md` 已生成且结论与实际产物一致；
3. 交付电子书位于 `output/` 文件夹（`output_filename` 对应文件存在），工作文件位于 `output/YYYY-MM-DD_任务NNN/` 且已询问用户是否删除；
4. 任何失败/警告/需确认项都已如实汇报给用户。
