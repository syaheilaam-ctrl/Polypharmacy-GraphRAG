from pathlib import Path
from shutil import copy2
import csv
import argparse
from datetime import datetime

ROOT = Path(__file__).resolve().parent
FOLDERS = {
    "01_Scripts": [],
    "02_Raw_API_Data": [],
    "03_Extracted_Evidence": [],
    "04_Label_Review": [],
    "05_Missing_Labels": [],
    "06_Drug_Selection": [],
    "07_Archive": [],
}

# Files are matched by exact filename or safe filename pattern.
# Scripts stay in the review root so their current HERE-based paths are not broken.
ARCHIVE_EXACT = {
    "DailyMed_SPL_Evidence_Review_Draft.xlsx",
    "Polypharmacy_SPL_Review_Workbook_Draft.xlsx",
    "Polypharmacy_SPL_Review_Workbook_v2.xlsx",
    "Polypharmacy_SPL_Review_Workbook_v2_Priority4.xlsx",
    "Polypharmacy_SPL_Review_Workbook_v3_Annotated.xlsx",
    "Polypharmacy_Label_Review_Consolidated_v4.xlsx",
    "label_review_working_master.csv",
    "label_review_candidate_evidence_v2.csv",
    "spl_product_evidence.csv",
    "spl_fetch_errors.csv",
    "spl_product_evidence_v2.csv",
    "spl_fetch_errors_v2.csv",
}
RAW_EXACT = {
    "shortlist_label_api_raw_20261123_034220.json",
}
EVIDENCE_EXACT = {
    "spl_product_level_evidence_v1.csv",
    "spl_product_level_errors_v1.csv",
    "label_validation_candidates.csv",
    "label_validation_unique_setids.csv",
    "label_validation_drug_summary.csv",
    "label_validation_run.json",
}
REVIEW_EXACT = {
    "label_review.csv",
    "label_review_consolidated_v2.csv",
    "Polypharmacy_Label_Review_Consolidated_v4.xlsx",
}
MISSING_EXACT = {
    "missing_labels.csv",
    "missing_labels_updated_v2.csv",
}
DRUG_EXACT = {
    "Task3_Selected_Drugs_Proposal.csv",
}

def category(name):
    if name in ARCHIVE_EXACT:
        return "07_Archive"
    if name in RAW_EXACT or ("shortlist_label_api_candidates" in name) or ("shortlist_label_api_summary" in name):
        return "02_Raw_API_Data"
    if name in EVIDENCE_EXACT or name.startswith("spl_product_level_") or name.startswith("spl_fetch_errors_v1"):
        return "03_Extracted_Evidence"
    if name in MISSING_EXACT or "missing_label" in name.lower():
        return "05_Missing_Labels"
    if name in DRUG_EXACT or "selected_drug" in name.lower():
        return "06_Drug_Selection"
    if name in REVIEW_EXACT or name.startswith("label_review"):
        return "04_Label_Review"
    if name.endswith(".py"):
        return "01_Scripts"
    return None

def main():
    parser = argparse.ArgumentParser(
        description="Safely organize DataMapping/review files. Default is dry-run; use --apply to copy."
    )
    parser.add_argument("--apply", action="store_true", help="Copy files into organized folders; originals remain untouched.")
    args = parser.parse_args()

    for folder in FOLDERS:
        (ROOT / folder).mkdir(exist_ok=True)

    planned = []
    for path in ROOT.iterdir():
        if not path.is_file() or path.name == Path(__file__).name:
            continue
        dest_folder = category(path.name)
        if not dest_folder:
            continue
        dest = ROOT / dest_folder / path.name
        planned.append((path, dest))

    print(f"Review folder: {ROOT}")
    print(f"Files matched for organization: {len(planned)}")
    for src, dest in planned:
        status = "COPY" if args.apply else "WOULD COPY"
        print(f"{status}: {src.name} -> {dest.parent.name}/{dest.name}")

    if not args.apply:
        print("\nDRY RUN ONLY. No files were copied or moved.")
        print("If this plan looks correct, run:")
        print("python DataMapping/review/organize_review_folder.py --apply")
        return

    copied = 0
    skipped = 0
    for src, dest in planned:
        if dest.exists():
            # Never overwrite a file already in the destination.
            skipped += 1
            print(f"SKIP (already exists): {dest}")
            continue
        copy2(src, dest)
        copied += 1

    manifest = ROOT / "organization_manifest.csv"
    with manifest.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["source_file", "organized_copy", "action"])
        for src, dest in planned:
            action = "COPIED" if dest.exists() else "NOT_COPIED"
            writer.writerow([str(src), str(dest), action])

    print(f"\nFinished. Copied: {copied}; skipped existing destinations: {skipped}.")
    print("Original files were NOT moved, deleted, or overwritten.")
    print(f"Manifest: {manifest}")
    print("\nIMPORTANT: Scripts remain in the original review folder. Run them from the original paths until their input/output paths are deliberately updated.")

if __name__ == "__main__":
    main()
