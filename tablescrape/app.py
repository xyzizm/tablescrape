"""
Wiring: fetch -> extract -> paginate -> write.

Thin by design. When something needs changing it is almost always a
selector in the config, a transform in extractor.py, or a format in
writers.py — not this file.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from .extractor import TRANSFORMS, extract_rows, find_next_page, resolve_parser
from .fetcher import DEFAULT_USER_AGENT, Fetcher
from .writers import build_writer

MAX_PAGES_DEFAULT = 50


@dataclass
class ScrapeJob:
    """Everything needed to scrape one site into one file."""

    start_url: str
    row_selector: str
    fields: Dict[str, dict]
    next_page_selector: str = ""
    max_pages: int = MAX_PAGES_DEFAULT
    parser: str = ""  # empty means "resolve the best available at build time"
    output: dict = field(default_factory=lambda: {"type": "csv", "path": "out.csv"})
    dedupe_on: Optional[List[str]] = None


def dedupe(rows: Sequence[dict], keys: Optional[Sequence[str]]) -> List[dict]:
    """
    Drop duplicate rows.

    Paginated catalogues repeat items surprisingly often — a "featured"
    block on every page, or an off-by-one in the site's own paging.
    Without this the client's spreadsheet quietly gains phantom rows.

    Guard against a mistyped key: if a key is not present in the data,
    every row would share the signature (None,) and collapse into one.
    That silently destroys the whole dataset, so we refuse to do it.
    """
    if not keys:
        return list(rows)
    if not rows:
        return []

    present = {key for row in rows for key in row}
    unknown = [key for key in keys if key not in present]
    if unknown:
        print(
            f"! dedupe_on refers to unknown field(s) {unknown} — "
            f"available: {sorted(present)}. Skipping deduplication."
        )
        return list(rows)

    seen = set()
    unique = []
    for row in rows:
        signature = tuple(row.get(k) for k in keys)
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(row)
    return unique


def run_job(job: ScrapeJob, fetcher: Fetcher) -> List[dict]:
    """Walk the pages and collect rows. Does not write anything."""
    rows: List[dict] = []
    url: Optional[str] = job.start_url
    visited = set()
    page = 0

    while url and page < job.max_pages:
        if url in visited:
            print(f"! already visited {url} — stopping to avoid a loop")
            break
        visited.add(url)
        page += 1

        html = fetcher.get(url)
        if html is None:
            print(f"! page {page}: could not fetch, stopping")
            break

        try:
            page_rows = extract_rows(
                html, job.row_selector, job.fields, base_url=url, parser=job.parser
            )
        except Exception as exc:
            print(f"! page {page}: extraction failed — {type(exc).__name__}: {exc}")
            break

        print(f"  page {page}: {len(page_rows)} row(s)")

        # An empty page usually means the catalogue ended, or the selector
        # broke. Either way, continuing wastes requests.
        if not page_rows:
            print("  no rows on this page — stopping")
            break

        rows.extend(page_rows)

        url = (
            find_next_page(html, job.next_page_selector, url, job.parser)
            if job.next_page_selector
            else None
        )

    if page >= job.max_pages and url:
        print(f"! reached max_pages ({job.max_pages}) — raise it to go further")

    return rows


def validate_fields(fields: Dict[str, dict]) -> None:
    """
    Catch config mistakes before a single page is downloaded.

    A typo in a transform name used to surface only after the fetch, which
    meant waiting through a long crawl to learn about a five-character
    mistake. Failing here costs a second instead.
    """
    for name, spec in fields.items():
        if not isinstance(spec, dict):
            raise SystemExit(
                f"fields.{name}: must be an object, got {type(spec).__name__}"
            )

        transform = spec.get("transform", "text")
        if transform not in TRANSFORMS:
            known = ", ".join(sorted(TRANSFORMS))
            raise SystemExit(
                f"fields.{name}: unknown transform '{transform}'. Available: {known}"
            )

        if spec.get("absolute") and not spec.get("attribute"):
            print(
                f"! fields.{name}: 'absolute' only affects attributes "
                f"(like href) and will be ignored here"
            )


def build_job(config: dict) -> ScrapeJob:
    """Validate config and turn it into a ScrapeJob, failing loudly."""
    for required in ("start_url", "row_selector", "fields"):
        if not config.get(required):
            raise SystemExit(f"Config is missing required field: '{required}'")

    if not isinstance(config["fields"], dict):
        raise SystemExit("'fields' must be an object mapping name -> spec")

    validate_fields(config["fields"])

    output = config.get("output", {"type": "csv", "path": "out.csv"})
    if "path" not in output:
        raise SystemExit("'output' needs a 'path'")

    # Build the writer now so a bad output format fails before any fetching.
    try:
        build_writer(output)
    except ValueError as exc:
        raise SystemExit(f"output: {exc}") from None

    # Resolve here so an unavailable parser fails before anything is fetched.
    try:
        parser = resolve_parser(config.get("parser", ""))
    except ValueError as exc:
        raise SystemExit(f"parser: {exc}") from None

    return ScrapeJob(
        start_url=config["start_url"],
        row_selector=config["row_selector"],
        fields=config["fields"],
        next_page_selector=config.get("next_page_selector", ""),
        max_pages=int(config.get("max_pages", MAX_PAGES_DEFAULT)),
        parser=parser,
        output=output,
        dedupe_on=config.get("dedupe_on"),
    )


def build_fetcher(config: dict) -> Fetcher:
    options = config.get("fetch", {})
    return Fetcher(
        user_agent=options.get("user_agent") or DEFAULT_USER_AGENT,
        delay=options.get("delay", 1.0),
        timeout=options.get("timeout", 30),
        max_retries=options.get("max_retries", 3),
        respect_robots=options.get("respect_robots", True),
        headers=options.get("headers"),
    )


def load_config(path: str) -> dict:
    if not os.path.exists(path):
        raise SystemExit(
            f"Config not found: {path}\n"
            "Copy one of the examples in examples/ and edit it."
        )
    with open(path, "r", encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Config is not valid JSON: {exc}") from None


def scrape(config_path: str) -> int:
    """Full run: config -> file on disk. Returns the number of rows written."""
    config = load_config(config_path)
    job = build_job(config)
    fetcher = build_fetcher(config)

    print(f"Scraping {job.start_url}")
    rows = run_job(job, fetcher)

    before = len(rows)
    rows = dedupe(rows, job.dedupe_on)
    if before != len(rows):
        print(f"  removed {before - len(rows)} duplicate row(s)")

    if not rows:
        print("Nothing extracted — check row_selector against the page HTML.")
        return 0

    writer = build_writer(job.output)
    path = job.output["path"]
    written = writer.write(rows, path)
    print(f"Wrote {written} row(s) to {path}")
    return written
