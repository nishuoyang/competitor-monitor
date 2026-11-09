"""阶段 1 特征测试：报告产品化、HITL 决策状态机、前端基础层。

对应 docs/optimization-plan.md 的 P1-1 / P1-2 / P1-6「可验证效果」。
先于实现落地；修改前的失败即为各缺陷的特征化。
"""

from __future__ import annotations

import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class FakeAgent:
    """最小 agent 替身：只记录 resume 收到的决策。"""

    def __init__(self):
        self.decisions: list = []

    def run(self, task, product_id=None):
        return "ok", []

    def resume(self, decision, **kwargs):
        self.decisions.append(decision)
        return "完成"


@pytest.fixture
def no_webhook(monkeypatch):
    monkeypatch.setattr("tools.notifier.config.FLYBOOK_WEBHOOK_URL", "")
    monkeypatch.setattr("tools.notifier.config.DINGTALK_WEBHOOK_URL", "")


@pytest.fixture
def client(tmp_db):
    from fastapi.testclient import TestClient
    from webapp.app import create_app

    app = create_app(scheduler_enabled=False, timeout_minutes=5)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def isolated_reports(monkeypatch, tmp_path):
    """把报告落盘目录隔离到 pytest tmp，杜绝测试产物残留。"""
    from tools import report as report_tools

    target = tmp_path / "reports"
    monkeypatch.setattr(report_tools, "_REPORT_DIR", target)
    return target


# ---------------------------------------------------------------------------
# P1-1 · 报告接回产品
# ---------------------------------------------------------------------------

def test_parallel_reports_get_distinct_stable_ids(isolated_reports, tmp_db):
    """同秒并发两次巡检不得互相覆盖：两个 ID、两条路径、两份内容。"""
    from tools import report as rp

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(rp.generate_report, f"summary-{i}") for i in range(2)]
        results = [f.result(timeout=10) for f in futures]

    assert len({r["report_id"] for r in results}) == 2
    assert len({r["report_path"] for r in results}) == 2
    for r in results:
        assert Path(r["report_path"]).exists()
        assert Path(r["report_path"]).read_text(encoding="utf-8")
    assert len(list(isolated_reports.iterdir())) == 2


def test_generate_report_writes_db_record(isolated_reports, tmp_db):
    from tools import report as rp
    from tools.helpers import get_db

    r = rp.generate_report(
        summary="巡检完成",
        checks=[{"product_id": "ecommerce:P1", "metric": "price", "status": "ANOMALY"}],
        alerts=[{"product_id": "ecommerce:P1", "severity": "critical", "detail": "暴跌"}],
        scope="P1",
    )
    row = get_db().get_report(r["report_id"])
    assert row is not None
    assert row["path"] == r["report_path"]
    assert row["format"] == "md"
    assert row["summary"] == "巡检完成"


def test_report_raw_matches_disk_and_has_hardened_headers(client, isolated_reports):
    from tools import report as rp

    r = rp.generate_report(summary="落盘内容", format="html")
    body = client.get(f"/api/reports/{r['report_id']}/raw")
    assert body.status_code == 200
    assert body.text == Path(r["report_path"]).read_text(encoding="utf-8")
    csp = body.headers.get("content-security-policy", "")
    assert "default-src 'none'" in csp, "HTML 预览必须禁止脚本与外链"
    assert body.headers.get("x-content-type-options") == "nosniff"


def test_reports_api_lists_generated_report(client, isolated_reports):
    from tools import report as rp

    r = rp.generate_report(summary="列表可见")
    data = client.get("/api/reports").json()
    assert any(row["id"] == r["report_id"] for row in data["reports"])
    assert data["count"] >= 1


def test_reports_page_renders_with_sandbox_iframe(client, tmp_db):
    res = client.get("/reports")
    assert res.status_code == 200
    page = res.text
    assert "reports-tbody" in page
    assert "sandbox=" in page, "HTML 报告预览必须用 iframe sandbox 隔离"
    assert "报告" in page


def test_report_detail_has_previous_and_diff(client, isolated_reports):
    from tools import report as rp

    first = rp.generate_report(summary="第一次", alerts=[])
    second = rp.generate_report(
        summary="第二次",
        alerts=[{"product_id": "ecommerce:P1", "severity": "critical", "detail": "新增告警"}],
    )
    detail = client.get(f"/api/reports/{second['report_id']}").json()
    assert detail["previous"]["id"] == first["report_id"]
    assert len(detail["diff"]["new_alerts"]) == 1
    assert detail["diff"]["alert_count_delta"] == 1


def test_backfill_is_idempotent(isolated_reports, tmp_db):
    from tools import report as rp

    isolated_reports.mkdir(parents=True, exist_ok=True)
    (isolated_reports / "report-old-a.md").write_text("# 旧报告 A", encoding="utf-8")
    (isolated_reports / "report-old-b.html").write_text("<html>old</html>", encoding="utf-8")
    first = rp.backfill_reports()
    second = rp.backfill_reports()
    assert first["inserted"] == 2
    assert second["inserted"] == 0, "重复回填不得产生重复记录"


# ---------------------------------------------------------------------------
# P1-2 · HITL 可审计决策状态机
# ---------------------------------------------------------------------------

def test_pending_run_is_persisted_and_restored_after_process_restart(tmp_db):
    """强杀 Web 进程后新建 registry，从 DB 恢复 pending 且 thread_id 一致。"""
    from webapp.hitl import PendingRegistry

    first = PendingRegistry(timeout_minutes=5)
    run = first.add(
        FakeAgent(), "检查 H1",
        [{"severity": "critical", "alert_id": 1, "product_id": "ecommerce:H1"}],
        product_id="ecommerce:H1",
    )
    assert run.thread_id

    restarted = PendingRegistry(timeout_minutes=5)
    assert restarted.list_pending() == []
    restarted.restore_from_db()
    restored = restarted.list_pending()
    assert len(restored) == 1
    assert restored[0].token == run.token
    assert restored[0].thread_id == run.thread_id
    assert restored[0].restored is True


def test_restored_pending_can_be_approved(client, tmp_db):
    """恢复出来的 pending 能真正 approve（不需要原 agent 实例）。"""
    from webapp.hitl import PendingRegistry

    original = PendingRegistry(timeout_minutes=5)
    run = original.add(
        FakeAgent(), "检查 H9",
        [{"severity": "critical", "alert_id": 9, "product_id": "ecommerce:H9"}],
    )
    client.app.state.registry._agent_factory = lambda: FakeAgent()
    client.app.state.registry.restore_from_db()
    res = client.post(
        f"/api/hitl/{run.token}/decision", json={"decision": "approve"}
    )
    assert res.status_code == 200
    rows = tmp_db.execute("SELECT * FROM hitl_pending WHERE token = ?", (run.token,))
    assert rows[0]["status"] == "approved"


def test_decisions_are_audited_with_actor_and_time(client, tmp_db):
    reg = client.app.state.registry
    run = reg.add(
        FakeAgent(), "检查 H2",
        [{"severity": "critical", "alert_id": 7, "product_id": "ecommerce:H2"}],
    )
    res = client.post(
        f"/api/hitl/{run.token}/decision",
        json={"decision": "approve", "decided_by": "web"},
    )
    assert res.status_code == 200
    data = client.get("/api/hitl/decisions").json()
    row = next(d for d in data["decisions"] if d["alert_id"] == 7)
    assert row["decision"] == "approve"
    assert row["decided_by"] == "web"
    assert row["decided_at"]


def test_timeout_reject_is_written_to_db(tmp_db):
    from webapp.hitl import PendingRegistry

    reg = PendingRegistry(timeout_minutes=5)
    reg.add(
        FakeAgent(), "检查 H3",
        [{"severity": "critical", "alert_id": 11, "product_id": "ecommerce:H3"}],
    )
    reg.expire_overdue(now=datetime.now() + timedelta(minutes=10))
    rows = tmp_db.execute("SELECT * FROM alert_decisions")
    assert any(
        r["decided_by"] == "timeout" and r["decision"] == "reject"
        for r in rows
    ), "超时自动拒绝必须落库留痕"


def test_rejecting_critical_does_not_block_same_batch_warning(no_webhook, tmp_db):
    """核心缺陷：一条 critical 被拒，同批 warning 仍须送达。"""
    from test_agent_hitl import build_agent
    from tools.helpers import get_db

    agent = build_agent([
        {"product_id": "ecommerce:H1", "severity": "critical",
         "detail": "暴跌", "alert_type": "price_drop"},
        {"product_id": "ecommerce:H2", "severity": "warning",
         "detail": "小跌", "alert_type": "price_drop"},
    ])
    _answer, pending = agent.run("检查 H1 和 H2")
    assert len(pending) == 1 and pending[0]["severity"] == "critical"
    agent.resume(False)

    logs = get_db().execute("SELECT * FROM notification_logs")
    assert any(r["product_id"] == "ecommerce:H2" for r in logs), "warning 被连坐了"
    assert not any(r["product_id"] == "ecommerce:H1" for r in logs), "被拒的 critical 不应发送"


def test_per_alert_decision_map_is_honoured(no_webhook, tmp_db):
    """按告警粒度决策：显式批准一条 critical 时其余仍按整批结果处理。"""
    from test_agent_hitl import build_agent
    from tools.helpers import get_db

    agent = build_agent([
        {"product_id": "ecommerce:C1", "severity": "critical",
         "detail": "暴跌一", "alert_type": "price_drop"},
        {"product_id": "ecommerce:C2", "severity": "critical",
         "detail": "暴跌二", "alert_type": "version_drop"},
    ])
    _answer, pending = agent.run("两条 critical")
    approved_id = str(pending[0]["alert_id"])
    agent.resume({
        "decision": "reject",
        "alert_decisions": {approved_id: "approve"},
    })
    logs = get_db().execute("SELECT * FROM notification_logs")
    sent_ids = {r["alert_id"] for r in logs}
    assert int(approved_id) in sent_ids
    other = [a["alert_id"] for a in pending if str(a["alert_id"]) != approved_id][0]
    assert other not in sent_ids


def test_agent_resume_accepts_explicit_thread_id(no_webhook, tmp_db):
    """进程重启后用一个全新 Agent 实例 + thread_id 也能恢复 checkpoint。"""
    from test_agent_hitl import build_agent

    agent = build_agent([
        {"product_id": "ecommerce:R1", "severity": "critical",
         "detail": "暴跌", "alert_type": "price_drop"},
    ])
    agent.run("可恢复的检查")
    # P1-3 起 thread_id 由 run_id 派生，不再由任务消息哈希决定。
    thread_id = agent.thread_id
    fresh = build_agent(None)
    answer = fresh.resume(True, thread_id=thread_id, task="可恢复的检查")
    assert "完成" in answer


def test_pending_api_exposes_countdown_impact_and_timeout_consequence(client, tmp_db):
    reg = client.app.state.registry
    reg.add(
        FakeAgent(), "检查 H4",
        [{"severity": "critical", "alert_id": 4, "product_id": "ecommerce:H4"}],
    )
    item = client.get("/api/hitl/pending").json()["pending"][0]
    assert item["created_at"] and item["deadline"]
    assert item["timeout_minutes"] > 0
    assert item["impact"]["critical_count"] == 1
    assert "拒绝" in item["timeout_consequence"]


def test_decision_card_has_no_inline_handlers_and_shows_context():
    app_js = read("webapp/static/app.js")
    assert "onclick=" not in app_js
    assert "data-action" in app_js
    assert "倒计时" in app_js or "countdown" in app_js.lower()
    assert "超时" in app_js
    assert "location.reload" not in app_js, "决策后应内联更新状态而非整页刷新"


# ---------------------------------------------------------------------------
# P1-6 · 前端基础层
# ---------------------------------------------------------------------------

def test_no_inline_onclick_anywhere_in_handwritten_frontend():
    files = sorted((ROOT / "webapp/static").glob("*.js"))
    files += sorted((ROOT / "webapp/templates").glob("*.html"))
    assert files
    for path in files:
        assert "onclick=" not in path.read_text(encoding="utf-8"), path.name


def test_products_js_passes_ids_via_dataset_not_js_string():
    src = read("webapp/static/products.js")
    assert "data-action" in src
    assert "dataset.pid" in src
    assert 'onclick="runCheck' not in src
    assert not re.search(r"onclick=.*esc\(", src), "esc() 结果不得进入 JS 字符串上下文"


def test_malicious_product_id_renders_inert_markup():
    """用真实 JS 渲染一遍恶意 product_id，断言产物里没有可执行事件属性。"""
    node = shutil.which("node")
    if node is None:  # CI 无 node 时降级为纯静态断言
        assert "data-action" in read("webapp/static/products.js")
        return
    script = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const payload = "x');alert(1);//<img src=x onerror=alert(2)>";
const capture = { html: '' };
const el = {
  set innerHTML(v) { capture.html = v; },
  set textContent(v) {},
  get firstElementChild() { return this; },
  addEventListener() {},
};
const ctx = {
  capture,
  document: { getElementById: () => el, addEventListener: () => {} },
  window: { addEventListener: () => {}, removeEventListener: () => {} },
  api: async () => ({ products: [{ product_id: payload, source: 's', metric: 'm', active: true }] }),
  esc: s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c])),
  fmtTime: s => s, sevBadge: s => s, console, setTimeout,
  nextSeq: () => 1, isStale: () => false,
  emptyState: (t, n) => '<tr><td colspan="' + n + '">' + t + '</td></tr>',
  toast: () => {}, withLoading: (b, f) => f(),
  alert: () => { throw new Error('alert executed'); },
};
vm.createContext(ctx);
vm.runInContext(src + '\nloadProducts().then(() => console.log("__OUT__" + capture.html));', ctx);
"""
    proc = subprocess.run(
        [node, "-e", script, str(ROOT / "webapp/static/products.js")],
        capture_output=True, text=True, timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.split("__OUT__", 1)[-1]
    assert "onclick=" not in out.lower()
    assert "&lt;img" in out, "HTML 上下文必须被转义"

    # 真正解析渲染产物：不得出现任何 on* 事件属性，也不得凭空多出 <img> 标签。
    from html.parser import HTMLParser

    class EventAttrFinder(HTMLParser):
        def __init__(self):
            super().__init__()
            self.events: list[tuple[str, str]] = []
            self.tags: list[str] = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)
            self.events += [(tag, k) for k, _ in attrs if k.lower().startswith("on")]

    parser = EventAttrFinder()
    parser.feed(out)
    assert parser.events == [], f"出现可执行事件属性: {parser.events}"
    assert "img" not in parser.tags, "恶意 <img> 没有被引擎当作文本处理"


def test_api_layer_has_timeout_and_race_guard():
    src = read("webapp/static/app.js")
    assert "AbortController" in src
    assert "signal" in src
    assert re.search(r"\bseq\b|requestSeq", src), "轮询需要请求序号丢弃过期响应"
    assert "timeout" in src.lower()


def test_design_tokens_focus_and_motion_present():
    css = read("webapp/static/app.css")
    for token in ("--space-", "--radius-", "--shadow-", "--font-", "--surface-"):
        assert token in css, f"缺少设计 token {token}"
    assert ":focus-visible" in css
    assert "transition" in css
    assert "overflow-x" in css, "375px 不得横向溢出"
    assert "@media (max-width: 420px)" in css


def test_toast_empty_state_and_retry_helpers_exist():
    src = read("webapp/static/app.js")
    assert "function toast(" in src
    assert "function emptyState(" in src
    assert "重试" in read("webapp/static/dashboard.js")


def test_base_template_has_reports_nav_and_toast_root():
    base = read("webapp/templates/base.html")
    assert "/reports" in base
    assert "toast-root" in base
    assert 'rel="icon"' in base


def test_page_scripts_do_not_use_native_alert():
    for path in sorted((ROOT / "webapp/static").glob("*.js")):
        src = path.read_text(encoding="utf-8")
        assert not re.search(r"(?<![\w.])alert\(", src), f"{path.name} 仍在用原生 alert()"


def test_all_handwritten_js_parses():
    node = shutil.which("node")
    if node is None:
        return
    for path in sorted((ROOT / "webapp/static").glob("*.js")):
        proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{path.name}: {proc.stderr}"
