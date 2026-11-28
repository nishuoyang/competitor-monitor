"""把 ``/openapi.json`` 快照写到 ``tests/fixtures/openapi.json``。

接口契约变更后显式重跑本脚本并提交 diff——``test_api_openapi_snapshot.py``
会拦住静默漂移。

    python -m scripts.dump_openapi
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.app import create_app  # noqa: E402  (需要先修好 sys.path)


def main() -> None:
    document = create_app().openapi()
    target = ROOT / "tests" / "fixtures" / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {target.relative_to(ROOT)} ({len(document['paths'])} paths)")


if __name__ == "__main__":
    main()
