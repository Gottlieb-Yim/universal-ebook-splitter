# DOUBAO.md — 豆包工作（Doubao）兼容说明

本文件只说明在豆包工作 / 豆包系 Agent 中调用本工程的入口与兼容事项；核心规范见 `AGENTS.md`，完整用法见 `README.md`。本工程不依赖豆包运行。

## 调用方式

1. 将仓库根目录加入工作区，确认拥有终端/命令执行能力。
2. 执行环境检查与只读分析：
   - `python scripts/run.py env`
   - `python scripts/run.py analyze <电子书路径> --json`
3. 按 `AGENTS.md` 的默认流程执行 `split` / `batch` / `validate` / `resume`。
4. 如需把豆包（或火山方舟等 OpenAI 兼容网关）作为 AI 审核后端：
   - 设置 `EBS_AI_PROVIDER=custom`、`EBS_AI_BASE_URL=<网关 /v1 地址>`、`EBS_AI_MODEL=<模型名>`、`EBS_AI_API_KEY=<Key>`（或在 `--config` 文件中设置 `ai.provider/base_url/model`，Key 仍只放环境变量）。
   - 运行时加 `--ai`。默认关闭，不会自动调用。

## 兼容注意事项

- 仅使用标准库 CLI，不依赖豆包专有接口或文件格式。
- 非交互环境中无法使用 `--review` 交互输入，请让 Agent 依据 `analyze --json` 的 `units` 生成 `review.json`，再 `--review-file` 确认；确认内容必须来自用户。
- 不要把 API Key 或书籍内容发送到未经用户同意的外部服务；`--online` 仅发送 ISBN。
- 若终端编码异常（中文乱码），设置 `PYTHONIOENCODING=utf-8` 或使用 `python -X utf8 scripts/run.py ...`。
