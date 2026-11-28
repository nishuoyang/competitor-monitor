"""产品注册表用例：查询、注册、启停、时序数据。

``/api/products``（页面后盾）与 ``/v1/products``（对外契约）共用这一层，
避免两套校验与两套错误文案。

注册参数的校验（键名、数量、私网 URL）原本在 ``webapp/api.py`` 里，属于
**业务规则**而不是传输细节，所以搬到这里：页面收到 400，API 收到
``INVALID_ARGUMENT``，判定逻辑只有一份。
"""

from __future__ import annotations

import re
from typing import Any

from tools import registry as registry_tools
from tools.helpers import get_db


class ProductNotFound(Exception):
    def __init__(self, product_id: str) -> None:
        self.product_id = product_id
        super().__init__(f"产品不存在: {product_id}")


class InvalidProductArgs(ValueError):
    """注册参数不合法（键名 / 数量 / 私网 URL / source 未知）。"""


_ARGS_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_URL_LIKE_KEY = re.compile(r"(^|_)(url|uri|host|endpoint|feed_url)($|_)", re.I)


def validate_args(args: dict[str, Any] | None) -> None:
    """P2-4：产品注册参数不得夹带私网/元数据 URL 或异常结构。"""
    if not args:
        return
    if len(args) > 20:
        raise InvalidProductArgs("args 参数过多（上限 20 个键）")
    for key, value in args.items():
        if not isinstance(key, str) or not _ARGS_KEY.match(key):
            raise InvalidProductArgs(f"args 参数键名不合法: {key!r}")
        if isinstance(value, str) and _URL_LIKE_KEY.search(key):
            from collectors.base import CollectorError
            from collectors.web_utils import validate_http_url

            try:
                validate_http_url(value)
            except CollectorError as exc:
                raise InvalidProductArgs(
                    f"args 参数 {key} 不是安全 URL: {exc}"
                ) from exc


class ProductService:
    """产品注册表的读写入口。"""

    def list(self, active_only: bool = False) -> list[dict[str, Any]]:
        return get_db().list_products(active_only=active_only)

    def find(self, product_id: str) -> dict[str, Any] | None:
        for product in self.list(active_only=False):
            if product["product_id"] == product_id:
                return product
        return None

    def require(self, product_id: str) -> dict[str, Any]:
        product = self.find(product_id)
        if product is None:
            raise ProductNotFound(product_id)
        return product

    def register(
        self,
        product_id: str,
        source: str,
        metric: str,
        args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if ":" not in product_id:
            raise InvalidProductArgs(
                "product_id 应形如 source:xxx（如 github:facebook/react）"
            )
        validate_args(args)
        try:
            return registry_tools.register_product(product_id, source, metric, args)
        except ValueError as exc:
            raise InvalidProductArgs(str(exc)) from exc

    def deactivate(self, product_id: str) -> dict[str, Any]:
        self.require(product_id)
        return registry_tools.unregister_product(product_id)

    def reactivate(self, product_id: str) -> dict[str, Any]:
        row = self.require(product_id)
        get_db().upsert_product(product_id, row["source"], row["args"], row["metric"])
        return {"active": True, "product_id": product_id}

    def series(self, product_id: str, days: int = 30) -> dict[str, Any]:
        row = self.require(product_id)
        db = get_db()
        metric = row["metric"]
        points = db.query_raw(product_id, metric, days)
        baseline = db.get_baseline(product_id, metric, days)
        return {
            "product_id": product_id,
            "metric": metric,
            "points": [
                {"collected_at": p["collected_at"], "value": p["value"]}
                for p in points
            ],
            "baseline": baseline["value"] if baseline else None,
        }

    @staticmethod
    def check_task(product: dict[str, Any]) -> str:
        """CLI / Web 共用的标准巡检任务文案。"""
        from scheduler.job import build_check_task

        return build_check_task(product)
