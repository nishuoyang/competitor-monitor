"""解释渲染测试。"""

from explain import render


def test_renders_facts_and_inference():
    block = render.render_explanation({
        "facts": [{"text": "13 条差评提到登录失败", "evidence_index": 0}],
        "inference": "可能与新版登录改动有关",
    })
    assert "🔍 事实" in block
    assert "- 13 条差评提到登录失败" in block
    assert "💡 推断（未经证实）" in block
    assert "可能与新版登录改动有关" in block


def test_none_renders_empty_string():
    assert render.render_explanation(None) == ""
    assert render.render_explanation({}) == ""


def test_inference_only_skips_facts_header():
    block = render.render_explanation({"facts": [], "inference": "只有推断"})
    assert "🔍 事实" not in block
    assert "只有推断" in block
