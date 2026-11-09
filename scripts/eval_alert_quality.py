"""P1-5: golden-set 回放，量化均值基线与 EWMA 的误报/漏报。

不依赖 LLM、不访问网络。可复跑：

    python -m scripts.eval_alert_quality

输出 precision / recall / false_positive_rate，用来说明「大促降价不是异常」
这类业务含义，以及为什么新策略要作为可选 mode 灰度而不是推翻既有均值语义。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.baseline import _ewma, compare_metrics

GOLDEN_SET = Path(__file__).with_name("golden_set.json")


def _metrics(counts: dict[str, int]) -> dict[str, Any]:
    tp, fp, fn, tn = counts["tp"], counts["fp"], counts["fn"], counts["tn"]
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "false_positive_rate": round(fpr, 4),
        "true_positive": tp, "false_positive": fp,
        "false_negative": fn, "true_negative": tn,
    }


def evaluate(path: Path | None = None) -> dict[str, Any]:
    """Replay the labelled set under both baseline strategies."""
    data = json.loads(Path(path or GOLDEN_SET).read_text(encoding="utf-8"))
    threshold = float(data.get("threshold", 0.1))
    cases = data["cases"]
    report: dict[str, Any] = {"cases": len(cases), "threshold": threshold}

    for mode in ("mean", "ewma"):
        counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
        for case in cases:
            series = [float(v) for v in case["series"]]
            baseline = (
                _ewma(series) if mode == "ewma" else sum(series) / len(series)
            )
            predicted = compare_metrics(
                float(case["current"]), baseline, threshold=threshold
            )["is_anomaly"]
            actual = case["label"] == "anomaly"
            if predicted and actual:
                counts["tp"] += 1
            elif predicted and not actual:
                counts["fp"] += 1
            elif not predicted and actual:
                counts["fn"] += 1
            else:
                counts["tn"] += 1
        report[mode] = _metrics(counts)
    return report


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
