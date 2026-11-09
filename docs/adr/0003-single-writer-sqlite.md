# ADR 0003 · SQLite 单连接 + 单写锁（何时不该换 Postgres）

- **状态**：Accepted（2026-11-09 补录，含 P2-2 之后的边界复核）
- **相关代码**：`storage/database.py`、`webapp/hitl.py`、`agent/core.py`

## 背景

项目是单机、单人使用的面试展示系统：一个产品注册表、每天/每 N 分钟巡检、
告警与报告落库。早期为了「看起来更工程化」考虑过换 Postgres 或引入队列，
但那会引入容器、连接串、迁移服务与运维成本，而实际数据量只有数千行。

## 决策

**保持单进程内一个 `sqlite3` 连接 + `threading.Lock` 作为唯一写入口。**

- `tools/helpers.get_db()` 暴露进程级单例；所有工具函数通过它读写。
- `Database.execute()` 在锁内执行并 commit；需要多步原子的操作
  （P1-5 的 `create_alert_atomic`）在**一次加锁**里完成 SELECT+INSERT+UPDATE。
- LangGraph 的 `SqliteSaver` 使用**独立连接**（`check_same_thread=False` +
  `PRAGMA journal_mode=WAL`）：checkpoint 写入发生在 worker 线程，
  与业务连接共享会触发 `sqlite3.OperationalError: not an error` 的 flaky 故障。
- P2-2 补上 `busy_timeout=5000`、`schema_version` 版本化迁移、复合索引、
  批量查询消 N+1、`query_raw(limit=)` 与 `cleanup_raw_data()` TTL。

## 理由

- **量级匹配**：单机、低频写入，WAL 下读写并发足够。
- **零运维**：`pip install -r requirements.txt && python main.py --serve` 即可跑。
- **可移植**：checkpoint、报告、告警都在一个文件里，演示可整体拷贝。

## 边界：什么时候该换

出现以下任一条件就应迁移到 Postgres / 独立队列，**不要继续给 SQLite 打补丁**：

1. 多进程或多实例同时写（Web 与 scheduler 拆成两个进程）；
2. 需要跨机器共享状态、主从复制或在线 DDL；
3. 高频写入导致写锁成为瓶颈（当前巡检是分钟级）；
4. 需要真正的行级事务隔离与并发审批（当前 HITL 决策靠单锁串行化）。

## 后果

**正面**：无外部依赖、可复现、回归测试用临时 DB 文件即可隔离。

**代价**：不支持多进程；`MemoryJobStore` 的 job 定义在进程重启后丢失
（P2-3 已把执行/错过/补跑记录落到 `scheduler_runs`，但 job 本身仍需重建）；
pending HITL 依赖 checkpoint + `hitl_pending.thread_id` 才能跨重启恢复。

## 验证方式

```bash
python -m pytest tests/test_database.py tests/test_stage2_features.py -q
```

`tests/test_database.py::test_eval_migration_adds_columns_to_existing_db` 与
`test_stage2_features.py::test_schema_version_migrates_legacy_db_without_data_loss`
共同保证旧库无损升级。
