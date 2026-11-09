# Product Feed / Sitemap / JSON-LD 实现计划

> **实施状态（2026-11-09 核对）：已交付。** 下方复选框是当时的实施过程记录，未勾选不代表功能缺失；真实完成度以 `docs/project-overview.md` 与 `python -m pytest` 为准。

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 增加官方商品 Feed、Sitemap 商品页发现和页面 JSON-LD 价格采集能力，并接入现有 Agent 工具链。

**架构：** Feed 与 JSON-LD 各自作为单观测 Collector；Sitemap 仅作为商品 URL 发现工具，不写 `raw_data`。所有输出保持 `{"product_id", "metric", "value", "collected_at"}` 格式，网络请求复用 tenacity 三次退避。

**技术栈：** Python 标准库 `csv/json/xml/html.parser`、requests、tenacity、pytest。

---

## 文件结构

- 创建 `collectors/web_utils.py`：HTTP URL 校验与统一文本下载。
- 创建 `collectors/product_feed_collector.py`：CSV/JSON/XML feed 解析与按 SKU 取价。
- 创建 `collectors/jsonld_collector.py`：商品页 JSON-LD 提取与 Offer 解析。
- 创建 `collectors/sitemap.py`：sitemap/urlset 与 sitemapindex 递归发现。
- 创建 `tools/product_web.py`：三个 LLM 工具及 `TOOL_SPECS`。
- 修改 `tools/collector.py`：公开共享 observation 存储函数。
- 修改 `collectors/base.py`：注册两个新 Collector。
- 修改 `tools/registry.py`：注册表 source enum 增加两个新来源。
- 修改 `agent/core.py`：工具分发与工具描述注册。
- 修改 `agent/prompts.py`：说明新工具的选择规则。
- 创建 `tests/test_product_feed_collector.py`：Feed 解析和取值测试。
- 创建 `tests/test_jsonld_collector.py`：JSON-LD 与 Offer 提取测试。
- 创建 `tests/test_sitemap.py`：Sitemap 与嵌套索引测试。
- 修改 `tests/test_collectors.py`：工厂注册新来源。
- 修改 `README.md`：列出新数据源和工具。

## 任务 1：统一网络与存储辅助

**文件：**
- 创建：`collectors/web_utils.py`
- 修改：`tools/collector.py`
- 测试：`tests/test_product_feed_collector.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_feed_rejects_non_http_url():
    from collectors.web_utils import fetch_text

    with pytest.raises(CollectorError, match="http"):
        fetch_text("file:///etc/passwd")
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_product_feed_collector.py::test_feed_rejects_non_http_url -q`

预期：FAIL，`web_utils` 不存在。

- [ ] **步骤 3：编写最少实现代码**

```python
def validate_http_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CollectorError(f"URL must use http/https: {url!r}")
    return url


@retry(...)
def fetch_text(url: str, timeout: int = 15) -> str:
    validate_http_url(url)
    response = requests.get(url, headers={"User-Agent": "competitor-monitor"}, timeout=timeout)
    response.raise_for_status()
    return response.text
```

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_product_feed_collector.py::test_feed_rejects_non_http_url -q`

预期：PASS。

## 任务 2：官方 Feed Collector

**文件：**
- 创建：`collectors/product_feed_collector.py`
- 测试：`tests/test_product_feed_collector.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_csv_feed_collects_price():
    rows = parse_product_feed(
        "sku,title,price,currency,availability\nP1001,旗舰版,99.90,CNY,in_stock\n",
        "https://shop.example/feed.csv",
        "auto",
    )
    assert rows[0] == {
        "sku": "P1001",
        "title": "旗舰版",
        "price": 99.9,
        "currency": "CNY",
        "availability": "in_stock",
        "url": None,
        "updated_at": None,
    }
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_product_feed_collector.py::test_csv_feed_collects_price -q`

预期：FAIL，解析函数不存在。

- [ ] **步骤 3：编写最少实现代码**

实现 `ProductFeedCollector(source="ecommerce_feed")`、格式自动检测、常见字段别名、CSV/JSON/XML 解析、SKU 匹配和数值价格提取。

```python
def parse_product_feed(content: str, feed_url: str, format: str = "auto") -> list[dict]:
    fmt = detect_feed_format(content, feed_url, format)
    if fmt == "csv":
        return [_normalize_feed_row(row) for row in csv.DictReader(io.StringIO(content))]
    if fmt == "json":
        return [_normalize_feed_row(row) for row in _json_rows(content)]
    return [_normalize_feed_row(row) for row in _xml_rows(content)]
```

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_product_feed_collector.py -q`

预期：所有 Feed 测试 PASS。

## 任务 3：JSON-LD Collector

**文件：**
- 创建：`collectors/jsonld_collector.py`
- 测试：`tests/test_jsonld_collector.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_jsonld_price_and_sku():
    html = '''
    <script type="application/ld+json">
    {"@type":"Product","sku":"P1001","name":"旗舰版",
     "offers":{"price":"99.90","priceCurrency":"CNY",
               "availability":"https://schema.org/InStock"}}
    </script>
    '''
    obs = JsonLdProductCollector().parse_page(html, "https://shop.example/p/1001")
    assert obs["product_id"] == "ecommerce:P1001"
    assert obs["value"] == 99.9
    assert obs["extras"]["currency"] == "CNY"
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_jsonld_collector.py::test_jsonld_price_and_sku -q`

预期：FAIL，Collector 不存在。

- [ ] **步骤 3：编写最少实现代码**

使用 `HTMLParser` 提取脚本内容，递归展开 `@graph`/列表，处理 `Product`、`Offer`、`AggregateOffer`、字符串数值和 availability URL。

```python
def parse_page(self, html: str, url: str, sku: str | None = None) -> dict:
    products = extract_jsonld_products(html)
    product, offer = select_product_offer(products)
    resolved_sku = sku or product.get("sku") or product.get("gtin13")
    return build_price_observation(resolved_sku, url, product, offer)
```

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_jsonld_collector.py -q`

预期：所有 JSON-LD 测试 PASS。

## 任务 4：Sitemap 商品页发现

**文件：**
- 创建：`collectors/sitemap.py`
- 测试：`tests/test_sitemap.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_sitemap_filters_product_urls(monkeypatch):
    xml = """<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://shop.example/products/P1001</loc></url>
      <url><loc>https://shop.example/about</loc></url>
    </urlset>"""
    monkeypatch.setattr("collectors.sitemap.fetch_text", lambda url: xml)
    result = discover_sitemap_urls("https://shop.example/sitemap.xml", "/products/")
    assert result["urls"] == ["https://shop.example/products/P1001"]
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_sitemap.py::test_sitemap_filters_product_urls -q`

预期：FAIL，模块不存在。

- [ ] **步骤 3：编写最少实现代码**

```python
def discover_sitemap_urls(sitemap_url: str, url_contains: str | None = None,
                          limit: int = 100, max_sitemaps: int = 20) -> dict:
    # 递归处理 sitemapindex，收集 urlset/loc/lastmod，过滤并限制数量。
```

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_sitemap.py -q`

预期：所有 Sitemap 测试 PASS。

## 任务 5：工具、Agent 和注册表接入

**文件：**
- 创建：`tools/product_web.py`
- 修改：`collectors/base.py`
- 修改：`tools/registry.py`
- 修改：`agent/core.py`
- 修改：`agent/prompts.py`
- 测试：`tests/test_collectors.py`

- [ ] **步骤 1：编写失败测试**

```python
def test_factory_registers_all_sources():
    sources = {cls.source for cls in _collector_classes()}
    assert {"ecommerce_feed", "ecommerce_jsonld"} <= sources
```

- [ ] **步骤 2：运行测试验证失败**

运行：`pytest tests/test_collectors.py::test_factory_registers_all_sources -q`

预期：FAIL，缺少新 source。

- [ ] **步骤 3：编写最少实现代码**

新增三个工具：

```python
collect_feed_price(sku, feed_url, format="auto", store=True)
collect_jsonld_price(url, sku=None, store=True)
discover_sitemap_urls(sitemap_url, url_contains=None, limit=100)
```

在 `_TOOL_FUNCTIONS`、`_build_tools()` 和 registry enum 中注册。Sitemap 仅作为发现工具。

- [ ] **步骤 4：运行测试验证通过**

运行：`pytest tests/test_collectors.py tests/test_registry.py -q`

预期：PASS。

## 任务 6：文档与完整验证

**文件：**
- 修改：`README.md`
- 测试：全部本地测试

- [ ] **步骤 1：更新 README**

列出 `ecommerce_feed`、`ecommerce_jsonld` 和 sitemap 发现能力，更新工具数量。

- [ ] **步骤 2：运行定向测试**

运行：`pytest tests/test_product_feed_collector.py tests/test_jsonld_collector.py tests/test_sitemap.py tests/test_collectors.py tests/test_registry.py -q`

预期：全部 PASS。

- [ ] **步骤 3：运行完整本地测试**

运行：`pytest -q`

预期：本次新增测试全部 PASS；若硬编码日期测试仍失败，单独报告为既有问题。

- [ ] **步骤 4：静态检查**

运行：`python -m compileall -q agent collectors scheduler storage tools webapp main.py config.py tests`

预期：exit 0。
