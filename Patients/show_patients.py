"""Read fictional patient files and display each patient's information.

Usage:
    python show_patients.py                  # show every patient in data/
    python show_patients.py data/patient_002.json
    python show_patients.py --no-mapping     # skip the PrimeKG/label mapping lookup

Standard library only. The drug-mapping lookup reads
Datasets_Mapping/mapping_output/drugs.csv and relationships_mapped.csv when present.
All patients are fictional; this is a research prototype, not clinical advice.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
MAPPING_DIR = HERE.parent / "Datasets_Mapping" / "mapping_output"
REQUIRED = ("patient_id", "name", "age", "sex", "conditions", "medications")


def load_patient(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        patient = json.load(f)
    missing = [k for k in REQUIRED if k not in patient]
    if missing:
        raise ValueError(f"{path.name}: missing fields {missing}")
    return patient


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_mapping() -> tuple[dict, list]:
    """Return ({drugbank_id: drugs.csv row}, relationship rows)."""
    drugs = {r["entity_id"]: r for r in read_csv(MAPPING_DIR / "drugs.csv")}
    rels = read_csv(MAPPING_DIR / "relationships_mapped.csv")
    return drugs, rels


def parse_ids(cell: str) -> list[str]:
    try:
        return json.loads(cell) if cell else []
    except json.JSONDecodeError:
        return []


def table(rows: list[list], headers: list[str], indent: str = "  ") -> str:
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)]

    def line(r):
        return indent + "  ".join(str(c).ljust(w) for c, w in zip(r, widths))

    out = [line(headers), indent + "  ".join("-" * w for w in widths)]
    out += [line(r) for r in rows]
    return "\n".join(out)


def section(title: str) -> str:
    return f"\n{title}\n{'-' * len(title)}"


def display(patient: dict, drugs: dict, rels: list) -> None:
    bar = "=" * 72
    print(f"\n{bar}\nPATIENT {patient['patient_id']}: {patient['name']}")
    print(f"{patient['age']}-year-old {patient['sex']}, {patient.get('weight_kg', '?')} kg\n{bar}")

    print(section("Conditions"))
    print(table([[c["name"], c.get("since", ""),
                  f"{c['primekg_source']}:{c['primekg_id']}" if c.get("primekg_id") else "(not mapped)"]
                 for c in patient["conditions"]], ["Condition", "Since", "PrimeKG ID"]))

    print(section(f"Medications ({len(patient['medications'])})"))
    print(table([[m["drug_name"], m.get("drugbank_id", ""), m.get("dose", ""), m.get("route", ""),
                  m.get("frequency", ""), m.get("indication", "")] for m in patient["medications"]],
                ["Drug", "DrugBank", "Dose", "Route", "Frequency", "Indication"]))

    if patient.get("symptoms"):
        print(section("Symptoms"))
        print(table([[s["name"], s.get("onset", ""), s.get("severity", ""), s.get("note", "")]
                     for s in patient["symptoms"]], ["Symptom", "Onset", "Severity", "Note"]))

    if patient.get("labs"):
        print(section("Labs"))
        print(table([[lab["test"], f"{lab['value']} {lab['unit']}", lab.get("date", "")]
                     for lab in patient["labs"]], ["Test", "Result", "Date"]))

    if patient.get("notes"):
        print(section("Notes"))
        print(f"  {patient['notes']}")

    if drugs:
        print(section("Drug mapping (from Datasets_Mapping output)"))
        for m in patient["medications"]:
            row = drugs.get(m.get("drugbank_id", ""))
            if not row:
                print(f"  {m['drug_name']}: not in mapping output")
                continue
            print(f"  {m['drug_name']}: DailyMed={row['dailymed_status']} "
                  f"({len(parse_ids(row['dailymed_setids']))} setids), "
                  f"openFDA={row['openfda_status']} ({len(parse_ids(row['openfda_setids']))} setids)")

        ids = {m.get("drugbank_id") for m in patient["medications"]}
        cond_ids = {c.get("primekg_id") for c in patient["conditions"] if c.get("primekg_id")}
        hits = []
        for r in rels:
            x, y = r["x_id"], r["y_id"]
            if x in ids and (y in ids or (r["y_type"] == "disease" and y in cond_ids)):
                hits.append([r["display_relation"], r["x_name"], r["y_name"]])
        print(section("PrimeKG relationships among this patient's drugs/conditions"))
        print(table(hits, ["Relation", "From", "To"]) if hits else "  (none in the sample mapping)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", type=Path, help="patient JSON files (default: data/*.json)")
    ap.add_argument("--no-mapping", action="store_true", help="skip drug mapping lookup")
    args = ap.parse_args(argv)

    files = args.files or sorted(DATA_DIR.glob("patient_*.json"))
    if not files:
        print(f"No patient files found in {DATA_DIR}", file=sys.stderr)
        return 1
    drugs, rels = ({}, []) if args.no_mapping else load_mapping()

    status = 0
    for f in files:
        try:
            display(load_patient(f), drugs, rels)
        except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
            print(f"Could not read {f}: {e}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
