"""Look up FDA drug labels for the drugs in PrimeKG rows and save them to a CSV.

Examples:
    python main.py --input ~/data/primekg/kg.csv
    python main.py --input ~/data/primekg/kg.csv --select first          # literally rows 1-20
    python main.py --input ~/data/primekg/kg.csv --relations indication  # drug -> disease rows
    python main.py --start 1000 --end 1999          # only drugs from kg.csv rows 1000-1999
    python main.py --start 0 --end 99 --select first  # exactly rows 0-99, nothing filtered
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv

from fda_api import RESULT_COLUMNS, DrugLabelService, OpenFDAClient, OpenFDAError
from primekg_loader import SELECT_MODES, drug_sides, load_rows

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = PROJECT_DIR / "output" / "primekg_fda_labels.csv"
OUTPUT_ENCODING = "utf-8-sig"
STATUS_NO_DRUG = "skipped_no_drug"
DEFAULT_ROWS = 20  # rows to process when neither --rows nor --end is given

logger = logging.getLogger("primekg_fda")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch FDA drug labels from openFDA for drugs in PrimeKG rows and save them to a CSV."
    )
    parser.add_argument(
        "-i", "--input", type=Path, default=os.getenv("PRIMEKG_CSV") or None,
        help="path to PrimeKG kg.csv (default: PRIMEKG_CSV from .env)",
    )
    parser.add_argument(
        "-o", "--output", type=Path, default=DEFAULT_OUTPUT,
        help="output CSV (default: output/primekg_fda_labels.csv)",
    )
    parser.add_argument(
        "-n", "--rows", type=int, default=None,
        help=f"most kg.csv rows to process (default: {DEFAULT_ROWS}, "
        "or every matching row between --start and --end when --end is given)",
    )
    parser.add_argument(
        "--start", type=int, default=0, metavar="ROW",
        help="first kg.csv row to consider, 0-based like the kg_row output column (default: 0)",
    )
    parser.add_argument(
        "--end", type=int, default=None, metavar="ROW",
        help="last kg.csv row to consider, included (default: end of file)",
    )
    parser.add_argument(
        "--select", choices=SELECT_MODES, default="unique-drug",
        help="first: the first N rows as they are (in kg.csv these are protein-protein edges, "
        "so there are no drugs to look up); drug: the first N rows that involve a drug; "
        "unique-drug: like drug, but each row brings in a drug not seen yet (default)",
    )
    parser.add_argument(
        "--relations", nargs="+", metavar="RELATION",
        help="only use rows with these relation types, e.g. indication contraindication "
        "'off-label use' drug_protein drug_drug drug_effect",
    )
    parser.add_argument(
        "--max-chars", type=int, default=0,
        help="cut each label section to this many characters (default: 0 = keep everything); "
        "use 32000 if you'll open the CSV in Excel",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug logging")

    args = parser.parse_args(argv)
    if args.input is None:
        parser.error("give the path to kg.csv with --input, or set PRIMEKG_CSV in .env")
    if args.rows is not None and args.rows < 1:
        parser.error("--rows must be at least 1")
    if args.start < 0:
        parser.error("--start can't be negative")
    if args.end is not None and args.end < args.start:
        parser.error(f"--end ({args.end}) can't be before --start ({args.start})")
    if args.rows is None and args.end is None:
        args.rows = DEFAULT_ROWS  # no range end given: keep the old "first 20" behaviour
    if args.max_chars < 0:
        parser.error("--max-chars can't be negative")
    return args


def enrich_row(kg_row: int, row: pd.Series, labels: DrugLabelService) -> list[dict[str, Any]]:
    """Return one output row per drug in this edge, or a single 'skipped' row if it has none."""
    base = {"kg_row": kg_row, **row.to_dict()}
    sides = drug_sides(row)
    if not sides:
        no_lookup = dict.fromkeys(RESULT_COLUMNS, "") | {"fda_status": STATUS_NO_DRUG}
        return [base | {"drug_side": "", "drug_name": ""} | no_lookup]

    output = []
    for side in sides:
        drug_name = row[f"{side}_name"]
        result = labels.lookup(drug_name)  # one openFDA request per new drug name
        output.append(base | {"drug_side": side, "drug_name": drug_name} | result.to_columns())
    return output


def describe(out: dict[str, Any]) -> str:
    """One-line progress message for an output row."""
    status = out["fda_status"]
    if status == STATUS_NO_DRUG:
        return f"{out['x_name']} / {out['y_name']}: no drug in this row, skipped"
    message = f"{out['drug_name']} -> {status}"
    if status == "found":
        matched = out["fda_generic_name"] or out["fda_brand_name"]
        message += f": {matched} ({out['fda_match_type']}, {out['fda_total_matches']:,} labels)"
    elif status == "error":
        message += f": {out['fda_error']}"
    return message


def save_csv(rows: list[dict[str, Any]], columns: list[str], path: Path) -> Path:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=columns).to_csv(path, index=False, encoding=OUTPUT_ENCODING)
    return path


def main(argv: list[str] | None = None) -> int:
    load_dotenv(PROJECT_DIR / ".env")  # OPENFDA_API_KEY and PRIMEKG_CSV; real env vars win
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    api_key = os.getenv("OPENFDA_API_KEY", "").strip() or None
    if api_key is None:
        logger.warning(
            "OPENFDA_API_KEY isn't set. openFDA asks for a free key "
            "(https://open.fda.gov/apis/authentication/); without one you get 1,000 requests a day."
        )

    try:
        kg_rows = load_rows(
            args.input, n=args.rows, select=args.select, relations=args.relations,
            start=args.start, end=args.end,
        )
    except (OSError, ValueError) as exc:
        logger.error("Couldn't read %s: %s", args.input, exc)
        return 2
    if kg_rows.empty:
        logger.error("No rows in %s matched that selection.", args.input)
        return 1

    output_rows: list[dict[str, Any]] = []
    exit_code = 0
    with OpenFDAClient(api_key=api_key) as client:
        labels = DrugLabelService(client, max_text_chars=args.max_chars or None)
        try:
            for position, (kg_row, row) in enumerate(kg_rows.iterrows(), start=1):
                for out in enrich_row(kg_row, row, labels):
                    logger.info(
                        "[%d/%d] row %s, %s: %s",
                        position, len(kg_rows), f"{kg_row:,}", row["relation"], describe(out),
                    )
                    output_rows.append(out)
        except OpenFDAError as exc:
            logger.error("Stopped early; saving the rows finished so far. %s", exc)
            exit_code = 1
        except KeyboardInterrupt:
            logger.warning("Interrupted; saving the rows finished so far.")
            exit_code = 130
        requests_made = client.request_count

    columns = ["kg_row", *kg_rows.columns, "drug_side", "drug_name", *RESULT_COLUMNS]
    path = save_csv(output_rows, columns, args.output)

    counts = Counter(out["fda_status"] for out in output_rows)
    statuses = ", ".join(f"{status}={count}" for status, count in counts.most_common()) or "none"
    logger.info("Saved %d rows to %s", len(output_rows), path)
    logger.info("Lookup results: %s | openFDA requests made: %d", statuses, requests_made)
    if output_rows and counts[STATUS_NO_DRUG] == len(output_rows):
        logger.warning(
            "None of these rows involve a drug (kg.csv starts with protein-protein edges). "
            "Use --select drug or --select unique-drug to pick rows that do."
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
