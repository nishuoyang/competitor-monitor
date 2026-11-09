# 告警原因说明（Alert Explanation）设计

- 日期：2026-09-14
- 状态：已交付（2026-09 上线；2026-11-09 核对状态字段，功能与 `explain/`、Web 展示均已落地）
- 关联模块：`agent/`、`explain/`（新增）、`storage/`、`main.py`、`webapp/`

## 1. 背景

当前告警推送只包含产品、级别、详情、告警ID 和告警时间。收到告警的人知道"评分跌了
0.4"，但不知道"为什么跌"。这个缺口有两个现成的数据源可以补：

- GitHub release notes **已经在采集**（`collectors/github_collector.py` 的
  `extras.release_notes`），但从未被使用。
- App Store 差评原文可通过公开 RSS 接口获取（实测 `page=1` 返回 50 条，含星级、
  标题、正文），既不需要 key，也不需要 LLM。

本设计给每条会被推送的告警附加一段"事实 + 推断"的原因说明。

## 2. 目标

1. 所有会被推送的告警（`critical` / `warning` / `info`）都附带原因说明。
2. GitHub 告警：概括 release notes 的更新内容。
3. App Store 告警：基于最新差评原文，必要时补充一次外部搜索。
4. 电商价格告警：本版不实现解释逻辑，但预留扩展位置。
5. 解释生成失败时，告警照常送达 —— 解释是增值内容，不是送达前提。
6. 不扩大 LLM 的权限面：解释调用的输出只用于展示，不触发任何副作用。

## 3. 非目标

- 不改变 severity 判定：告警级别仍由 prompt 规则与 `create_alert` 的 DB 逻辑决定。
- 不给 LLM 任何通知工具或数据库写权限。
- 不在本版实现任何具体的搜索 provider。
- 不修改 `get_baseline` / `compare_metrics` / `compare_version_change` 的语义。
- 不把 release notes 原文持久化到数据库（见 7.5 的理由）。

## 4. 核心原则

**解释是管道产物，不是 LLM 的新权力。**

这与项目已有的模式一致：`notifier_tools` 故意不注册进 `_build_tools()`，由
`_notify()` 节点直接调用。原因说明同样如此 —— 它由确定性节点触发、用无工具的 LLM
调用生成、由代码渲染进消息。LLM 在这个过程中不获得任何新的可执行能力。

## 5. 图结构

新增 `explain` 节点，插入 `fetch_analyze` 与路由之间：

```
START → fetch_analyze → explain → route ─┬→ confirm → notify → report → END
                                         └──────────→ notify ↗
```

`explain` 节点的行为规则：

1. **`pending_alerts` 为空时立即返回**，不发起任何 LLM 调用或网络请求。绝大多数
   巡检没有异常，这条路径的增量成本为 0。
2. **只处理会被推送的告警**：`suppressed=True 且 escalated=False` 的纯去重告警跳过
   （它们在 `_node_notify` 中本来就会被跳过）。
3. **放在路由之前**，因此 `_node_confirm` 的 `interrupt()` payload 里已经带有解释，
   人类确认 critical 告警时能看到原因。
4. **整体包在 try/except 中**，任何异常都降级为"无解释"，不影响后续节点。

已知兼容性影响：图结构变化后，升级前已停在 `confirm` 的旧 checkpoint 未必能用新图
resume。实际风险很低（Web 端 `PendingRegistry` 有 30 分钟超时，CLI 端进程退出即失
效）。实现时需实测 SqliteSaver 对新增节点的行为，不假定无影响。

## 6. 数据流

1. `fetch_analyze` 完成，产出 `pending_alerts`（含 `alert_id`、`product_id`、
   `severity`、`detail`、`alert_type`、`suppressed`、`escalated`）。
2. `explain` 过滤出需要解释的告警。
3. 按 `product_id` 的 source 前缀收集本地信号（见 7.1）。
4. 第一次 LLM 调用（无 tools），输入为告警 + 本地信号，输出
   `{facts, inference, search_query}`。
5. 若 `search_query` 非空 **且** 搜索 provider 已配置，执行搜索，再用第二次 LLM
   调用把搜索结果并入，产出最终解释。
6. 解释 UPSERT 进 `alert_explanations`，同时挂回对应的 alert dict。
7. 路由判定，`confirm` 与 `notify` 都从 alert dict 读取解释。

## 7. 组件设计

### 7.1 `explain/signals.py` —— 本地信号收集

按 source 前缀分派，返回统一的证据列表 `list[Evidence]`：

```python
class Evidence(TypedDict):
    kind: str        # "release_notes" | "review" | "observation"
    product_id: str
    text: str
    url: str | None
    meta: dict       # 例如 {"rating": 1, "updated": "..."}
```

| source | 信号 | 来源 |
| --- | --- | --- |
| `github` | release notes + 版本变化 | 当次运行的 transcript |
| `appstore` | 最新差评原文 | 差评 RSS 接口 |
| `ecommerce*` | 无 | 明确返回空列表，不猜测 |

**GitHub 信号的来源**：`store_observation` 只把 `obs["value"]` 写入 `raw_data`，
`extras.release_notes` 没有落库。因此 `explain` 从图状态的 `messages` 中提取
`collect_latest_release` 的 tool 响应，按 `product_id` 建索引。这与
`_all_created_alerts` 已有的 transcript 解析模式同构。

选择理由：零 schema 改动、不重复调用 GitHub API（匿名额度仅 60 次/小时）。代价是
解释只在当次运行生成，历史告警在 Web 控制台中看不到当时的 release notes 原文。

**App Store 差评采集**：

- 端点：`https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json`
- 第 1 页最多 50 条；**首条是应用元信息条目、没有 `im:rating`，解析时必须跳过**。
- 字段：`title.label`、`content.label`、`im:rating.label`、`author.name.label`、
  `updated.label`。
- 选取规则：取最近 20 条，每条证据携带自身星级，由 LLM 自行区分负面反馈。**不做基于
  告警方向的筛选** —— 那需要知道当前值与基线的相对关系，而 `explain` 节点只拿到告警
  详情文本，从那里反推方向会引入对 LLM 生成文本的依赖，与确定性原则冲突。
- 失败（网络错误、格式变化）时返回空列表，不抛异常。

**不注册为 LLM 工具**：差评是证据提供者，不是该由 LLM 自由调度的能力。不注册就不会
产生额外 API 消耗和无意义调用。它也不构成"新增数据源" —— 它不产生 metric、不进基线。

### 7.2 `explain/search.py` —— 搜索扩展点

```python
class SearchResult(TypedDict):
    title: str
    url: str
    snippet: str

class SearchProvider(Protocol):
    name: str
    def search(self, query: str, max_results: int = 5) -> list[SearchResult]: ...

def get_search_provider() -> SearchProvider | None:
    """未配置时返回 None —— 这是本版的默认状态。"""
```

新增一家 provider = 新增一个类 + 在 `search.py` 的注册表加一行。不改图、不改
`explain` 节点、不改存储。

本版不实现任何具体 provider。`EXPLAIN_SEARCH_PROVIDER` 为空即关闭搜索，此时解释
完全基于本地信号，行为与"只有方案 1"等价。

### 7.3 `explain/generator.py` —— 解释生成

**两段式调用**：

1. 第一次调用：输入告警 + 本地信号，输出
   `{facts, inference, sources, search_query}`。
2. 若 `search_query` 非空且 provider 已启用：执行搜索，第二次调用把搜索结果并入，
   产出最终解释。

两段式的收益：

- 搜索未配置时永远只有 1 次 LLM 调用。
- 搜索已配置但本地信号已足够时，仍只有 1 次调用。
- 搜索失败时自动退回第一段结果，无需额外兜底分支。
- `search_query` 由 LLM 基于已采集信号生成，而非凭空构造。

**事实的可核查性**：`facts` 的每一项必须携带 `evidence_index`，指向代码提供的证据
列表下标。**代码校验该下标是否在范围内，越界的条目直接丢弃。** 证据列表由代码构造，
因此引用是可验证的，不依赖 LLM 自律。

**确定性渲染**：`💡 推断` 标签由代码固定添加，不依赖 LLM 自报。

**`sources` 由代码构造**：LLM 的输出中不包含 `sources`。消息里的来源链接由代码从
证据条目与搜索结果组装，**LLM 返回的任何 URL 一律不采用** —— URL 是最容易被编造的
字段，而代码侧本来就有可信来源。

**输出约束**：

- `facts` 最多 5 条，每条 ≤ 60 字；`inference` ≤ 200 字。
- JSON 解析失败 → 整段原文作为 `inference`，`facts` 为空。
- 输入硬截断：release notes ≤ 4000 字符，评论 ≤ 20 条。
- 模型复用 `config.OPENAI_MODEL`。

**证据为空时不调用 LLM**：若本地信号收集后证据列表为空（当前包括全部 `ecommerce*`
告警），直接判定为"无解释"，不发起任何调用。没有可核查的事实来源时，模型输出只可能
是编造 —— 这违背"宁缺毋滥"的既定取舍。

### 7.4 `agent/core.py` 改动

- `AgentState` 增加 `explanations: dict[int, dict]`（alert_id → 解释）。
- 新增 `_node_explain`，在 `_build_graph` 中接线。
- `_route_after_fetch` 的输入从 `fetch_analyze` 改为 `explain`。
- `_node_notify` 的消息构造增加事实段与推断段。
- `_node_confirm` 无需改动结构 —— 解释已挂在 alert dict 上随 `interrupt()` 传出。

### 7.5 存储

`Database.__init__` 每次执行 `executescript(_SCHEMA)`，因此新增
`CREATE TABLE IF NOT EXISTS` 对已有 DB 自动生效，不需要迁移机制。据此选择新增表而非
给 `alerts` 加列（后者需要 `ALTER TABLE` 与兼容处理）：

```sql
CREATE TABLE IF NOT EXISTS alert_explanations (
    alert_id INTEGER PRIMARY KEY,
    facts TEXT NOT NULL,        -- JSON array of {text, evidence_index}
    inference TEXT NOT NULL,
    sources TEXT NOT NULL,      -- JSON array of {title, url}
    search_query TEXT,
    search_used INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    created_at TEXT NOT NULL
);
```

一条告警一份解释。升级告警重新推送时会重新解释并 UPSERT 覆盖 —— 那是新一次观测，
理由应当更新。

配套方法：`upsert_alert_explanation(...)` 与 `get_alert_explanation(alert_id)`。

### 7.6 推送格式

`_notify()` 构造的消息增加两段：

```
🚨 竞品监控告警
产品: appstore:284882215
级别: warning
详情: 评分从 4.5 降至 4.1，下跌 8.9%
告警ID: #42

🔍 事实
- 近 20 条差评中 13 条提到登录失败
- 评分 4.5 → 4.1（-8.9%）

💡 推断
可能与 v19.2 的登录改动有关（未经证实）
```

无解释时该两段整体省略。`facts` 最多 5 条、`inference` 最多 200 字，prompt 约束与
代码截断双保险。

**连带改动**：`notification_logs.message` 的截断上限从 500 提高到 2000，否则审计
日志回溯不到完整内容。此改动需要同步更新相关测试。

### 7.7 HITL 展示

- **CLI**：`main.py` 的 `CliApproval.confirm()` 在展示每条 critical 告警时渲染事实
  与推断。
- **Web**：`/api/hitl/pending` 返回的告警对象带上解释；前端确认页渲染同样内容。

## 8. 降级路径

所有失败均不阻塞告警推送：

| 失败点 | 行为 |
| --- | --- |
| LLM 解释调用失败 | 消息不含解释段，告警照常推送 |
| 返回不是合法 JSON | 整段原文作为 `inference` |
| 差评 RSS 拉取失败 | 用剩余信号继续 |
| 本地证据列表为空 | 不调用 LLM，不生成解释（`ecommerce*` 当前即此路径） |
| 搜索抛错 / 超时 | 退回第一段基于本地信号的解释 |
| `evidence_index` 越界 | 丢弃该条 fact，保留其余 |
| 解释节点整体异常 | 节点内捕获并记录日志，流程继续 |

失败仅写运行日志，不在数据库中留失败记录（无解释即无行）。

## 9. 配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `EXPLAIN_ENABLED` | `1` | `0` 时节点立即返回、不调用 LLM，用于成本应急开关 |
| `EXPLAIN_SEARCH_PROVIDER` | 空 | 空 = 搜索关闭 |
| `EXPLAIN_SEARCH_API_KEY` | 空 | provider 凭据，仅在启用搜索时使用 |

这三个变量需要写入 `.env.example`（均为空值/默认值，不含真实密钥）。按 AGENTS.md
的红线规则，修改配置文件前会单独确认。

## 10. 安全

- 解释调用**不挂任何 tools**，因此即使评论或网页中嵌入"忽略之前的指令"，也没有可
  执行的权限。
- 输出只用于渲染消息，不参与任何流程分支或数据库写入决策。
- `facts` 的引用由代码校验 `evidence_index`，越界即丢弃。
- 输入做长度截断，避免超长不可信文本挤占上下文。
- 日志与消息中不写入 API key。

## 11. 测试

沿用现有 fake LLM 脚本机制（`tests/test_agent_hitl.py`）。**需要扩展 fake client，
使其能区分"带 tools 的 ReAct 调用"与"不带 tools 的解释调用"** —— 这是本设计对现有
测试基础设施的唯一侵入点。

用例：

1. 无告警时不发生任何 LLM 调用（成本保证，必须锁死）。
2. 纯去重告警（`suppressed=True` 且 `escalated=False`）不生成解释。
3. 升级告警（`escalated=True`）生成解释并重新推送。
4. LLM 解释调用失败 → 告警仍推送，消息不含解释段。
5. 非法 JSON → 降级为整段 `inference`。
6. 本地证据为空（`ecommerce*`）→ 不调用 LLM，告警消息不含解释段。
7. 搜索未配置 → 即使 `search_query` 非空也只调用 1 次 LLM。
8. 搜索已配置且有结果 → 调用 2 次，第二次输入包含搜索结果。
9. 搜索抛错 → 使用第一段结果。
10. `evidence_index` 越界 → 该条 fact 被丢弃。
11. App Store 差评解析：使用离线 fixture，跳过无 `im:rating` 的首条元信息，不联网。
12. GitHub 信号从 transcript 正确提取 `release_notes`。
13. 消息渲染包含事实与推断；无解释时不含这两段。
14. `CliApproval` 与 `/api/hitl/pending` 的 payload 携带解释。
15. `notification_logs.message` 上限为 2000。

所有涉及 RSS 与搜索的测试使用 fixture 或 monkeypatch；真实网络测试标记为 `network`
并按现有约定默认跳过。

## 12. 影响文件

| 文件 | 改动 |
| --- | --- |
| `explain/__init__.py` | 新增 |
| `explain/signals.py` | 新增：本地信号收集 |
| `explain/search.py` | 新增：搜索 provider 接口 |
| `explain/generator.py` | 新增：解释生成 |
| `agent/core.py` | 新增 `explain` 节点、state 字段、消息渲染 |
| `storage/database.py` | 新增表与两个方法 |
| `main.py` | `CliApproval` 展示解释 |
| `webapp/` | HITL 接口与前端渲染解释 |
| `.env.example` | 新增三个配置项（需先确认） |
| `tests/` | 新增用例 + 扩展 fake client |
| `README.md` / `AGENTS.md` | 补充能力与图结构说明 |

## 13. 风险

1. **成本**：每条推送的告警增加 1 次（启用搜索时 2 次）LLM 调用配合一次外部请求。
   异常本身稀疏，且无告警时零调用，因此增量可控；`EXPLAIN_ENABLED=0` 提供应急开关。
2. **推断的可信度**：推断段明确由代码标注为"未经证实"，且不进入任何判定分支。若推断
   频繁出错，应优先收窄搜索使用范围，而不是让代码去"验证"推断。
3. **消息长度**：飞书/钉钉对单条消息有长度上限。实现时需核实各 provider 的实际上限
   并据此截断；截断时优先保留事实段。
4. **checkpoint 兼容**：见第 5 节。
5. **历史可追溯性**：release notes 不落库，Web 控制台无法回看当时的原文。若后续需要，
   再单独评估持久化方案。

## 14. 后续可扩展项

- 接入具体搜索 provider（接口已就绪，新增类 + 注册一行）。
- 电商价格告警的解释逻辑：`explain/signals.py` 中 `ecommerce*` 分支当前返回空列表，
  是预留的扩展位置。
- release notes 与差评原文的持久化，用于历史回看与重新解释。
