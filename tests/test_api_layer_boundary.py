"""第 7 节分层纪律：``api/`` 只能 import ``service/``。

扫描 ``api/`` 下所有源码的 import 根模块，禁止出现 ``tools`` / ``storage`` /
``scheduler``。这条测试是结构性约束——比 code review 可靠，也不会随人数增长
而失效。
"""

from __future__ import annotations

import ast
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent / "api"
FORBIDDEN = {"tools", "storage", "scheduler"}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # 相对 import 仍在 api/ 包内，不构成越层
                continue
            if node.module:
                roots.add(node.module.split(".")[0])
    return roots


def test_api_layer_never_imports_lower_layers():
    offenders: list[str] = []
    for path in sorted(API_DIR.rglob("*.py")):
        for root in sorted(_imported_roots(path) & FORBIDDEN):
            offenders.append(f"{path.relative_to(API_DIR.parent).as_posix()} -> {root}")

    assert not offenders, "api/ 越层 import: " + ", ".join(offenders)


def test_boundary_guard_covers_all_api_sources():
    files = sorted(API_DIR.rglob("*.py"))
    # 防止 api/ 被挪走或改名后，上面的扫描静默通过
    assert len(files) >= 7


def test_scanner_detects_violations(tmp_path):
    sample = tmp_path / "bad.py"
    sample.write_text(
        "from storage.database import Database\nimport scheduler.job\n",
        encoding="utf-8",
    )
    assert _imported_roots(sample) & FORBIDDEN == {"storage", "scheduler"}
