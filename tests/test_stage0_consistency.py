"""阶段 0 特征测试：面试叙事一致性、仓库可展示性、演示路径断点。

对应 docs/optimization-plan.md「四、优化项」P0-1 / P0-2 / P0-3 的「可验证效果」。
本文件先于实现落地：修改前的失败即是缺陷的特征化，修改后必须全绿。

设计原则：文档一致性断言不做「自证式」检查——所有被引用的代码符号、
测试函数、文件路径都必须真实存在，删掉生产代码或改名会让本文件变红。
"""

from __future__ import annotations

import ast
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _render_template(name: str, **context) -> str:
    """渲染报告模板但不落盘，避免测试产生临时产物。"""
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(str(ROOT / "templates")),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    return env.get_template(name).render(**context)


def _config_getenv_defaults() -> dict[str, object]:
    """从 config.py 的 AST 读取 os.getenv(key, default) 默认值，不 import config。

    不 import 是为了避开 load_dotenv() 读取本机 .env，保证测的是「干净 clone」
    环境下的默认值。
    """
    tree = ast.parse(read("config.py"))
    out: dict[str, object] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "getenv"):
            continue
        if len(node.args) < 2:
            continue
        key, default = node.args[0], node.args[1]
        if isinstance(key, ast.Constant) and isinstance(default, ast.Constant):
            out[str(key.value)] = default.value
    return out


# ---------------------------------------------------------------------------
# P0-3 · 演示路径断点（先补测试，再改实现）
# ---------------------------------------------------------------------------

def test_task_alone_triggers_check(monkeypatch):
    """`--task` 单独使用必须真正进入巡检，而不是落到 Nothing to do。"""
    import agent.core as core
    import main

    captured: dict[str, str] = {}

    class FakeAgent:
        def run(self, message):
            captured["message"] = message
            return "巡检完成", []

    monkeypatch.setattr(core, "Agent", FakeAgent)
    monkeypatch.setattr("sys.argv", ["main.py", "--task", "检查 P1001 的价格"])
    assert main.main() == 0
    assert captured["message"] == "检查 P1001 的价格"


def test_register_error_hint_is_copy_pasteable(monkeypatch, tmp_db):
    """scheduler/job.py 的 --register 报错示例必须能被 parse_args 直接解析。

    原示例传了 4 个位置参数而 --register 是 nargs=3，照抄必然 SystemExit(2)。
    """
    import main
    from scheduler.job import register_jobs

    with pytest.raises(ValueError, match="No active products") as excinfo:
        register_jobs(object(), interval_minutes=0)

    hint = str(excinfo.value)
    assert "e.g. " in hint
    command = hint.split("e.g. ", 1)[1].strip()
    argv = shlex.split(command)
    assert argv[:2] == ["python", "main.py"]

    monkeypatch.setattr("sys.argv", argv[1:])
    args = main.parse_args()
    assert args.register is not None and len(args.register) == 3
    assert json.loads(args.product_args)  # 第 4 段必须是 --product-args 的 JSON


def test_env_example_matches_config_defaults():
    """`.env.example` 的模型/端点默认值必须与 config.py 一致。

    否则「带 .env」与「不带 .env」行为不同，干净 clone 会连到错误的 provider。
    """
    example: dict[str, str] = {}
    for line in read(".env.example").splitlines():
        m = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line.strip())
        if m:
            example[m.group(1)] = m.group(2).strip()

    defaults = _config_getenv_defaults()
    for key in ("OPENAI_MODEL", "OPENAI_BASE_URL"):
        assert key in example and key in defaults
        assert example[key] == defaults[key], (
            f".env.example 的 {key}={example[key]!r} 与 config.py 默认值 "
            f"{defaults[key]!r} 不一致"
        )


def test_products_js_chart_scope_and_single_resize_listener():
    """chart 必须在 if 块外声明，且 resize 监听不能随每次展开重复注册。"""
    src = read("webapp/static/products.js")
    decl = re.search(r"\blet\s+chart\s*=\s*null", src)
    assert decl, "chart 需在 if 块外声明，否则无数值数据时 resize 回调抛 ReferenceError"
    assert decl.start() < src.index("if (numeric.length >= 2)"), "声明必须落在分支外"
    assert "const chart =" not in src, "块内 const 声明是原始缺陷"
    assert "removeEventListener" in src, "重复展开会叠加 resize 监听"
    assert "dispose()" in src, "展开新产品前应释放旧 ECharts 实例"

    node = shutil.which("node")
    if node:
        proc = subprocess.run(
            [node, "--check", str(ROOT / "webapp/static/products.js")],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr


def test_base_html_has_viewport_and_responsive_css():
    """375px 视口必须生效：viewport meta + 真实存在的窄屏媒体查询。"""
    html = read("webapp/templates/base.html")
    assert re.search(
        r'<meta\s+name="viewport"\s+content="width=device-width[^\"]*"', html
    ), "缺 viewport 会让两段媒体查询在移动端完全失效"
    css = read("webapp/static/app.css")
    assert "@media (max-width: 700px)" in css


def test_report_md_renders_none_as_default_not_literal():
    """scope=None / 字段为 None 时不得渲染出字面量 None。"""
    text = _render_template(
        "report.md.j2",
        generated_at="2026-11-09 12:00:00",
        scope=None,
        report_source=None,
        summary="巡检完成",
        checks=[{
            "product_id": "p", "metric": "m", "current": None,
            "baseline": None, "deviation": None, "status": None,
        }],
        alerts=[],
        findings=[],
    )
    assert "None" not in text, "Jinja default() 对 None 无效，会渲染成 '- 巡检范围: None'"
    assert "例行巡检" in text


@pytest.mark.parametrize(
    "status, expected_class",
    [
        ("ANOMALY", "status-anomaly"),
        ("ok", "status-ok"),
        ("unknown", "status-unknown"),
        ("", "status-unknown"),
        (None, "status-unknown"),
    ],
)
def test_report_html_status_color_is_three_way(status, expected_class):
    """未判定/未知状态必须显中性色，不能被一律渲染成绿色成功。"""
    text = _render_template(
        "report.html.j2",
        generated_at="2026-11-09 12:00:00",
        scope="p",
        summary="x",
        checks=[{"product_id": "p", "metric": "m", "status": status}],
        alerts=[],
        findings=[],
    )
    status_cells = re.findall(r'<td class="(status-[a-z]+)"[^>]*>([^<]*)</td>', text)
    assert status_cells, "检查明细状态列缺失"
    assert status_cells[0][0] == expected_class
    assert "None" not in status_cells[0][1]
    assert ".status-unknown" in text, "中性状态需要有对应样式定义"


# ---------------------------------------------------------------------------
# P0-1 · 面试叙事 ↔ 代码 / 文档一致性
# ---------------------------------------------------------------------------

def test_notifier_tools_are_invisible_in_real_code():
    """叙事的地基：通知工具确实不在两个分发点里（不是靠文档嘴上说）。"""
    from agent.core import _TOOL_FUNCTIONS, _build_tools

    spec_names = {s["function"]["name"] for s in _build_tools()}
    assert "send_webhook_alert" not in spec_names
    assert "send_console_alert" not in spec_names
    assert "send_webhook_alert" not in _TOOL_FUNCTIONS
    assert "send_console_alert" not in _TOOL_FUNCTIONS
    assert len(spec_names) == 19, "LLM 可见工具数变化时需同步 README / AGENTS / CLAUDE"


def test_prompt_has_no_relic_soft_constraint():
    """prompt 不应再点名两个 LLM 根本看不到的通知工具。"""
    src = read("agent/prompts.py")
    assert "NEVER call send_console_alert" not in src
    assert "send_webhook_alert" not in src
    assert "create_alert" in src  # 仍保留「你的工作止于 create_alert」的边界说明


def test_interview_talk_has_no_stale_claim_and_resolvable_references():
    """Q1–Q4 每条引用的代码符号与测试函数必须真实存在。"""
    talk = read("docs/interview-talk.md")
    assert "确实在 `_build_tools()` 中" not in talk
    assert "当前代码里 `notifier_tools` 确实" not in talk
    for question in ("Q1", "Q2", "Q3", "Q4"):
        assert f"### {question}:" in talk, f"缺少 {question} 的可验证定位"
        segment = talk.split(f"### {question}:", 1)[1].split("### ", 1)[0]
        assert "代码定位" in segment, f"{question} 缺少代码定位"
        assert "回归测试" in segment, f"{question} 缺少回归测试"

    # 所有被引用的源码文件必须真实存在
    for path in re.findall(r"`([\w/]+\.py)`", talk):
        assert (ROOT / path).exists(), f"叙事引用了不存在的文件 {path}"

    # 所有被引用的测试函数必须真实存在（删掉生产测试会让本断言变红）
    refs = re.findall(r"`(tests/[\w]+\.py)::(test_\w+)`", talk)
    assert len(refs) >= 4, "Q1–Q4 每条需引用至少一个真实回归测试"
    for path, name in refs:
        assert (ROOT / path).exists(), f"叙事引用了不存在的测试文件 {path}"
        assert re.search(rf"def {name}\b", read(path)), (
            f"叙事引用了不存在的测试 {path}::{name}"
        )

    # 叙事提到的关键代码符号必须仍在生产代码中
    for path, symbol in (
        ("agent/core.py", "_build_tools"),
        ("agent/core.py", "_TOOL_FUNCTIONS"),
        ("agent/core.py", "_notify"),
        ("agent/prompts.py", "SYSTEM_PROMPT"),
    ):
        assert symbol in read(path), f"叙事引用了 {path} 中不存在的符号 {symbol}"


def test_explanation_spec_status_matches_delivered_state():
    text = read("docs/superpowers/specs/2026-09-14-alert-explanation-design.md")
    assert "状态：待评审" not in text
    assert "状态：已交付" in text


def test_plans_declare_delivered_status():
    """历史 plan 的未勾选复选框必须带状态说明，不能让人误读成功能未实现。"""
    plans = sorted((ROOT / "docs/superpowers/plans").glob("*.md"))
    assert plans
    for plan in plans:
        text = plan.read_text(encoding="utf-8")
        assert "实施状态" in text, f"{plan.name} 缺少实施状态说明"


def test_doc_test_counts_share_one_baseline():
    """所有入口文档必须引用同一个实跑基线，杜绝 229 / 237 之类的漂移。"""
    overview = read("docs/project-overview.md")
    m = re.search(r"(\d+)\s+passed,\s*(\d+)\s+deselected", overview)
    assert m, "project-overview.md 必须记录实跑基线行"
    local, network = int(m.group(1)), int(m.group(2))
    assert f"{local} 项默认本地测试和 {network} 项网络测试" in overview

    for rel in (
        "README.md", "AGENTS.md", "CLAUDE.md",
        "docs/usage-guide.md", "docs/workflow.md",
    ):
        text = read(rel)
        found = re.findall(r"(\d+)\s*项(?:默认)?本地测试", text)
        assert found, f"{rel} 缺少本地测试数"
        assert all(int(n) == local for n in found), (
            f"{rel} 测试数漂移: {found} != {local}"
        )
        assert "229" not in text and "237 项" not in text

    readme = read("README.md")
    assert f"{local + network} 项：{local} 项本地 + {network} 项网络测试" in readme


def test_notification_upgrade_report_marks_pre_fix_state():
    text = read("docs/notification-system-upgrade.md")
    assert "当前实现中，`send_webhook_alert`" not in text


# ---------------------------------------------------------------------------
# P0-2 · 仓库可展示
# ---------------------------------------------------------------------------

def test_requirements_locked_and_include_pytest():
    lines = [
        line.strip()
        for line in read("requirements.txt").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines
    assert all("==" in line for line in lines), "依赖需锁定精确版本，禁止裸 >="
    assert any(line.lower().startswith("pytest==") for line in lines), (
        "README 让用户 install -r requirements.txt 后直接跑 pytest"
    )


def test_license_exists():
    license_text = read("LICENSE")
    assert "MIT License" in license_text
    assert "Copyright" in license_text


def test_readme_has_clickable_ci_badge_and_quickstart():
    readme = read("README.md")
    assert "https://github.com/nishuoyang/competitor-monitor/actions/workflows/ci.yml" in readme
    assert "pip install -r requirements.txt" in readme
    assert "python -m pytest" in readme
    assert "python main.py --serve" in readme
    assert "docs/assets/architecture.svg" in readme


def test_architecture_diagram_is_committable():
    """首屏架构图必须是可入库的矢量文本，而不是本地绝对路径的二进制截图。"""
    svg = read("docs/assets/architecture.svg")
    assert svg.lstrip().startswith("<svg")
    assert "fetch_analyze" in svg
    assert "notify" in svg
    assert "E:\\" not in svg and "E:/" not in svg


def test_gitignore_covers_tool_caches():
    gi = read(".gitignore")
    for entry in (".claude/", ".superpowers/", ".workbuddy/", ".codex/", ".agents"):
        assert entry in gi, f".gitignore 缺少 {entry}"
