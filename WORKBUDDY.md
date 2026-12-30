# WORKBUDDY.md — WorkBuddy 兼容说明

本文件只说明在 WorkBuddy 中使用本工程的入口；核心规范见同目录 `AGENTS.md`，完整用法见 `README.md`。

## 适用方式

- WorkBuddy 可直接在对话中理解任务，用终端工具（Bash）在工程根目录执行统一 CLI：
  - `python scripts/run.py analyze <文件>`（只读）
  - `python scripts/run.py split <文件> --format azw3`
  - `python scripts/run.py batch <目录>`
  - `python scripts/run.py validate <产物目录>`
  - `python scripts/run.py resume <任务目录>`
- 在对话里说“分析这个合集/帮我拆分/检查结果”即可；Agent 应先运行 `analyze`，把识别结论、置信度与需确认项告诉用户，再按 `AGENTS.md` 的规则执行 `split`。

## 说明

- 本工程不依赖 WorkBuddy 专有 API；WorkBuddy 不是必需运行环境，只是可选的操作入口。
- 项目级指令文件为 `AGENTS.md`（通用规则）与本文件（平台入口），二者冲突时以 `AGENTS.md` 的安全与数据规则为准。
- 需要人工确认边界时，让 WorkBuddy 生成 `review.json`（格式见 README §3），使用 `--review-file`；不要依赖非交互环境下的 `--review`。
- 运行环境需具备 Python 3.9+（仅标准库），非 EPUB 格式转换另需本机 Calibre（部分环境的 PDF 输出可能受限，见 README §14）。
- 可选 AI 审核通过环境变量提供 Key（如 `EBS_AI_PROVIDER=deepseek`、`DEEPSEEK_API_KEY=...`），不要把 Key 写进对话或文件。
