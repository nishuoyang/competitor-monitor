"""OpenAPI 快照：接口契约的显式变更门禁（api-spec 11.4）。

新增/修改接口后，``/openapi.json`` 一定变。这里用快照锁住它，避免"顺手改了
响应体但没人发现"——更新快照必须是一次显式的提交：

    python -m scripts.dump_openapi
"""

from __future__ import annotations

import json
from pathlib import Path

from api.app import create_app

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "openapi.json"

EXPECTED_PATHS = {
    "/livez",
    "/readyz",
    "/v1/runs",
    "/v1/runs/{run_id}",
    "/v1/runs/{run_id}/cancel",
    "/v1/runs/{run_id}/events",
    "/v1/approvals",
    "/v1/approvals/{token}",
    "/v1/products",
    "/v1/alerts",
}


def test_openapi_matches_committed_snapshot():
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))

    actual = create_app().openapi()

    assert actual == expected, (
        "OpenAPI 与快照不一致。若是有意变更，重跑 "
        "`python -m scripts.dump_openapi` 并提交 "
        "tests/fixtures/openapi.json 的 diff。"
    )


def test_snapshot_exposes_exactly_the_public_paths():
    """即使快照被顺手重生成，多出来的路径也要有人显式确认。"""
    assert set(create_app().openapi()["paths"]) == EXPECTED_PATHS
