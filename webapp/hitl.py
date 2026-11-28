"""HITL 兼容层：``TaskRunner`` / ``PendingRegistry`` 已迁到 ``service/``。

保留这个模块只为两件事：

1. 既有 ``from webapp.hitl import ...`` 的导入路径不破（``webapp/app.py``、
   测试、外部脚本都依赖它）。
2. Web 管理台的注入点（``app.state.runner`` / ``app.state.registry``）保持原样。

新代码请直接 import ``service.run_service`` / ``service.approval_service``。
"""

from __future__ import annotations

from service.approval_service import PendingRegistry, PendingRun
from service.run_service import TaskRunner

__all__ = ["PendingRegistry", "PendingRun", "TaskRunner"]
