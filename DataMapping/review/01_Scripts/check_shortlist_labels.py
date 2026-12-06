#!/usr/bin/env python3
# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Label review, step 1 (optional, live APIs): searches DailyMed and openFDA for the drug shortlist.
# Output: 02_Raw_API_Data/shortlist_label_api_summary.csv, shortlist_label_api_candidates.csv, shortlist_label_api_raw_<time>.json.
"""Check DailyMed and openFDA labels for the proposed drug shortlist.

Run from the repository root:
python DataMapping/review/01_Scripts/check_shortlist_labels.py --refresh
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / "DataMapping" / ".env")
except ImportError:
    pass

from DataMapping.main import CachedClient, lookup


def write_csv(path, rows):
    fields = list(dict.fromkeys(
        key for row in rows for key in row
    ))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=fields, extrasaction="ignore"
        )
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--cache-hours", type=float, default=168)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()

    review_dir = ROOT / "DataMapping" / "review"
    shortlist = review_dir / "06_Drug_Selection" / "selected_drugs_team_review_draft.csv"

    if not shortlist.exists():
        raise FileNotFoundError(
            f"Shortlist not found: {shortlist}"
        )

    with shortlist.open(
        newline="", encoding="utf-8-sig"
    ) as f:
        drugs = list(csv.DictReader(f))

    if not drugs or not {
        "drugbank_id", "drug_name"
    }.issubset(drugs[0]):
        raise ValueError(
            "Shortlist needs drugbank_id and drug_name columns."
        )

    client = CachedClient(
        ROOT / "DataMapping" / "output" / "cache",
        api_key=os.getenv("OPENFDA_API_KEY"),
        delay=max(0.0, args.delay),
        cache_hours=args.cache_hours,
        refresh=args.refresh,
        offline=False,
    )

    summaries = []
    candidates = []
    details = {
        "checked_utc": datetime.now(timezone.utc).isoformat(),
        "input_file": str(shortlist.relative_to(ROOT)),
        "results": [],
    }

    for index, drug in enumerate(drugs, 1):
        drug_id = drug["drugbank_id"].strip()
        name = drug["drug_name"].strip()

        print(f"[{index}/{len(drugs)}] {name} ({drug_id})")

        item = {
            "drugbank_id": drug_id,
            "drug_name": name,
            "sources": {},
        }
        summary = {
            "drugbank_id": drug_id,
            "drug_name": name,
        }

        for api in ("dailymed", "openfda"):
            result = lookup(
                client, name, args.max_candidates, api
            )
            item["sources"][api] = result

            for key in (
                "status", "total_reported", "returned",
                "search_truncated", "error"
            ):
                summary[f"{api}_{key}"] = result.get(key, "")

            summary[f"{api}_request_count"] = len(
                result.get("requests", [])
            )

            for candidate in result.get("candidates", []):
                row = {
                    "drugbank_id": drug_id,
                    "drug_name": name,
                    "source": candidate.get("source", api),
                    "setid": candidate.get("setid", ""),
                    "record_id": candidate.get("record_id", ""),
                    "version": candidate.get("version", ""),
                    "effective_time": candidate.get("effective_time", ""),
                    "published_date": candidate.get("published_date", ""),
                    "title": candidate.get("title", ""),
                    "product_names": " | ".join(
                        candidate.get("product_names", []) or []
                    ),
                    "route": " | ".join(
                        candidate.get("route", []) or []
                    ),
                    "manufacturer": " | ".join(
                        candidate.get("manufacturer", []) or []
                    ),
                    "match": candidate.get("match", ""),
                    "match_rank": candidate.get("match_rank", ""),
                    "review_required": candidate.get(
                        "review_required", True
                    ),
                    "detail_error": candidate.get("detail_error", ""),
                }

                if candidate.get("setid"):
                    row["dailymed_url"] = (
                        "https://dailymed.nlm.nih.gov/dailymed/"
                        "drugInfo.cfm?setid=" + candidate["setid"]
                    )

                for key, value in (
                    candidate.get("metadata", {}) or {}
                ).items():
                    row[f"openfda_{key}"] = (
                        " | ".join(value)
                        if isinstance(value, list)
                        else str(value)
                    )

                candidates.append(row)

        summaries.append(summary)
        details["results"].append(item)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    raw_dir = review_dir / "02_Raw_API_Data"
    raw_dir.mkdir(parents=True, exist_ok=True)
    summary_path = raw_dir / "shortlist_label_api_summary.csv"
    candidate_path = raw_dir / "shortlist_label_api_candidates.csv"
    json_path = raw_dir / f"shortlist_label_api_raw_{stamp}.json"

    write_csv(summary_path, summaries)
    write_csv(candidate_path, candidates)

    json_path.write_text(
        json.dumps(details, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print("\nScreening completed.")
    print(f"Drugs checked: {len(drugs)}")
    print(f"API requests: {client.request_count}")
    print(f"Candidate rows: {len(candidates)}")
    print(f"Summary: {summary_path}")
    print(f"Candidates: {candidate_path}")
    print(f"Full results: {json_path}")
    print("No labels were automatically approved.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Interrupted. Existing review files were not modified.")
