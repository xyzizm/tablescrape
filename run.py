#!/usr/bin/env python3
"""
TableScrape entry point.

    python3 run.py config.json
    python3 run.py examples/shop.json
"""

import argparse
import sys

from tablescrape.app import scrape


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scrape a website into a spreadsheet using a JSON config"
    )
    parser.add_argument("config", help="path to the job config")
    args = parser.parse_args()

    rows = scrape(args.config)
    sys.exit(0 if rows else 1)


if __name__ == "__main__":
    main()
