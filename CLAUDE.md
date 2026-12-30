# CLAUDE.md — Claude Agent / Claude Code 兼容说明

本文件只说明在 Claude Agent（Claude Code 等）中调用本工程的入口与兼容事项；核心规范见同目录 `AGENTS.md`，完整用法见 `README.md`。本工程不依赖 Claude 才能运行。

## 调用方式

1. 在仓库根目录打开 Claude Code / Claude Agent 会话，先读 `AGENTS.md`。
2. 使用 Bash 工具在工程根目录运行统一 CLI：
   - `python scripts/run.py env`
   - `python scripts/run.py analyze <文件> --json`
   - `python scripts/run.py split <文件> [--format azw3]`
   - `python scripts/run.py batch <目录>`
   - `python scripts/run.py validate <任务目录>/books`
   - `python scripts/run.py resume <任务目录> [--review-file review.json]`
3. 修改代码后运行：`python -m unittest discover -s tests -p "test_*.py"`（约 80 秒，需要 Calibre 的用例在无 Calibre 时自动跳过）。
4. 如需用 Claude 作为可选 AI 审核后端（注意：这是本工程的 `anthropic` Provider，与当前操作你的 Claude Agent 会话无关）：
   - `EBS_AI_PROVIDER=anthropic` 或 `claude`，设置 `ANTHROPIC_API_KEY`（或 `EBS_AI_API_KEY`）。
   - 默认模型 `claude-3-5-sonnet-latest`，可用 `EBS_AI_MODEL` 覆盖；加 `--ai` 才会调用。

## 兼容注意事项

- 不要把 Key 写入 `CLAUDE.md`、配置或提交历史；Key 仅从环境变量读取，日志会脱敏。
- 非交互会话无法进行 `--review` 终端交互，请使用 `--review-file`；边界值必须来自用户确认。
- 遵守 `AGENTS.md` 的数据安全规则：不改输入、不覆盖旧任务、不编造元数据、不绕 DRM、不把未测项报告为完成。
- 若沙箱对临时目录或回收站有限制，测试工作区在系统临时目录，任务输出只写入配置指定的 `output/`。
