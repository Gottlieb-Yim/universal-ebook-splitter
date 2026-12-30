# CODEX.md — OpenAI Codex 兼容说明

本文件只说明在 OpenAI Codex（云端/CLI 编码 Agent）中运行本工程的入口与兼容事项；核心规范见 `AGENTS.md`（Codex 会自动读取仓库根目录的 AGENTS.md），完整用法见 `README.md`。本工程不依赖 Codex 或 OpenAI 才能运行。

## 调用方式

1. 在仓库根目录启动 Codex 会话，先读 `AGENTS.md`。
2. 运行 `python scripts/run.py env` 确认 Python/Calibre。
3. 使用统一 CLI：
   - `python scripts/run.py analyze <文件> --json`
   - `python scripts/run.py split <文件> --format epub|azw3|mobi|docx|txt|pdf`
   - `python -m unittest discover -s tests -p "test_*.py"`（修改代码后必跑）
4. 可选 AI 审核：如果希望用 OpenAI 作为模型后端，设置 `EBS_AI_PROVIDER=openai`、`OPENAI_API_KEY=<Key>`（或 `EBS_AI_API_KEY`），运行 `split ... --ai`；模型默认 `gpt-4o-mini`，可用 `EBS_AI_MODEL` / `EBS_AI_BASE_URL` 覆盖。

## 兼容注意事项

- 沙箱化 Codex 环境若禁止联网，本工程除 Calibre 格式转换外的核心流程仍可完全离线运行；测试不需要网络。
- 若 Codex 环境无 Calibre，`analyze/split` 仅能处理 EPUB 与 TXT 输入（默认输出 EPUB）；多格式用例会自动 skip 或报明确错误，不要伪造结果。
- 非交互环境使用 `--review-file` 而不是 `--review`。
- 不得在仓库中写入 Key；`EBS_AI_API_KEY` 等环境变量由执行环境注入。
- 若 Codex 沙箱限制删除系统临时目录，测试工作区位于 `%TEMP%/universal_ebook_splitter_tests`，清理失败不影响测试结论。
