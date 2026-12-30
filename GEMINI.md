# GEMINI.md — Google Antigravity / Gemini 系 Agent 兼容说明

本文件只说明在 Google Antigravity 或 Gemini 系编码 Agent 中调用本工程的入口与兼容事项；核心规范见 `AGENTS.md`，完整用法见 `README.md`。本工程不依赖 Gemini 或 Antigravity 运行。

## 调用方式

1. 打开仓库根目录作为工作区，阅读 `AGENTS.md`。
2. 终端执行：
   - `python scripts/run.py env`
   - `python scripts/run.py analyze <文件>`
   - `python scripts/run.py split <文件> [--format azw3]`
   - `python scripts/run.py validate <目录>`
3. 如需将 Gemini 用作可选 AI 审核后端：
   - 设置 `EBS_AI_PROVIDER=gemini`、`GEMINI_API_KEY=<Key>`（或 `GOOGLE_API_KEY` / `EBS_AI_API_KEY`）。
   - 默认模型 `gemini-1.5-flash`，端点 `https://generativelanguage.googleapis.com/v1beta`；可用 `EBS_AI_MODEL` / `EBS_AI_BASE_URL` 覆盖。
   - 加 `--ai`；未启用时不会发起任何 Gemini 请求。

## 兼容注意事项

- 统一 CLI 与 `unittest` 是唯一入口；不要依赖平台专有 hook 或云端文档服务。
- 所有 AI 调用都通过 `ai/base.py` 的 `AIProvider` 接口；Gemini 的 Key 出现在 URL 查询参数中，不会写入本工程日志（日志仅记录脱敏后的错误信息）。
- 没有网络或 Key 时 AI 自动降级到本地规则引擎；不要因此把任务标记为失败。
- 非交互环境用 `--review-file` 提供人工边界；不得编造边界或元数据。
