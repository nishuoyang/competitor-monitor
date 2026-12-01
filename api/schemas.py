"""对外请求 / 响应契约（api-spec 4.1 / 5.1 / 5.2 / 5.3 / 6.4）。

每个响应都显式声明模型，让 ``/openapi.json`` 可信——不再返回裸 ``dict``。
字段名与规格逐字对应，包括 ``_links`` 与其中的 ``self``：JSON 侧保留规格名，
Python 侧用 ``self_`` / ``links`` 加 alias 映射，避免与语言保留习惯冲突。

状态枚举直接复用 ``service.jobstore`` 的 ``RunStatus``：对外状态只允许有一份
定义，映射逻辑也只在服务层。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from service.jobstore import RunSource, RunStatus


class HitlPolicy(StrEnum):
    """critical 告警的处置策略，取值与 ``config.SCHEDULE_HITL_POLICY`` 一致。"""

    AUTO_APPROVE = "auto_approve"
    AUTO_REJECT = "auto_reject"
    WEB_QUEUE = "web_queue"


class RunMetrics(BaseModel):
    """一次 run 的用量指标，来自 ``agent_runs`` 的真实计数。

    字段是 token / 工具调用 / 延迟的原始计数，不代表费用：本地 Ollama
    等自托管 provider 不产生 token 费用，云端 provider 的单价也会变化。
    """

    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


class RunApproval(BaseModel):
    """``waiting_hitl`` 时随 run 返回的审批摘要。"""

    token: str
    expires_at: datetime
    pending_alerts: int


class RunLinks(BaseModel):
    """HATEOAS 风格的关联资源。JSON 键为 ``self`` / ``events`` / ``report`` / ``alerts``。

    ``report`` / ``alerts`` 在对应子资源端点落地前返回 ``null``：宁可字段为空，
    也不给客户端一个必然 404 的地址。
    """

    model_config = ConfigDict(populate_by_name=True)

    self_: str = Field(validation_alias="self", serialization_alias="self")
    events: str
    report: str | None = None
    alerts: str | None = None


class RunOut(BaseModel):
    """run 资源（api-spec 4.1）。"""

    model_config = ConfigDict(populate_by_name=True)

    run_id: str
    status: RunStatus
    product_id: str | None = None
    task: str
    source: RunSource
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    approval: RunApproval | None = None
    metrics: RunMetrics = Field(default_factory=RunMetrics)
    error: str | None = None
    links: RunLinks = Field(
        validation_alias="_links", serialization_alias="_links"
    )


class RunCreateIn(BaseModel):
    """提交巡检的请求体。

    ``product_id`` 与 ``task`` 至少给一个；两者都给时以 ``task`` 为准。这个
    优先级由服务层在构造任务时解析（服务层可能还要用注册表把 product_id 翻译
    成标准任务文案），模型层只负责「不能两个都空」。
    """

    model_config = ConfigDict(extra="forbid")

    product_id: str | None = Field(default=None, max_length=200)
    task: str | None = Field(default=None, max_length=2000)
    hitl_policy: HitlPolicy | None = None

    @model_validator(mode="after")
    def _require_target(self) -> "RunCreateIn":
        if not (self.product_id or self.task):
            raise ValueError("product_id 与 task 至少提供一个")
        return self


class RunListOut(BaseModel):
    """``GET /v1/runs`` 的响应。阶段 1 只定义结构，不做游标分页。"""

    items: list[RunOut] = Field(default_factory=list)
    count: int = 0


class ApprovalStatus(StrEnum):
    """``hitl_pending.status`` 的四个取值，等价于审批的全部终态。"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ApprovalAlert(BaseModel):
    """待决策的一条 critical 告警。"""

    alert_id: int | None = None
    product_id: str | None = None
    alert_type: str | None = None
    severity: str
    detail: str
    escalated: bool = False


class ApprovalImpact(BaseModel):
    """影响面：多少条 critical、涉及哪些产品。"""

    critical_count: int = 0
    total_count: int = 0
    products: list[str] = Field(default_factory=list)


class ApprovalOut(BaseModel):
    """待决策详情（相当于 ``/api/hitl/pending`` 的对外版）。"""

    token: str
    task: str
    product_id: str | None = None
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime
    expires_at: datetime
    seconds_remaining: int
    timeout_minutes: int
    timeout_consequence: str
    restored: bool = False
    alerts: list[ApprovalAlert] = Field(default_factory=list)
    impact: ApprovalImpact = Field(default_factory=ApprovalImpact)


class ApprovalListOut(BaseModel):
    items: list[ApprovalOut] = Field(default_factory=list)
    count: int = 0


class ApprovalDecisionIn(BaseModel):
    """审批决策。

    ``alert_ids`` 省略表示整批；给了则只对这些告警生效（沿用现有「拒 critical
    不连坐同批 warning」的行为）。
    """

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    alert_ids: list[int] | None = None
    reason: str | None = Field(default=None, max_length=500)


class ApprovalDecisionOut(BaseModel):
    """决策结果：审批项的终态 + 对应 run 的当前对外状态。"""

    token: str
    decision: Literal["approve", "reject"]
    status: ApprovalStatus
    run_id: str | None = None
    run_status: RunStatus | None = None


class ProductCreateIn(BaseModel):
    """注册一个被监控产品。

    ``source`` 用 ``str`` 而非枚举：合法取值由服务层对照工具注册表校验，
    避免在传输层复制第二份数据源清单。
    """

    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=50)
    args: dict[str, Any] = Field(default_factory=dict)
    metric: str = Field(min_length=1, max_length=100)


class ProductOut(BaseModel):
    product_id: str
    source: str
    args: dict[str, Any] = Field(default_factory=dict)
    metric: str
    active: bool = True
    created_at: datetime


class ProductListOut(BaseModel):
    items: list[ProductOut] = Field(default_factory=list)
    count: int = 0


class ProductStateOut(BaseModel):
    """启停操作的结果（停用保留历史，不删行）。"""

    product_id: str
    active: bool


class AlertNotificationOut(BaseModel):
    """一次通知发送尝试（审计用）。"""

    channel: str
    success: bool
    error: str | None = None
    sent_at: datetime


class AlertOut(BaseModel):
    alert_id: int
    product_id: str
    alert_type: str
    severity: str
    detail: str
    created_at: datetime
    notifications: list[AlertNotificationOut] = Field(default_factory=list)


class AlertListOut(BaseModel):
    items: list[AlertOut] = Field(default_factory=list)
    count: int = 0
    days: int


class DbStatus(BaseModel):
    """``/readyz`` 里的数据库状态。"""

    reachable: bool
    schema_version: int | None = None
    expected_schema_version: int | None = None


class LivezOut(BaseModel):
    status: Literal["ok"]


class ReadyzOut(BaseModel):
    status: Literal["ok"]
    db: DbStatus


class ErrorDetail(BaseModel):
    """错误封套的内层。``details`` 只放可公开的上下文，不放堆栈或内部路径。"""

    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    """4xx / 5xx 的统一响应体（api-spec 6.4）。"""

    error: ErrorDetail
