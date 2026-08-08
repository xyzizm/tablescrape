"""
Turning HTML into rows.

The whole point: the user describes what they want with CSS selectors in a
config file. No Python is written to scrape a new site.

    "row_selector": ".product-card",
    "fields": {
        "name":  { "selector": "h3" },
        "price": { "selector": ".price", "transform": "number" },
        "link":  { "selector": "a", "attribute": "href", "absolute": true }
    }

Field extraction is a pure function of (element, spec), which makes every
transform testable with a two-line HTML fragment.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

# ------------------------------------------------------------------ transforms
# Adding one = one function plus one registry line.


def _t_text(value: str) -> str:
    """Collapse runs of whitespace. HTML indentation is not data."""
    return re.sub(r"\s+", " ", value).strip()


def _t_number(value: str) -> Optional[float]:
    """
    Pull a number out of messy price text.

    Handles "1 234,56 ₽", "$1,234.56", "от 500 руб." and similar.
    Returns None when there is no number, so empty cells stay empty
    instead of becoming a misleading 0.
    """
    cleaned = value.replace("\xa0", " ")
    match = re.search(r"-?\d[\d\s.,]*", cleaned)
    if not match:
        return None

    raw = match.group(0).replace(" ", "")

    # Decide which separator is the decimal point.
    if "," in raw and "." in raw:
        # Whichever comes last is the decimal separator.
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        # "1,5" -> decimal;  "1,234" -> thousands separator
        tail = raw.split(",")[-1]
        raw = raw.replace(",", "." if len(tail) != 3 else "")

    try:
        return float(raw)
    except ValueError:
        return None


def _t_int(value: str) -> Optional[int]:
    number = _t_number(value)
    return None if number is None else int(number)


def _t_lower(value: str) -> str:
    return _t_text(value).lower()


def _t_upper(value: str) -> str:
    return _t_text(value).upper()


def _t_digits(value: str) -> str:
    """Keep digits only — useful for phone numbers and article codes."""
    return re.sub(r"\D", "", value)


TRANSFORMS: Dict[str, Callable[[str], object]] = {
    "text": _t_text,
    "number": _t_number,
    "int": _t_int,
    "lower": _t_lower,
    "upper": _t_upper,
    "digits": _t_digits,
}


# ------------------------------------------------------------------- parser
# lxml parses about 25% faster than the stdlib parser, which works out to
# roughly 10% off a whole scrape — selector matching and field extraction take
# the rest of the time and are the same either way. On malformed markup both
# recover equally well.
#
# A useful margin, not a transformative one, and it needs a compiled
# extension. So it stays optional: present, it is used; absent, the stdlib
# parser runs and nothing breaks.

AUTO_PARSER_ORDER = ("lxml", "html.parser")
_parser_cache: Dict[str, bool] = {}


def parser_available(name: str) -> bool:
    """Whether BeautifulSoup can actually build this parser here."""
    if name not in _parser_cache:
        try:
            BeautifulSoup("", name)
            _parser_cache[name] = True
        except Exception:
            _parser_cache[name] = False
    return _parser_cache[name]


def resolve_parser(requested: str = "") -> str:
    """
    Pick the parser to use.

    Empty (the default) means "the best one installed". An explicit name is
    honoured when it works and refused loudly when it does not — a config that
    asks for lxml on a machine without it should say so, not quietly halve its
    own speed.
    """
    if requested:
        if parser_available(requested):
            return requested
        raise ValueError(
            f"Parser '{requested}' is not available. "
            f"Install it (pip install {requested}) or drop 'parser' from the "
            f"config to use the best one present."
        )
    for name in AUTO_PARSER_ORDER:
        if parser_available(name):
            return name
    return "html.parser"


# ------------------------------------------------------------------ extraction


def extract_field(element, spec: dict, base_url: str = "") -> object:
    """
    Pull one field out of one row element.

    spec keys:
      selector   CSS selector, relative to the row. Omit to use the row itself.
      attribute  read an attribute instead of text (e.g. "href", "src")
      transform  name from TRANSFORMS, default "text"
      absolute   resolve a relative URL against base_url
      default    value to use when nothing matched
    """
    default = spec.get("default")

    selector = spec.get("selector")
    target = element.select_one(selector) if selector else element
    if target is None:
        return default

    attribute = spec.get("attribute")
    if attribute:
        raw = target.get(attribute)
        if raw is None:
            return default
        if isinstance(raw, list):  # e.g. class="a b" comes back as a list
            raw = " ".join(raw)
    else:
        raw = target.get_text()

    if spec.get("absolute") and base_url and isinstance(raw, str):
        raw = urljoin(base_url, raw)

    transform_name = spec.get("transform", "text")
    transform = TRANSFORMS.get(transform_name)
    if transform is None:
        known = ", ".join(sorted(TRANSFORMS))
        raise ValueError(
            f"Unknown transform '{transform_name}'. Available: {known}"
        )

    value = transform(raw) if isinstance(raw, str) else raw
    return default if value in (None, "") and default is not None else value


def extract_rows(
    html: str,
    row_selector: str,
    fields: Dict[str, dict],
    base_url: str = "",
    parser: str = "",
) -> List[dict]:
    """Apply the field spec to every element matching row_selector."""
    if not fields:
        raise ValueError("'fields' must not be empty")

    soup = BeautifulSoup(html, resolve_parser(parser))
    rows = []
    for element in soup.select(row_selector):
        row = {
            name: extract_field(element, spec, base_url)
            for name, spec in fields.items()
        }
        # A row where every field came back empty is almost always a
        # layout element caught by a too-broad selector, not data.
        if any(value not in (None, "") for value in row.values()):
            rows.append(row)
    return rows


def find_next_page(
    html: str, selector: str, base_url: str, parser: str = ""
) -> Optional[str]:
    """Follow a 'next page' link. Returns an absolute URL, or None at the end."""
    if not selector:
        return None
    soup = BeautifulSoup(html, resolve_parser(parser))
    link = soup.select_one(selector)
    if link is None:
        return None
    href = link.get("href")
    if not href:
        return None
    return urljoin(base_url, href)
