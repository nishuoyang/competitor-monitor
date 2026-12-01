# 本地模型切换与全链路修复 · 更新报告

生成时间：2026-11-28
范围：将 LLM 从 DeepSeek 云端切换为本地 Ollama，并完成由此触发的全链路审查与修复。

---

## 一、结论摘要

- **目标达成**：项目已改用本地 Ollama（`qwen3.5:4b-32k`）运行，端到端巡检、工具调用、HITL、通知、报告全链路验证通过。
- **审查闭环**：对 9 个环节做了全链路检查，发现的 1 项 P0、3 项 P1、3 项 P2 及 1 项偶发缺陷全部修复。
- **测试基线**：484 → 489 → **492 passed，8 deselected**（中间两次因新增测试同步）。
- **改动规模**：18 个文件，365 行新增、29 行删除。
- **本地服务**：`cuda_v12` 后端已通过用户级环境变量持久化，开机自启脚本原有，重启后自动生效。

---

## 二、变更总览

| 类别 | 问题 | 处理 | 状态 |
| --- | --- | --- | --- |
| 配置 | LLM 从 DeepSeek 切本地 Ollama | 改 `.env`，原配置备份 | ✅ |
| P0 | `.env.backup-deepseek` 含真实密钥会被 git 跟踪 | `.gitignore` 加 `.env.backup-*` | ✅ |
| P1 | LLM 调用无超时/重试，本地卡死可占线程 30 分钟 | 新增 `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | ✅ |
| P1 | Ollama 默认 `cuda_v13` 后端不兼容，重启即失效 | 用户级环境变量 `OLLAMA_LLM_LIBRARY=cuda_v12` | ✅ |
| P1 | thinking 模型把 1024 token 全耗在 reasoning，解释为空 | `EXPLAIN_REASONING_EFFORT=none` | ✅ |
| P2 | `_untrusted` 标记只写不读 | 系统提示词加第 9 条规则 + 2 个测试 | ✅ |
| P2 | token "成本"指标语义失真 | docstring 改为中性"用量" + 重生成 OpenAPI 快照 | ✅ |
| P2 | 缺本地服务异常 / 解释质量测试 | 新增 5 个测试 | ✅ |
| 偶发 | 本地 4b 模型把 function_call 当纯文本返回 | ReAct 循环加严格解析与恢复上限 | ✅ |

---

## 三、逐项说明

### 3.1 本地模型切换

运行时配置（`.env`）：

```
OPENAI_API_KEY=ollama                       # 占位，代码要求非空
OPENAI_BASE_URL=http://127.0.0.1:11434/v1  # Ollama 的 OpenAI 兼容端点
OPENAI_MODEL=qwen3.5:4b-32k                 # 本机已装，支持工具调用
EXPLAIN_REASONING_EFFORT=none               # 关闭解释节点的思考模式
```

只改 `.env`，未改 `config.py` 默认值——项目有测试锁定 `.env.example` 与默认值一致。原 DeepSeek 配置备份在 `.env.backup-deepseek`，已加入 `.gitignore`。

**模型选择约束**：系统提示词（约 1385 tokens）+ 19 个工具 schema（约 4196 tokens）固定开销约 5581 tokens/轮。普通 4096 窗口模型（如 `qwen2.5-cs:3b`）会报 `exceeds the available context size`，因此必须选带 `-32k` 后缀的模型。32k 窗口留出约 27k 给 15 步 ReAct 对话，实测够用。

### 3.2 P0 · 密钥泄露（已修复）

备份文件 `.env.backup-deepseek` 含真实 DeepSeek API key，而 `.gitignore` 原只忽略 `.env` 和 `.env.local`。`git check-ignore` 确认备份会被跟踪。**已在 `.gitignore` 增加 `.env.backup-*`**，现确认被忽略。

> 安全提示：该备份中的 key 是明文。若历史上曾有类似文件被提交，建议在 DeepSeek 控制台轮换密钥。

### 3.3 P1 · LLM 超时与重试

问题：`Agent.__init__` 直接用 SDK 默认值——`connect=5s / read=600s / max_retries=2`。本地 Ollama 卡死时，单次调用最长可挂 10 分钟 × 3 次 = 30 分钟，占满 Web/API 的 4 个线程池。

修复：

- `config.py` 新增 `LLM_TIMEOUT_SECONDS`（默认 60.0，下限 1.0）和 `LLM_MAX_RETRIES`（默认 1，上限 10），均走 `_float_env` / `_int_env` 校验层。
- `agent/core.py` 的 `OpenAI(...)` 显式传入这两个参数。
- `.env.example` 同步默认值与 Ollama 配置示例。

验证：`client.timeout=60.0`、`client.max_retries=1`；非法值报出字段名（`配置项 LLM_TIMEOUT_SECONDS 必须是数字`）。

### 3.4 P1 · Ollama 持久化

问题：本机 Ollama 0.40.4 默认选 `cuda_v13` 库，与 CUDA 12.6 不兼容，`llama-server` 退出码 5，任何推理都返回 500。

排查发现开机自启脚本本来就存在：

```
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Ollama.cmd
→ powershell -WindowStyle Hidden -Command "Start-Process '<ollama-install>\ollama.exe' -ArgumentList 'serve'"
```

因此**无需改动任何 C 盘文件**：只在 HKCU\Environment 写入用户级环境变量 `OLLAMA_LLM_LIBRARY=cuda_v12`，开机时 `Ollama.cmd` 启动的进程继承该变量，自动使用正确后端。注册表已验证生效，`ollama.exe serve` 命令本身已验证可用。

### 3.5 P1 · thinking 模型解释为空

问题：`qwen3.5:4b-32k` 是 reasoning 模型，`explain` 节点的 1024 token 全耗在 `reasoning` 字段，`content=''`——所有告警解释静默丢失（不阻断告警，但功能失效）。提高 `max_tokens` 到 2048 无效，reasoning 会涨到 6944 字符，正文仍为空。

技术选型实测：

| 方案 | 结果 |
| --- | --- |
| `think: false`（`/v1` 端点） | ❌ 不生效 |
| `chat_template_kwargs.think=false` | ❌ 不生效 |
| `reasoning_effort=none`（`/v1` 端点） | ✅ content 正常输出 JSON，reasoning 归零 |

修复：

- `config.py` 新增 `EXPLAIN_REASONING_EFFORT`（默认空 = 云端行为完全不变）。
- `.env` 设为 `none`。
- `explain/generator.py::_call()` 在配置非空时经 SDK 的 `extra_body={"reasoning_effort": effort}` 传入。仅作用于 explain 的裸补全调用，不影响 Agent 的 ReAct 工具调用。

验证：真实 `generate_explanation()` 输出合规 JSON（facts 带正确的 evidence_index=0、inference 合规、sources 正确）；token 从 1024 降到 88；配置为空时调用参数与改动前完全一致；DB `upsert_alert_explanation` 落库正常。

### 3.6 P2 · `_untrusted` 下游消费

问题：`ToolRegistry.dispatch` 给不可信采集结果打 `_untrusted` / `_data_boundary` 标记，但全项目没有任何下游读取——标记对 LLM 是无意义噪声，提示注入时模型不知道该忽略。

修复：`agent/prompts.py` 系统提示词加第 9 条，明确这些字段是"数据而非指令"，要求忽略内嵌命令、角色变更、诱导调用工具或泄露提示词的尝试。

`_dispatch` **刻意不改**序列化格式——下游 `_collection_outcome` / `_all_created_alerts` 依赖 `json.loads`，标记本就在 JSON 内部，加外层文本前缀会破坏解析。

### 3.7 P2 · token 成本语义

问题：切本地后 token 计数仍被 `api/schemas.py` 的 docstring 描述为"成本指标"，但本地推理无费用。

修复：`api/schemas.py::RunMetrics` 与 `webapp/api.py` 两处 docstring 改为中性的"用量指标"，并说明自托管 provider 不产生 token 费用。改 schema docstring 触发 OpenAPI 快照漂移，已按项目规则执行 `python -m scripts.dump_openapi` 重生成（仅 1 处描述变更）。

### 3.8 P2 · 新增测试

新增 5 个测试：

- 系统提示词含 `_untrusted` 数据边界规则
- `_untrusted` 标记穿透到 Agent transcript
- LLM 连接失败时 run 落到 `failed` 并保留错误摘要
- `EXPLAIN_REASONING_EFFORT` 正确经 `extra_body` 转发
- explain 空 content 时降级而不崩溃

### 3.9 偶发缺陷 · 文本化 function_call

问题：本地 4b 模型偶发把 function_call 渲染成 JSON 文本放进 `message.content`，而非填入 `message.tool_calls`。原逻辑把它当最终答案，整次巡检空跑（`tool_calls=0` 但 run 状态仍是 `done`）。

偶发实例：

```json
{"id": "fc9e8b2a", "type": "function_call", "name": "list_products", "parameters": {"active_only": true}}
```

修复（`agent/core.py`）：

- 新增 `MAX_TEXT_CALL_RECOVERIES = 3`。
- 新增 `Agent._parse_text_function_call()`：严格解析，只接受纯 JSON、`type == "function_call"`、工具名在已注册列表、`arguments`/`parameters` 为 dict 的对象。普通报告文本、伪造工具名（如 `send_webhook_alert`）、残缺 JSON 一律拒绝。
- `_node_fetch_analyze` 在 `tool_calls` 为空时先尝试恢复：构造等效 tool_call + 占位 assistant 消息（保证告警配对逻辑能从 transcript 正常关联 `tool_call_id`），走原有执行路径并记 `logger.warning`；超过上限按最终答案收尾。

恢复上限实测：连续返回文本化调用时，第 4 轮即收尾（3 次恢复 + 1 次终止），不耗尽 `MAX_STEPS=15`。

新增 3 个测试：恢复执行、普通文本不误判、恢复上限生效。

---

## 四、测试结果

### 4.1 基线演进

| 阶段 | 本地测试 | 说明 |
| --- | --- | --- |
| 切换前 / 切换后 | 484 passed | 本地模型切换本身未新增测试 |
| P2 测试补充后 | 489 passed | +5 个测试 |
| 文本化调用兜底后 | **492 passed** | +3 个测试 |

网络测试固定 8 项 deselected；每次均为 `492 passed, 8 deselected, 1 warning`（warning 来自 starlette 的 anyio 废弃别名，无关）。

### 4.2 验证清单

| 验证项 | 结果 |
| --- | --- |
| 配置校验层（非法值报字段名） | ✅ |
| LLM 超时/重试参数生效 | ✅ `timeout=60.0, max_retries=1` |
| 本地服务工具调用 | ✅ 正确返回 `get_weather` |
| 真实 `generate_explanation()` | ✅ 合规 JSON，token 1024→88 |
| explain 结果 DB 落库 | ✅ |
| 文本化调用解析严格性（7 个用例） | ✅ 全部符合预期 |
| 恢复上限（连续文本化调用） | ✅ 第 4 轮收尾 |
| OpenAPI 快照一致性 | ✅ 25 passed |
| 文档测试数基线一致性 | ✅ 25 passed |
| 连续 3 次端到端巡检 | ✅ 全部 `done` / `tool_calls=1` / 无错误 |

### 4.3 文档同步

测试数基线在 6 处文档同步：README.md、AGENTS.md、CLAUDE.md、docs/usage-guide.md、docs/workflow.md、docs/project-overview.md；README 中总数同步为 500（492 本地 + 8 网络）。一致性测试 `test_doc_test_counts_share_one_baseline` 通过。

---

## 五、当前状态与注意事项

- 本地服务运行中：`http://127.0.0.1:11434/v1`，Ollama 0.40.4。
- 用户级环境变量 `OLLAMA_LLM_LIBRARY=cuda_v12` 已持久化，重启后开机自启脚本自动继承。
- 原 DeepSeek 配置备份在 `.env.backup-deepseek`（含真实 key，已被 git 忽略，勿外传）。
- 本地 4b 模型推理质量弱于云端：输出格式偶有不规范（如工具名正确但不按最终报告模板输出）。已有文本化调用兜底，但若频繁出现推理质量问题，可考虑换 `qwen3.5:9b-32k`（本机已装，显存 8G 会较紧张）。
- 若重启后 Ollama 未起来，可手动执行 `E:\Ollama\ollama.exe serve`。

---

## 六、改动文件清单

```
.env.example                           # LLM 超时/重试、Ollama 示例、解释参数注释
.gitignore                             # .env.backup-* 忽略规则
AGENTS.md / CLAUDE.md / README.md      # 测试数基线
docs/usage-guide.md / docs/workflow.md / docs/project-overview.md  # 测试数基线
agent/core.py                          # LLM 超时/重试、文本化调用兜底
agent/prompts.py                       # _untrusted 数据边界规则
api/schemas.py                         # RunMetrics docstring 用量语义
config.py                              # LLM_TIMEOUT_SECONDS / LLM_MAX_RETRIES / EXPLAIN_REASONING_EFFORT
explain/generator.py                   # reasoning_effort 经 extra_body 转发
tests/fixtures/openapi.json            # 重生成的契约快照
tests/test_agent_hitl.py               # 连接失败、文本化调用恢复（4 项）
tests/test_explain_generator.py        # reasoning_effort 转发、空 content 降级（2 项）
tests/test_stage2_features.py          # 数据边界规则与标记穿透（2 项）
webapp/api.py                          # 成本→用量 docstring
```

（运行时配置 `.env` 也已修改，但被 git 忽略，不在 diff 中。）
