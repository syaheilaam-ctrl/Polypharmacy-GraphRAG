#!/usr/bin/env python3
# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Label review, step 2: deduplicates the step-1 API candidates by SetID and compares them with the development patients (Patients/data).
# Output: 03_Extracted_Evidence/label_validation_candidates.csv, label_validation_unique_setids.csv, label_validation_drug_summary.csv, label_validation_run.json.
"""Evidence-first label validation report for Polypharmacy-GraphRAG.

Run from repository root:
python DataMapping/review/01_Scripts/label_validation.py

This script does NOT approve clinical/product matches. It consolidates the
existing live API snapshot, deduplicates repeated SetIDs, compares label
metadata with patient medication records, and flags records for human review.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[3]
REVIEW = ROOT / "DataMapping" / "review"
RAW = REVIEW / "02_Raw_API_Data"
EVIDENCE = REVIEW / "03_Extracted_Evidence"
PATIENTS = ROOT / "Patients" / "data"


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def flatten_text(value):
    if isinstance(value, dict):
        return " ".join(flatten_text(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(flatten_text(v) for v in value)
    return str(value or "")


def norm(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def load_patient_meds():
    meds = defaultdict(list)
    for path in sorted(PATIENTS.glob("patient_*.json")):
        patient = read_json(path)
        for med in patient.get("medications", []):
            name = med.get("drug_name", "")
            meds[norm(name)].append({
                "patient_id": patient.get("patient_id", ""),
                "drug_name": name,
                "drugbank_id": med.get("drugbank_id", ""),
                "dose": med.get("dose", ""),
                "route": med.get("route", ""),
                "frequency": med.get("frequency", ""),
                "indication": med.get("indication", ""),
            })
    return meds


def candidate_flags(drug_name, candidate):
    title = candidate.get("title", "")
    products = flatten_text(candidate.get("product_names"))
    route = flatten_text(candidate.get("route"))
    text = " ".join([
        title, products, route,
        flatten_text(candidate.get("sections", {})),
        flatten_text(candidate.get("metadata", {})),
    ]).lower()

    flags = []
    if re.search(r"hydrochlorothiazide|\bhctz\b", text) and norm(drug_name) == "fosinopril":
        flags.append("possible_combination_product")
    if re.search(r"immune globulin|immune fab|digoxin immune", text) and norm(drug_name) == "digoxin":
        flags.append("possible_digoxin_immune_fab_not_digoxin")
    if re.search(r"veterinary|for animal use|dogs only|cats only", text):
        flags.append("possible_veterinary_product")
    if re.search(r"starter pack|for suspension|sprinkle|capsule", title.lower()) and norm(drug_name) == "apixaban":
        flags.append("multiple_or_nonstandard_apixaban_presentation")
    if re.search(r"injection|intravenous|intramuscular", title.lower()):
        flags.append("injection_or_parenteral_presentation_check_route")
    if re.search(r"extended.?release|delayed.?release|24.?hour|sustained.?release|er tablet|xr tablet", title.lower()):
        flags.append("modified_release_formulation_check")
    if not candidate.get("setid"):
        flags.append("missing_setid")
    if candidate.get("detail_error"):
        flags.append("label_detail_retrieval_error")
    if candidate.get("match") != "exact_normalized_product_name":
        flags.append("name_match_not_exact")
    return flags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=None,
                        help="Raw API JSON snapshot; defaults to newest shortlist_label_api_raw_*.json")
    args = parser.parse_args()

    raw_path = args.raw
    if raw_path is None:
        files = sorted(RAW.glob("shortlist_label_api_raw_*.json"))
        if not files:
            raise FileNotFoundError("No shortlist_label_api_raw_*.json found in DataMapping/review/02_Raw_API_Data; run check_shortlist_labels.py first")
        raw_path = files[-1]
    if not raw_path.is_absolute():
        raw_path = ROOT / raw_path

    payload = read_json(raw_path)
    patient_meds = load_patient_meds()

    # Keep API/source evidence separate but count unique SPL SetIDs once.
    unique = {}
    drug_summary = []
    for drug in payload.get("results", []):
        name = drug.get("drug_name", "")
        dbid = drug.get("drugbank_id", "")
        meds = patient_meds.get(norm(name), [])
        all_candidates = []
        api_summary = {}
        for api, result in drug.get("sources", {}).items():
            candidates = result.get("candidates", [])
            api_summary[api] = {
                "status": result.get("status", ""),
                "total_reported": result.get("total_reported", ""),
                "returned": result.get("returned", len(candidates)),
                "truncated": result.get("search_truncated", False),
                "error": result.get("error", ""),
            }
            for c in candidates:
                row = {
                    "drugbank_id": dbid,
                    "drug_name": name,
                    "api_source": c.get("source", api),
                    "setid": c.get("setid", ""),
                    "record_id": c.get("record_id", ""),
                    "version": c.get("version", ""),
                    "effective_time": c.get("effective_time", ""),
                    "published_date": c.get("published_date", ""),
                    "title": c.get("title", ""),
                    "product_names": flatten_text(c.get("product_names")),
                    "route": flatten_text(c.get("route")),
                    "manufacturer": flatten_text(c.get("manufacturer")),
                    "match": c.get("match", ""),
                    "match_rank": c.get("match_rank", ""),
                    "review_required": True,
                    "detail_error": c.get("detail_error", ""),
                    "section_names": ";".join(sorted((c.get("sections") or {}).keys())),
                    "section_count": len(c.get("sections") or {}),
                    "patient_records": len(meds),
                    "patient_doses": " | ".join(sorted({m["dose"] for m in meds})),
                    "patient_routes": " | ".join(sorted({m["route"] for m in meds})),
                    "patient_frequencies": " | ".join(sorted({m["frequency"] for m in meds})),
                    "flags": ";".join(candidate_flags(name, c)),
                    "draft_decision": "uncertain",
                    "decision_reason": "Candidate evidence only. Verify exact active ingredient, strength, dosage form, route and complete SPL before approval.",
                }
                if c.get("setid"):
                    key = (norm(name), c["setid"])
                    unique.setdefault(key, {"drug_name": name, "drugbank_id": dbid,
                                            "setid": c["setid"], "sources": set(),
                                            "titles": set(), "routes": set(),
                                            "flags": set(), "rows": []})
                    unique[key]["sources"].add(api)
                    unique[key]["titles"].add(c.get("title", ""))
                    unique[key]["routes"].update(c.get("route", []) if isinstance(c.get("route"), list) else [c.get("route", "")])
                    unique[key]["flags"].update(candidate_flags(name, c))
                    unique[key]["rows"].append(row)
                all_candidates.append(row)

        drug_summary.append({
            "drugbank_id": dbid,
            "drug_name": name,
            "patient_record_count": len(meds),
            "patient_doses": " | ".join(sorted({m["dose"] for m in meds})),
            "patient_routes": " | ".join(sorted({m["route"] for m in meds})),
            "dailymed_status": api_summary.get("dailymed", {}).get("status", ""),
            "dailymed_total_reported": api_summary.get("dailymed", {}).get("total_reported", ""),
            "dailymed_returned": api_summary.get("dailymed", {}).get("returned", ""),
            "dailymed_truncated": api_summary.get("dailymed", {}).get("truncated", ""),
            "openfda_status": api_summary.get("openfda", {}).get("status", ""),
            "openfda_total_reported": api_summary.get("openfda", {}).get("total_reported", ""),
            "openfda_returned": api_summary.get("openfda", {}).get("returned", ""),
            "openfda_truncated": api_summary.get("openfda", {}).get("truncated", ""),
            "unique_setids_across_sources": sum(1 for k in unique if k[0] == norm(name)),
            "draft_status": "REVIEW REQUIRED — no automatic approvals",
        })

    unique_rows = []
    for item in unique.values():
        unique_rows.append({
            "drugbank_id": item["drugbank_id"],
            "drug_name": item["drug_name"],
            "setid": item["setid"],
            "sources": ";".join(sorted(item["sources"])),
            "source_count": len(item["sources"]),
            "titles": " || ".join(sorted(x for x in item["titles"] if x)),
            "routes": " | ".join(sorted(x for x in item["routes"] if x)),
            "flags": ";".join(sorted(item["flags"])),
            "candidate_api_rows": len(item["rows"]),
            "draft_decision": "uncertain",
            "review_reason": "Deduplicated SPL identity across APIs; verify complete label and exact product presentation before approval.",
        })

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidates_out = EVIDENCE / "label_validation_candidates.csv"
    unique_out = EVIDENCE / "label_validation_unique_setids.csv"
    summary_out = EVIDENCE / "label_validation_drug_summary.csv"
    meta_out = EVIDENCE / "label_validation_run.json"

    write_csv(candidates_out, [r for d in payload.get("results", []) for api in d.get("sources", {}).values()
                               for c in api.get("candidates", [])
                               for r in [{
                                   "drugbank_id": d.get("drugbank_id", ""),
                                   "drug_name": d.get("drug_name", ""),
                                   "api_source": c.get("source", ""),
                                   "setid": c.get("setid", ""),
                                   "record_id": c.get("record_id", ""),
                                   "version": c.get("version", ""),
                                   "effective_time": c.get("effective_time", ""),
                                   "published_date": c.get("published_date", ""),
                                   "title": c.get("title", ""),
                                   "product_names": flatten_text(c.get("product_names")),
                                   "route": flatten_text(c.get("route")),
                                   "manufacturer": flatten_text(c.get("manufacturer")),
                                   "match": c.get("match", ""),
                                   "match_rank": c.get("match_rank", ""),
                                   "detail_error": c.get("detail_error", ""),
                                   "section_names": ";".join(sorted((c.get("sections") or {}).keys())),
                                   "flags": ";".join(candidate_flags(d.get("drug_name", ""), c)),
                                   "draft_decision": "uncertain",
                                   "decision_reason": "Candidate only; verify exact product and full SPL manually."
                               }]])
    write_csv(unique_out, unique_rows)
    write_csv(summary_out, drug_summary)
    meta_out.write_text(json.dumps({
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "input_snapshot": str(raw_path.relative_to(ROOT)),
        "drugs": len(drug_summary),
        "api_candidate_rows": sum(len(v.get("candidates", [])) for d in payload.get("results", []) for v in d.get("sources", {}).values()),
        "unique_drug_setid_pairs": len(unique_rows),
        "patient_medication_drug_names_compared": sorted({m["drug_name"] for values in patient_meds.values() for m in values}),
        "policy": "No automatic keep decisions. DailyMed and openFDA can index the same SPL; matching SetIDs are deduplicated.",
        "outputs": [str(p.relative_to(ROOT)) for p in (candidates_out, unique_out, summary_out)]
    }, indent=2), encoding="utf-8")

    print("Label validation evidence report completed.")
    print(f"Drugs: {len(drug_summary)}")
    print(f"API candidate rows: {sum(len(v.get('candidates', [])) for d in payload.get('results', []) for v in d.get('sources', {}).values())}")
    print(f"Unique drug/SetID pairs: {len(unique_rows)}")
    print("No labels were automatically approved.")
    print(f"Created: {candidates_out}")
    print(f"Created: {unique_out}")
    print(f"Created: {summary_out}")
    print(f"Created: {meta_out}")


if __name__ == "__main__":
    main()
