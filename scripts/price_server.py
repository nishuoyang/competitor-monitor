"""Minimal price endpoint server for the ecommerce_http source.

Contract (what the project expects):
    GET /products/{sku}/price
    -> {"price": 123.45, "currency": "CNY"}

Prices are read from a CSV file on every request, so updating the CSV
changes prices immediately (no restart needed).

Usage:
    python scripts/price_server.py                  # default port 8000
    python scripts/price_server.py --port 9000
    python scripts/price_server.py --csv my_prices.csv

CSV format (header row required):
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
    args = parser.parse_args()

    server = HTTPServer(("0.0.0.0", args.port), make_handler(args.csv))
    print(f"price server on http://localhost:{args.port} (prices from {args.csv})")
    print('try: curl "http://localhost:%d/products/P1001/price"' % args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
