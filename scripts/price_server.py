"""ecommerce_http 数据源的最小价格端点服务。

契约（项目所期望的接口）:
    GET /products/{sku}/price
    -> {"price": 123.45, "currency": "CNY"}

每次请求都从 CSV 文件读取价格，因此更新 CSV 后价格立即生效
（无需重启）。

用法（P2-4: 默认只绑 127.0.0.1，不对外暴露）:
    python scripts/price_server.py                  # 默认 127.0.0.1:8000
    python scripts/price_server.py --port 9000
    python scripts/price_server.py --csv my_prices.csv
    python scripts/price_server.py --bind-all      # 显式绑定 0.0.0.0（仅限受信任网络）

CSV 格式（必须有表头行）:
    sku,price,currency
    P1001,99.9,CNY
    P1002,12.5,USD
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse


def load_prices(csv_path: str) -> dict[str, tuple[float, str]]:
    """Read sku -> (price, currency) from the CSV file."""
    prices: dict[str, tuple[float, str]] = {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            sku = row["sku"].strip()
            prices[sku] = (float(row["price"]), row.get("currency", "CNY").strip())
    return prices


def make_handler(csv_path: str) -> type[BaseHTTPRequestHandler]:
    class PriceHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlparse(self.path).path
            parts = path.strip("/").split("/")
            # Expect /products/{sku}/price
            if len(parts) == 3 and parts[0] == "products" and parts[2] == "price":
                sku = parts[1]
                try:
                    price, currency = load_prices(csv_path).get(sku, (None, None))
                except (FileNotFoundError, KeyError, ValueError) as e:
                    self.send_error(500, f"price csv error: {e}")
                    return
                if price is None:
                    self.send_error(404, f"sku {sku} not found")
                    return
                body = json.dumps({"price": price, "currency": currency}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404, f"expected /products/{'{sku}'}/price")

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write(f"[price-server] {fmt % args}\n")

    return PriceHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Minimal price endpoint for competitor-monitor")
    parser.add_argument("--csv", default="prices.csv", help="CSV file with sku,price,currency")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default loopback only)")
    parser.add_argument(
        "--bind-all", action="store_true",
        help="opt in to 0.0.0.0; only use on a trusted network",
    )
    args = parser.parse_args()

    host = "0.0.0.0" if args.bind_all else args.host
    if args.bind_all:
        print("[price-server] WARNING: binding 0.0.0.0 exposes this mock to the network",
              file=sys.stderr)
    server = HTTPServer((host, args.port), make_handler(args.csv))
    print(f"price server on http://{host}:{args.port} (prices from {args.csv})")
    print('try: curl "http://localhost:%d/products/P1001/price"' % args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
