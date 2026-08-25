# 场景模拟演示脚本

离线、确定性、不依赖 LLM / API Key / 网络，展示 competitor-monitor 的核心功能：
确定性采集与判定、告警创建、去重与升级、HITL 门控、通知推送。

## 运行方式

```bash
# 从项目根目录直接运行（每个脚本互相独立）
python scripts/demo/demo_github_release.py
python scripts/demo/demo_price.py
python scripts/demo/demo_appstore.py
python scripts/demo/demo_agent_pipeline.py
```

每个脚本**每次运行都重置独立的演示库 `data/demo.db`**，不会触碰真实监控库
`data/monitor.db`。通知演示一律走控制台：前三个脚本直接调 `send_console_alert`，
`demo_agent_pipeline.py` 会在运行时临时屏蔽 `.env` 里配置的飞书/钉钉 webhook URL
（结束后恢复），**保证演示不会往真实群发消息**。

## 脚本与场景一览

### demo_github_release.py —— GitHub Release（版本发布）8 种情况

| 场景 | 判定工具 | 结果 |
| --- | --- | --- |
| 1. 正常 patch 升级 v16.3.0 → v16.3.2 | `compare_version_change` | upgrade → **info 告警**（version_upgrade） |
| 2. 大版本升级 v1.9.9 → v2.0.0 | 同上 | upgrade → info 告警 |
| 3. 版本回退 v19.0.0 → v18.3.1 | 同上 | downgrade → **critical 告警**（version_drop） |
| 4. 版本无变化 | 同上 | same → 不告警 |
| 5. 首次观测（无历史） | 同上 | first → 不告警 |
| 6. 特殊 tag 格式（包名前缀/分支式/rc） | 同上 | 宽松语义化解析正确 |
| 7. 24h 去重（短时间两次升级） | `create_alert` 内置去重 | 第二次 suppressed，不重复推送 |
| 8. 重复回退告警 | `create_alert` 升级逻辑 | critical 再次出现 → `[重复确认]` + 重新通知 |

### demo_price.py —— 电商价格 7 种情况

| 场景 | 判定工具 | 结果 |
| --- | --- | --- |
| 1. 确定性模拟采集 | `collect_product_price(source='demo')` | 同一 SKU 同日两次采集值一致 |
| 2. 正常波动 +3% | `get_baseline` + `compare_metrics` | 偏离 < 10% → 不告警 |
| 3. 涨价 +14.3% | 同上 | warning 告警（price_spike） |
| 4. 暴跌 -33.3% | 同上 | critical 告警（price_drop） |
| 5. 重复 warning | `create_alert` 升级逻辑 | 24h 内重复 → warning 自动升 critical |
| 6. 统计离群 | `detect_outliers`（Isolation Forest） | 形状异常点被标出 |
| 7. 趋势预测 | `predict_trend`（线性回归） | 渐进下跌跌破阈值前提前预警 |

> 注：基线均值会包含本次采集值（采集先入库再查基线），因此实际偏离略小于
> 相对"纯历史基线"的数字——这是 `get_baseline` 的真实行为。

### demo_appstore.py —— App Store 评分 5 种情况

| 场景 | 判定工具 | 结果 |
| --- | --- | --- |
| 1. 评分稳定 4.8 → 4.8 | `compare_metrics` | 不告警 |
| 2. 明显下跌 4.8 → 4.0（-12.6%） | 同上 | warning 告警（rating_drop） |
| 3. 评分暴跌 4.8 → 2.1（-56%） | 同上 | **critical 告警**（经典严重回归） |
| 4. 评分上升 +13.6% | `compare_metrics(allow_upward=True)` | 改善不算异常 → 不告警 |
| 5. 统计上下文 | `get_statistics` | mean/median/stddev 判断样本可信度 |

### demo_agent_pipeline.py —— 完整流水线 4 种情况（重点推荐）

用**脚本化的假 OpenAI 客户端**驱动**真实的 langgraph 图**，离线跑通整条链路：

| 场景 | 流程演示 |
| --- | --- |
| 1. GitHub 升级 info | fetch_analyze → 路由（无 critical）→ notify 直通推送 |
| 2. 价格暴跌 critical | fetch_analyze → 路由 → **confirm 节点 interrupt 暂停** → 批准 → notify 推送 |
| 3. 价格暴跌 critical | 同上暂停 → 拒绝 → 不推送（记录拒绝） |
| 4. 无异常巡检 | 全程无告警、无推送，eval_runs 落库 |

对应真实运行方式：配置 `OPENAI_API_KEY` 后 `python main.py --repo "owner/repo" --check`
跑的就是同一个图，只是 LLM 从脚本换成真实模型。

## 设计说明

- 判定一律走项目确定性工具（`compare_version_change` / `compare_metrics`），
  复现 Agent 的决策路径：LLM 调工具 → 看结果 → 按 prompt 规则 3 创建对应级别告警。
- 通知演示复用 `send_console_alert`（真实流水线在 webhook 全部失败时的兜底通道），
  消息格式与 `agent/core.py` 的 `_notify()` 一致。
- 告警去重/升级语义与生产一致：同 product+type 24h 窗口内去重，
  warning 重复升 critical、critical 重复追加 `[重复确认]`。
