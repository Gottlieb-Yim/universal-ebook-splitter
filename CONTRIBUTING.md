# 参与贡献（Contributing）

感谢你愿意改进 Universal Ebook Splitter。开始之前请先阅读 [`README.md`](README.md) 与 [`AGENTS.md`](AGENTS.md)（项目规则与安全约定，对人和 AI Agent 同样适用）。

## 开发环境

- Python 3.9+，**仅使用标准库**，不新增第三方依赖。
- 非 EPUB 格式转换需要本机 [Calibre](https://calibre-ebook.com/)（`ebook-convert`、`ebook-meta`、`calibre-debug`、`calibredb` 在 PATH 中，或设置 `CALIBRE_PATH`）。
- 环境自检：`python scripts/run.py env`。

## 运行测试

```bash
python -m unittest discover -s tests -p "test_*.py" -v
# 或按模块
python -m unittest tests.test_cli_epub -v
python -m unittest tests.test_validation_safety -v
python -m unittest tests.test_formats_and_batch -v
python -m unittest tests.test_ai_metadata -v
```

- 测试使用系统临时目录，不会污染工程目录；合成样本由 `tests/helpers.py` 生成，不下载版权内容。
- 修改代码后必须运行受影响模块的测试，并在 PR 中如实说明测试结果。

## 提交约定

- 分支模型：从 `main` 切出功能分支，PR 面向 `main`。
- 提交信息建议使用约定式提交（`feat:`、`fix:`、`docs:`、`test:`、`refactor:` 等）。
- 代码约定：面向用户的日志与报告用简体中文，代码标识符与注释用英文；保持模块分层（`core/` 公共基础、`engines/` 格式与识别引擎、`ai/` 可插拔 Provider、`scripts/run.py` CLI 薄层）。
- 新增格式 / AI Provider 的步骤见 `AGENTS.md` 第 4 节。

## 不要提交的内容

- 任何 API Key、Token、`.env` 文件或含密钥的日志（Key 只从环境变量读取）。
- 真实电子书、用户数据、`output/`、`cache/`、`logs/`、`reports/` 中的运行产物（已在 `.gitignore` 中忽略）。
- 本机绝对路径（文档与测试中请使用相对路径或占位符）。

## 报告问题

提交 Issue 时请说明：操作系统与 Python / Calibre 版本、复现命令、期望结果与实际结果、相关日志或 `report.md` 片段（请先确认其中不含个人路径或密钥）。
