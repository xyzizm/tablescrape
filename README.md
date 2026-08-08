# TableScrape

[![CI](https://github.com/xyzizm/tablescrape/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzizm/tablescrape/actions/workflows/ci.yml) [![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE) [![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

Point it at a website with a JSON config, get a spreadsheet. No Python written per site.

Handles pagination, messy price formats, duplicate rows, and the polite-crawling rules that keep you from getting blocked.

---

## Quick start

```bash
pip install -r requirements.txt
python3 run.py examples/shop.json
```

Output:

```
Scraping https://example-shop.test/catalog
  page 1: 24 row(s)
  page 2: 24 row(s)
  page 3: 11 row(s)
  removed 2 duplicate row(s)
Wrote 57 row(s) to catalog.xlsx
```

---

## Config

```json
{
  "start_url": "https://shop.example/catalog",
  "row_selector": ".product-card",

  "fields": {
    "name":  { "selector": "h3.title" },
    "price": { "selector": ".price", "transform": "number" },
    "link":  { "selector": "a", "attribute": "href", "absolute": true }
  },

  "next_page_selector": "a.pagination-next",
  "max_pages": 20,
  "dedupe_on": ["link"],

  "output": { "type": "xlsx", "path": "catalog.xlsx" }
}
```

`row_selector` picks the repeating element. Every selector inside `fields` is relative to it.

### Field options

| key | meaning |
|---|---|
| `selector` | CSS selector inside the row. Omit to use the row itself. |
| `attribute` | read an attribute (`href`, `src`, `data-id`) instead of text |
| `transform` | see below, default `text` |
| `absolute` | turn a relative URL into a full one |
| `default` | value when nothing matched |

### Transforms

| name | does |
|---|---|
| `text` | collapse whitespace (default) |
| `number` | pull a float out of messy text |
| `int` | same, as a whole number |
| `digits` | keep digits only — phone numbers, article codes |
| `lower` / `upper` | case |

`number` copes with the formats that actually appear in the wild:

| input | output |
|---|---|
| `89 990,50 ₽` | `89990.5` |
| `$1,234.56` | `1234.56` |
| `от 500 руб.` | `500.0` |
| `нет в наличии` | `None` |

Empty stays empty. A missing price becomes `None`, never a misleading `0`.

### Parser

Leave `parser` out of the config and the best installed parser is used. There
is nothing to configure for this to work.

```bash
pip install lxml    # optional
```

With lxml present, parsing is about 25% faster, which comes out at roughly 10%
off a full scrape — selector matching and field extraction take the rest of the
time and are identical either way. On malformed markup both parsers recover
equally well. A worthwhile margin, not a transformative one, which is why lxml
is not a hard dependency: it needs a compiled extension, and that is a bad
trade for 10% when no wheel exists for your platform.

Setting `"parser": "lxml"` explicitly makes it required — the job stops at
config load if it is missing, instead of silently running slower than the
config claims.

### Output

| type | options |
|---|---|
| `csv` | `delimiter`, `encoding` — writes a BOM so Excel reads Cyrillic correctly |
| `xlsx` | `sheet_name`, `freeze_header` — bold header, auto column widths |
| `json` | `indent` |

### Fetch options

```json
"fetch": {
  "delay": 1.5,
  "respect_robots": true,
  "max_retries": 3,
  "user_agent": "MyBot/1.0",
  "headers": { "Accept-Language": "ru-RU" }
}
```

---

## Polite by default

This is the part that decides whether a scraper survives past the first run.

- **robots.txt is honoured.** Disallowed URLs are skipped with a log line. Set `respect_robots: false` only for a site you own or have written permission for.
- **A delay between requests**, and if the site publishes `Crawl-delay`, the larger value wins.
- **Retries with exponential backoff** on 429 and 5xx, and `Retry-After` is obeyed when the server sends it.
- **404 and 403 are not retried** — they will not improve by asking again.

---

## Architecture

```
fetcher.py     getting pages politely     get(url) -> html | None
extractor.py   html -> rows               pure functions of (element, spec)
writers.py     rows -> file               write(rows, path) -> int
app.py         wiring                     thin by design
```

**Adding anything is one function or class plus one registry line.**

A new transform:

```python
def _t_slug(value): return _t_text(value).lower().replace(" ", "-")

TRANSFORMS["slug"] = _t_slug   # usable in config immediately
```

A new output format: one class with `write()`, one line in `WRITERS`. Nothing else changes.

Extraction is a pure function of `(element, spec)` — no network, no files. Every transform is tested against a two-line HTML fragment.

---

## Tests

```bash
python3 tests/test_tablescrape.py
```

84 tests: transforms against real-world price formats, extraction edge cases, pagination behaviour, writer output, parser selection, config validation. The parser tests assert both parsers produce identical rows, so lxml being installed or not cannot change results.

### Bugs found by probing the first version

Each is now locked down by a regression test:

- **`dedupe_on` with a mistyped field name collapsed the whole dataset into one row.** Every row got the signature `(None,)`. Silent, total data loss. Unknown keys are now detected and deduplication is skipped with a warning.
- **A transform typo failed only after downloading.** You would wait through a long crawl to learn about a five-character mistake. The config is now validated up front, including the output format.
- **Cells over 32767 characters produced an xlsx Excel refuses to open**, with no useful error. Long text is truncated to the format limit.

---

## Behaviour notes

- **Stops at the first page with no rows.** Usually the catalogue ended; occasionally the selector broke. Either way, continuing wastes requests.
- **Self-linking pagination cannot loop** — visited URLs are tracked.
- **Rows where every field is empty are dropped.** They are almost always layout elements caught by a too-broad selector.
- **Columns are the union of all rows**, in the order fields first appeared.
- `max_pages` defaults to 50 as a safety net against an infinite paginator.

## Limits

- **JavaScript-rendered pages will not work.** This fetches HTML; it does not run a browser. If the data is not in "view source", you need Playwright or Selenium instead.
- One `row_selector` per job. Pages mixing several card layouts need one job each.
- No proxy rotation. Aimed at reasonable-volume jobs, not mass harvesting.

## Legal note

Scraping rules vary by site and jurisdiction. Check the target's terms of service and robots.txt before running a job, especially for personal data or content you intend to republish.
