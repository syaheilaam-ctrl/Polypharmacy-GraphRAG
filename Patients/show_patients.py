"""Read fictional patient files and display each patient's information.

Usage:
    python show_patients.py                  # show every patient in data/
    python show_patients.py data/patient_002.json
    python show_patients.py --no-mapping     # skip the PrimeKG/label mapping lookup

Standard library only. The drug-mapping lookup reads
DataMapping/output/drugs.csv and relationships_mapped.csv when present.
All patients are fictional; this is a research prototype, not clinical advice.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
MAPPING_DIR = HERE.parent / "DataMapping" / "output"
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


def load_mapping(folder: Path = MAPPING_DIR) -> tuple[dict, list]:
    """Return drug rows grouped by (namespace, ID), and relationship rows."""
    drugs = {}
    for row in read_csv(folder / "drugs.csv"):
        drugs.setdefault((row['entity_source'], row['entity_id']), []).append(row)
    rels = read_csv(folder / "relationships_mapped.csv")
    return drugs, rels


def mapped_patient(patient: dict, source: Path, folder: Path) -> dict:
    """Use normalized data only when it was generated from this exact input."""
    manifest_path = folder / 'manifest.json'
    if not manifest_path.exists():
        return patient
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if digest not in {p['sha256'] for p in manifest.get('inputs', {}).get('patients', [])}:
        print('  Mapping snapshot does not match this patient input; rerun DataMapping.', file=sys.stderr)
        return patient
    for filename in manifest.get('mapped_patient_files', []):
        # Filenames in our generated manifest are basenames only.
        if Path(filename).name != filename:
            raise ValueError('Invalid mapped patient filename')
        normalized = load_patient(folder / 'mapped_patients' / filename)
        if normalized['patient_id'] == patient['patient_id']:
            return normalized
    return patient


def mapping_text(item: dict) -> str:
    mapping = item.get('primekg_mapping', {})
    if mapping.get('status') == 'mapped':
        return f"{item['primekg_source']}:{item['primekg_id']} ({mapping['method']})"
    if mapping:
        return f"({mapping['status']})"
    if item.get('primekg_id'):
        return f"{item.get('primekg_source')}:{item['primekg_id']} (input ID)"
    return '(not mapped)'


def patient_relationships(patient: dict, rels: list) -> list[list]:
    nodes = set()
    for medication in patient.get('medications', []):
        mapping = medication.get('primekg_mapping', {})
        if mapping:
            if mapping['status'] == 'mapped':
                nodes.add((mapping['primekg_source'], 'drug', mapping['primekg_id']))
        elif medication.get('drugbank_id'):
            nodes.add(('DrugBank', 'drug', medication['drugbank_id']))
    for category in ('conditions', 'symptoms'):
        for item in patient.get(category, []):
            if item.get('primekg_id'):
                nodes.add((item.get('primekg_source'), item.get('primekg_type') or 'disease',
                           item['primekg_id']))
    hits = []
    for row in rels:
        endpoints = [tuple(row[f'{side}_{k}'] for k in ('source', 'type', 'id'))
                     for side in ('x', 'y')]
        if all(endpoint in nodes for endpoint in endpoints):
            hits.append([row.get('display_relation') or row['relation'], row['x_name'], row['y_name']])
    return hits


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
                  mapping_text(c)]
                 for c in patient["conditions"]], ["Condition", "Since", "PrimeKG ID"]))

    print(section(f"Medications ({len(patient['medications'])})"))
    print(table([[m["drug_name"], m.get("drugbank_id", ""), m.get("dose", ""), m.get("route", ""),
                  m.get("frequency", ""), m.get("indication", "")] for m in patient["medications"]],
                ["Drug", "DrugBank", "Dose", "Route", "Frequency", "Indication"]))

    if patient.get("symptoms"):
        print(section("Symptoms"))
        print(table([[s["name"], s.get("onset", ""), s.get("severity", ""),
                      mapping_text(s), s.get("note", "")]
                     for s in patient["symptoms"]], ["Symptom", "Onset", "Severity", "PrimeKG ID", "Note"]))

    if patient.get("labs"):
        print(section("Labs"))
        print(table([[lab["test"], f"{lab['value']} {lab['unit']}", lab.get("date", "")]
                     for lab in patient["labs"]], ["Test", "Result", "Date"]))

    if patient.get("notes"):
        print(section("Notes"))
        print(f"  {patient['notes']}")

    if drugs:
        print(section("Drug mapping (from DataMapping output; label candidates require review)"))
        for m in patient["medications"]:
            mapping = m.get('primekg_mapping', {})
            key = ((mapping.get('primekg_source'), mapping.get('primekg_id')) if mapping
                   else ('DrugBank', m.get('drugbank_id', '')))
            rows = drugs.get(key, [])
            if not rows:
                print(f"  {m['drug_name']}: not in mapping output")
                continue
            for row in rows:
                print(f"  {m['drug_name']}: DailyMed={row['dailymed_status']} "
                      f"({len(parse_ids(row['dailymed_setids']))} setids), "
                      f"openFDA={row['openfda_status']} ({len(parse_ids(row['openfda_setids']))} setids)")

        hits = patient_relationships(patient, rels)
        print(section("PrimeKG relationships among this patient's drugs/conditions"))
        print(table(hits, ["Relation", "From", "To"]) if hits else "  (none in the sample mapping)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", type=Path, help="patient JSON files (default: data/*.json)")
    ap.add_argument("--no-mapping", action="store_true", help="skip drug mapping lookup")
    ap.add_argument('--mapping-dir', type=Path, default=MAPPING_DIR,
                    help='DataMapping output folder (default: DataMapping/output)')
    args = ap.parse_args(argv)

    files = args.files or sorted(DATA_DIR.glob("patient_*.json"))
    if not files:
        print(f"No patient files found in {DATA_DIR}", file=sys.stderr)
        return 1
    drugs, rels = ({}, []) if args.no_mapping else load_mapping(args.mapping_dir)

    status = 0
    for f in files:
        try:
            patient = load_patient(f)
            if not args.no_mapping:
                patient = mapped_patient(patient, f, args.mapping_dir)
            display(patient, drugs, rels)
        except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
            print(f"Could not read {f}: {e}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
