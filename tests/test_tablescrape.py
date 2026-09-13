"""
Tests for TableScrape.

    python3 tests/test_tablescrape.py
"""

import csv
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bs4 import BeautifulSoup

from tablescrape.app import ScrapeJob, build_job, dedupe, run_job
from tablescrape.extractor import (
    _t_digits,
    _t_int,
    _t_number,
    _t_text,
    AUTO_PARSER_ORDER,
    extract_field,
    extract_rows,
    find_next_page,
    parser_available,
    resolve_parser,
)
from tablescrape.writers import CsvWriter, JsonWriter, XlsxWriter, build_writer

FAILURES = []


def check(name, condition, extra=""):
    print(("PASS  " if condition else "FAIL  ") + name
          + ("" if condition else f"   <-- {extra}"))
    if not condition:
        FAILURES.append(name)


SHOP_HTML = """
<html><body>
  <div class="grid">
    <div class="card">
      <h3> Ноутбук  Lenovo </h3>
      <span class="price">89 990,50 ₽</span>
      <a href="/product/1">подробнее</a>
      <span class="stock">В наличии: 7</span>
    </div>
    <div class="card">
      <h3>Мышь Logitech</h3>
      <span class="price">$1,234.56</span>
      <a href="/product/2">подробнее</a>
      <span class="stock">В наличии: 0</span>
    </div>
    <div class="card">
      <h3>Без цены</h3>
      <a href="/product/3">подробнее</a>
    </div>
  </div>
  <a class="next" href="/page/2">Дальше</a>
</body></html>
"""


# ---------------------------------------------------------------- transforms

def test_text_transform():
    check("text: collapses whitespace",
          _t_text("  Ноутбук   Lenovo \n ") == "Ноутбук Lenovo",
          repr(_t_text("  Ноутбук   Lenovo \n ")))


def test_number_transform():
    cases = [
        ("89 990,50 ₽", 89990.50),      # RU: space thousands, comma decimal
        ("$1,234.56", 1234.56),          # US: comma thousands, dot decimal
        ("1234", 1234.0),
        ("от 500 руб.", 500.0),
        ("1,5", 1.5),                    # comma decimal, no thousands
        ("1,234", 1234.0),               # comma thousands (3 digits after)
        ("-42.5", -42.5),
        ("2 000", 2000.0),
        ("1\xa0500", 1500.0),            # non-breaking space
    ]
    for raw, expected in cases:
        got = _t_number(raw)
        check(f"number: {raw!r} -> {expected}", got == expected, got)

    check("number: no digits returns None", _t_number("нет в наличии") is None)
    check("number: empty returns None", _t_number("") is None)


def test_int_transform():
    check("int: truncates", _t_int("В наличии: 7 шт") == 7)
    check("int: None when absent", _t_int("нет") is None)


def test_digits_transform():
    check("digits: strips formatting",
          _t_digits("+7 (999) 123-45-67") == "79991234567")


# ---------------------------------------------------------------- extraction

def test_extract_field_basics():
    soup = BeautifulSoup(SHOP_HTML, "html.parser")
    card = soup.select_one(".card")

    check("field: text by selector",
          extract_field(card, {"selector": "h3"}) == "Ноутбук Lenovo")
    check("field: number transform",
          extract_field(card, {"selector": ".price", "transform": "number"})
          == 89990.50)
    check("field: attribute",
          extract_field(card, {"selector": "a", "attribute": "href"})
          == "/product/1")
    check("field: absolute url",
          extract_field(card, {"selector": "a", "attribute": "href",
                               "absolute": True},
                        base_url="https://shop.example/catalog/")
          == "https://shop.example/product/1")


def test_extract_field_missing_and_defaults():
    soup = BeautifulSoup(SHOP_HTML, "html.parser")
    third = soup.select(".card")[2]

    check("field: missing element returns None",
          extract_field(third, {"selector": ".price"}) is None)
    check("field: default used when missing",
          extract_field(third, {"selector": ".price", "default": "н/д"}) == "н/д")
    check("field: missing attribute returns None",
          extract_field(third, {"selector": "a", "attribute": "data-id"}) is None)


def test_extract_field_rejects_unknown_transform():
    soup = BeautifulSoup(SHOP_HTML, "html.parser")
    card = soup.select_one(".card")
    try:
        extract_field(card, {"selector": "h3", "transform": "sorcery"})
        check("field: rejects unknown transform", False)
    except ValueError as exc:
        check("field: rejects unknown transform", "Unknown transform" in str(exc))


def test_extract_rows():
    fields = {
        "name": {"selector": "h3"},
        "price": {"selector": ".price", "transform": "number"},
        "link": {"selector": "a", "attribute": "href", "absolute": True},
    }
    rows = extract_rows(SHOP_HTML, ".card", fields,
                        base_url="https://shop.example/catalog/")

    check("rows: all cards extracted", len(rows) == 3, len(rows))
    check("rows: first name", rows[0]["name"] == "Ноутбук Lenovo", rows[0])
    check("rows: second price parsed", rows[1]["price"] == 1234.56, rows[1])
    check("rows: missing price is None", rows[2]["price"] is None, rows[2])
    check("rows: links absolute",
          rows[0]["link"] == "https://shop.example/product/1", rows[0])


def test_extract_rows_skips_fully_empty():
    html = '<div class="card"><h3>Real</h3></div><div class="card"></div>'
    rows = extract_rows(html, ".card", {"name": {"selector": "h3"}})
    check("rows: fully empty row skipped", len(rows) == 1, rows)


def test_extract_rows_no_match():
    rows = extract_rows(SHOP_HTML, ".does-not-exist", {"x": {"selector": "h3"}})
    check("rows: no match returns empty list", rows == [], rows)


def test_extract_rows_requires_fields():
    try:
        extract_rows(SHOP_HTML, ".card", {})
        check("rows: rejects empty fields", False)
    except ValueError:
        check("rows: rejects empty fields", True)


def test_find_next_page():
    check("next page: resolves absolute",
          find_next_page(SHOP_HTML, ".next", "https://shop.example/catalog/")
          == "https://shop.example/page/2")
    check("next page: None when selector misses",
          find_next_page(SHOP_HTML, ".nope", "https://shop.example/") is None)
    check("next page: None when selector empty",
          find_next_page(SHOP_HTML, "", "https://shop.example/") is None)


# ---------------------------------------------------------------- dedupe

def test_dedupe():
    rows = [
        {"name": "A", "link": "/1"},
        {"name": "B", "link": "/2"},
        {"name": "A", "link": "/1"},
    ]
    check("dedupe: removes repeats", len(dedupe(rows, ["link"])) == 2)
    check("dedupe: no keys means no filtering", len(dedupe(rows, None)) == 3)
    check("dedupe: preserves order",
          [r["name"] for r in dedupe(rows, ["link"])] == ["A", "B"])


def test_dedupe_unknown_key_does_not_destroy_data():
    """
    Regression: a mistyped dedupe key gave every row the signature (None,)
    and collapsed the entire dataset into a single row — silently.
    """
    rows = [{"a": 1}, {"a": 2}, {"a": 3}]
    check("dedupe: unknown key keeps all rows",
          len(dedupe(rows, ["typo"])) == 3, len(dedupe(rows, ["typo"])))
    check("dedupe: partially unknown key keeps all rows",
          len(dedupe(rows, ["a", "typo"])) == 3)
    check("dedupe: empty input is safe", dedupe([], ["a"]) == [])


# ---------------------------------------------------------------- pagination

class FakeFetcher:
    """Serves canned pages. No network."""

    def __init__(self, pages):
        self.pages = pages
        self.requested = []

    def get(self, url):
        self.requested.append(url)
        return self.pages.get(url)


def _job(**overrides):
    base = dict(
        start_url="https://x.test/1",
        row_selector=".card",
        fields={"name": {"selector": "h3"}},
        next_page_selector=".next",
        max_pages=10,
    )
    base.update(overrides)
    return ScrapeJob(**base)


def test_pagination_walks_pages():
    pages = {
        "https://x.test/1":
            '<div class="card"><h3>one</h3></div><a class="next" href="/2">n</a>',
        "https://x.test/2":
            '<div class="card"><h3>two</h3></div>',
    }
    fetcher = FakeFetcher(pages)
    rows = run_job(_job(), fetcher)
    check("pagination: collected from both pages", len(rows) == 2, rows)
    check("pagination: visited both urls", len(fetcher.requested) == 2,
          fetcher.requested)


def test_pagination_respects_max_pages():
    pages = {
        f"https://x.test/{i}":
            f'<div class="card"><h3>{i}</h3></div>'
            f'<a class="next" href="/{i+1}">n</a>'
        for i in range(1, 10)
    }
    fetcher = FakeFetcher(pages)
    rows = run_job(_job(max_pages=3), fetcher)
    check("pagination: stops at max_pages", len(rows) == 3, len(rows))


def test_pagination_breaks_loop():
    # Page 1 links to itself — a real pattern on broken paginators.
    pages = {
        "https://x.test/1":
            '<div class="card"><h3>one</h3></div><a class="next" href="/1">n</a>',
    }
    fetcher = FakeFetcher(pages)
    rows = run_job(_job(), fetcher)
    check("pagination: self-link does not loop forever", len(rows) == 1, rows)
    check("pagination: url fetched once", len(fetcher.requested) == 1,
          fetcher.requested)


def test_pagination_stops_on_fetch_failure():
    pages = {
        "https://x.test/1":
            '<div class="card"><h3>one</h3></div><a class="next" href="/2">n</a>',
        # page 2 missing -> fetcher returns None
    }
    rows = run_job(_job(), FakeFetcher(pages))
    check("pagination: keeps rows gathered before failure", len(rows) == 1, rows)


def test_pagination_stops_on_empty_page():
    pages = {
        "https://x.test/1":
            '<div class="card"><h3>one</h3></div><a class="next" href="/2">n</a>',
        "https://x.test/2":
            '<div class="other">nothing here</div><a class="next" href="/3">n</a>',
        "https://x.test/3":
            '<div class="card"><h3>three</h3></div>',
    }
    fetcher = FakeFetcher(pages)
    rows = run_job(_job(), fetcher)
    check("pagination: stops at first empty page", len(rows) == 1, rows)
    check("pagination: did not fetch page 3", len(fetcher.requested) == 2,
          fetcher.requested)


def test_single_page_when_no_next_selector():
    pages = {
        "https://x.test/1":
            '<div class="card"><h3>one</h3></div><a class="next" href="/2">n</a>',
        "https://x.test/2": '<div class="card"><h3>two</h3></div>',
    }
    fetcher = FakeFetcher(pages)
    rows = run_job(_job(next_page_selector=""), fetcher)
    check("pagination: single page when no next selector", len(rows) == 1, rows)


# ---------------------------------------------------------------- writers

ROWS = [
    {"name": "Ноутбук", "price": 89990.5, "link": "https://x/1"},
    {"name": "Мышь", "price": None, "link": "https://x/2"},
]


def test_csv_writer():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.csv")
        written = CsvWriter().write(ROWS, path)
        check("csv: row count returned", written == 2, written)

        with open(path, "r", encoding="utf-8-sig") as fh:
            content = fh.read()
        check("csv: header present", content.startswith("name,price,link"),
              content[:40])
        check("csv: cyrillic survives", "Ноутбук" in content)
        check("csv: BOM written for Excel",
              open(path, "rb").read(3) == b"\xef\xbb\xbf")


def test_csv_writer_neutralizes_formulas():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.csv")
        CsvWriter().write([{"value": "  =HYPERLINK(\"https://bad.test\")"}], path)
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        check("csv: formula-like text is prefixed",
              rows[0]["value"].startswith("'  =HYPERLINK"), rows)


def test_json_writer():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.json")
        JsonWriter().write(ROWS, path)
        import json
        with open(path, encoding="utf-8") as fh:
            loaded = json.load(fh)
        check("json: round-trips", loaded == ROWS, loaded)
        check("json: cyrillic not escaped",
              "Ноутбук" in open(path, encoding="utf-8").read())


def test_xlsx_writer():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.xlsx")
        XlsxWriter().write(ROWS, path)
        check("xlsx: file created", os.path.exists(path))

        from openpyxl import load_workbook
        sheet = load_workbook(path).active
        check("xlsx: header row", [c.value for c in sheet[1]]
              == ["name", "price", "link"], [c.value for c in sheet[1]])
        check("xlsx: data row", sheet.cell(row=2, column=1).value == "Ноутбук")
        check("xlsx: header frozen", sheet.freeze_panes == "A2")


def test_xlsx_writer_neutralizes_formulas():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.xlsx")
        XlsxWriter().write([{"value": "=1+1"}], path)
        from openpyxl import load_workbook
        cell = load_workbook(path, data_only=False).active.cell(row=2, column=1)
        check("xlsx: formula-like text is stored as text",
              cell.value == "'=1+1" and cell.data_type == "s",
              (cell.value, cell.data_type))


def test_writer_column_union():
    """A row that gained a field later must not lose it in the output."""
    rows = [{"a": 1}, {"a": 2, "b": 3}]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.csv")
        CsvWriter().write(rows, path)
        header = open(path, encoding="utf-8-sig").readline().strip()
        check("writer: columns are the union of all rows", header == "a,b", header)


def test_writer_factory():
    check("writer factory: default is csv",
          isinstance(build_writer({"path": "x.csv"}), CsvWriter))
    check("writer factory: builds xlsx",
          isinstance(build_writer({"type": "xlsx", "path": "x.xlsx"}), XlsxWriter))
    try:
        build_writer({"type": "papyrus"})
        check("writer factory: rejects unknown format", False)
    except ValueError as exc:
        check("writer factory: rejects unknown format",
              "Unknown output format" in str(exc))


# ---------------------------------------------------------------- config

def test_build_job_validation():
    for missing in ("start_url", "row_selector", "fields"):
        config = {
            "start_url": "https://x.test",
            "row_selector": ".card",
            "fields": {"n": {"selector": "h3"}},
        }
        del config[missing]
        try:
            build_job(config)
            check(f"config: rejects missing {missing}", False)
        except SystemExit:
            check(f"config: rejects missing {missing}", True)


def test_config_fails_fast_on_bad_transform():
    """Regression: a transform typo used to surface only after downloading."""
    try:
        build_job({
            "start_url": "https://x.test",
            "row_selector": ".card",
            "fields": {"n": {"selector": "h3", "transform": "sorcery"}},
        })
        check("config: bad transform caught before fetching", False)
    except SystemExit as exc:
        check("config: bad transform caught before fetching",
              "sorcery" in str(exc), exc)


def test_config_fails_fast_on_bad_output_format():
    try:
        build_job({
            "start_url": "https://x.test",
            "row_selector": ".card",
            "fields": {"n": {"selector": "h3"}},
            "output": {"type": "papyrus", "path": "x"},
        })
        check("config: bad output format caught before fetching", False)
    except SystemExit:
        check("config: bad output format caught before fetching", True)


def test_config_rejects_non_object_field_spec():
    try:
        build_job({
            "start_url": "https://x.test",
            "row_selector": ".card",
            "fields": {"n": "h3"},  # string instead of a spec object
        })
        check("config: rejects non-object field spec", False)
    except SystemExit:
        check("config: rejects non-object field spec", True)


def test_xlsx_truncates_over_long_cell():
    """Regression: Excel refuses to open a file with a cell over 32767 chars."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.xlsx")
        XlsxWriter().write([{"a": "x" * 40000}], path)
        from openpyxl import load_workbook
        value = load_workbook(path).active.cell(row=2, column=1).value
        check("xlsx: over-long cell truncated to Excel limit",
              len(value) == XlsxWriter.MAX_CELL_LENGTH, len(value))


def test_build_job_defaults():
    job = build_job({
        "start_url": "https://x.test",
        "row_selector": ".card",
        "fields": {"n": {"selector": "h3"}},
    })
    check("config: default output is csv", job.output["type"] == "csv", job.output)
    check("config: default max_pages applied", job.max_pages == 50, job.max_pages)


# ---------------------------------------------------------------- run

# ---------------------------------------------------------------- parser

def test_resolve_parser_auto_picks_an_installed_one():
    chosen = resolve_parser()
    check("parser: auto returns something usable", parser_available(chosen), chosen)
    check("parser: auto prefers the front of the order",
          chosen == next(p for p in AUTO_PARSER_ORDER if parser_available(p)),
          chosen)


def test_resolve_parser_honours_an_explicit_choice():
    check("parser: explicit html.parser is kept",
          resolve_parser("html.parser") == "html.parser")


def test_resolve_parser_rejects_a_missing_parser():
    try:
        resolve_parser("definitely-not-a-parser")
        check("parser: unavailable parser is rejected", False, "no ValueError")
    except ValueError as exc:
        check("parser: unavailable parser is rejected", True)
        check("parser: the error says how to fix it",
              "pip install" in str(exc), str(exc))


def test_html_parser_is_always_available():
    # The fallback must never itself be missing — it ships with Python.
    check("parser: stdlib fallback is always present",
          parser_available("html.parser"))


def test_both_parsers_extract_the_same_rows():
    html = """
    <div class="p"><h3>  Товар   1 </h3><span class="price">1 234,50 ₽</span>
      <a href="/p/1">x</a></div>
    <div class="p"><h3>Товар 2</h3><span class="price">$2,000.10</span>
      <a href="/p/2">y</a></div>
    """
    fields = {
        "name": {"selector": "h3"},
        "price": {"selector": ".price", "transform": "number"},
        "link": {"selector": "a", "attribute": "href", "absolute": True},
    }
    results = {
        parser: extract_rows(html, ".p", fields, "https://x.test", parser)
        for parser in AUTO_PARSER_ORDER if parser_available(parser)
    }
    reference = results["html.parser"]

    check("parser: stdlib parser extracts both rows", len(reference) == 2, reference)
    check("parser: prices parsed regardless of format",
          [row["price"] for row in reference] == [1234.5, 2000.10], reference)
    for parser, rows in results.items():
        check(f"parser: {parser} agrees with the stdlib parser",
              rows == reference, rows)


def test_build_job_resolves_the_parser():
    config = {
        "start_url": "https://x.test",
        "row_selector": ".p",
        "fields": {"name": {"selector": "h3"}},
        "output": {"type": "csv", "path": "out.csv"},
    }
    job = build_job(config)
    check("parser: build_job fills in a concrete parser",
          job.parser and parser_available(job.parser), job.parser)

    try:
        build_job({**config, "parser": "definitely-not-a-parser"})
        check("parser: build_job rejects a bad parser before fetching", False)
    except SystemExit as exc:
        check("parser: build_job rejects a bad parser before fetching",
              "parser" in str(exc), str(exc))


if __name__ == "__main__":
    for fn in [
        test_text_transform,
        test_number_transform,
        test_int_transform,
        test_digits_transform,
        test_extract_field_basics,
        test_extract_field_missing_and_defaults,
        test_extract_field_rejects_unknown_transform,
        test_extract_rows,
        test_extract_rows_skips_fully_empty,
        test_extract_rows_no_match,
        test_extract_rows_requires_fields,
        test_find_next_page,
        test_dedupe,
        test_dedupe_unknown_key_does_not_destroy_data,
        test_pagination_walks_pages,
        test_pagination_respects_max_pages,
        test_pagination_breaks_loop,
        test_pagination_stops_on_fetch_failure,
        test_pagination_stops_on_empty_page,
        test_single_page_when_no_next_selector,
        test_csv_writer,
        test_csv_writer_neutralizes_formulas,
        test_json_writer,
        test_xlsx_writer,
        test_xlsx_writer_neutralizes_formulas,
        test_writer_column_union,
        test_writer_factory,
        test_build_job_validation,
        test_config_fails_fast_on_bad_transform,
        test_config_fails_fast_on_bad_output_format,
        test_config_rejects_non_object_field_spec,
        test_xlsx_truncates_over_long_cell,
        test_build_job_defaults,
        test_resolve_parser_auto_picks_an_installed_one,
        test_resolve_parser_honours_an_explicit_choice,
        test_resolve_parser_rejects_a_missing_parser,
        test_html_parser_is_always_available,
        test_both_parsers_extract_the_same_rows,
        test_build_job_resolves_the_parser,
    ]:
        fn()

    print()
    if FAILURES:
        print(f"FAILURES ({len(FAILURES)}): {FAILURES}")
        sys.exit(1)
    print("all tests passed")
