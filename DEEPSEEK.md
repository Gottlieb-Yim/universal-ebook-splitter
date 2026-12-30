# DEEPSEEK.md — DeepSeek Harness / DeepSeek 系 Agent 兼容说明

本文件只说明在 DeepSeek Harness（或使用 DeepSeek 模型的终端 Agent）中调用本工程的兼容事项；核心规范见 `AGENTS.md`，完整用法见 `README.md`。本工程不依赖 DeepSeek 才能运行。

## 调用方式

1. 打开仓库根目录作为工作目录。
2. 确认环境：`python scripts/run.py env`。
3. 使用统一 CLI（与平台无关）：
   - `python scripts/run.py analyze <文件>`
   - `python scripts/run.py split <文件> [--format azw3]`
   - `python scripts/run.py batch <目录>`
   - `python scripts/run.py validate <产物目录>`
   - `python scripts/run.py resume <任务目录>`
4. 需要 AI 语义审核时（可选）：
   - `EBS_AI_PROVIDER=deepseek`、`DEEPSEEK_API_KEY=<Key>`（或 `EBS_AI_API_KEY`）
   - 运行 `python scripts/run.py split <文件> --ai`；默认模型 `deepseek-chat`，端点 `https://api.deepseek.com/v1`（可用 `EBS_AI_MODEL` / `EBS_AI_BASE_URL` 覆盖）。

## 兼容注意事项

- 核心逻辑用 Python 标准库，不 import DeepSeek SDK；AI 只是 `AIProvider` 的一个实现。
- AI 输出必须是 JSON 边界建议；解析失败、超时或未配置 Key 时自动降级到本地规则引擎，不影响拆分。
- 不要向仓库提交任何 Key；Key 只从环境变量读取，日志会对已知 Key 脱敏。
- 在没有 `--ai` 或配置未启用时，本工程不会向 DeepSeek 发起任何请求。
- 若运行环境不能联网或没有 Key，跳过 AI 审核即可，全部功能仍可离线使用（Calibre 格式转换除外）。
