"""Registry tool tests: register/list/unregister, source validation."""

from __future__ import annotations

import pytest

from tools.registry import list_products, register_product, unregister_product


def test_register_product(tmp_db):
    r = register_product(
        "github:facebook/react", "github", "latest_version",
        {"owner": "facebook", "repo": "react"},
    )
    assert r["registered"] is True
    rows = tmp_db.list_products()
    assert len(rows) == 1
    assert rows[0]["product_id"] == "github:facebook/react"
    assert rows[0]["args"] == {"owner": "facebook", "repo": "react"}


def test_register_invalid_source(tmp_db):
    with pytest.raises(ValueError, match="Unknown collector source"):
        register_product("x", "bogus", "m")


def test_register_upserts(tmp_db):
    register_product("p", "ecommerce_demo", "price")
    register_product("p", "ecommerce_demo", "price")  # same id -> update
    assert len(tmp_db.list_products()) == 1


def test_unregister_pauses_but_keeps_row(tmp_db):
    register_product("p", "ecommerce_demo", "price")
    unregister_product("p")
    assert tmp_db.list_products(active_only=True) == []  # gone from active
    rows = tmp_db.list_products(active_only=False)
    assert len(rows) == 1 and rows[0]["active"] == 0  # kept, paused


def test_list_products(tmp_db):
    register_product("a", "ecommerce_demo", "price")
    register_product("b", "ecommerce_demo", "price")
    r = list_products()
    assert r["count"] == 2
    assert {p["product_id"] for p in r["products"]} == {"a", "b"}
