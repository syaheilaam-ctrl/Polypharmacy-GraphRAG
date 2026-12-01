"""
Safely remove exact duplicate files from DataMapping/review ROOT only.

- Dry-run by default.
- --apply deletes a root-level file ONLY if a nested file has the same
  filename AND identical SHA-256 content.
- Never deletes folders, nested files, or Python scripts.
- Keeps non-duplicate root files (including the organizer and manifest).
Run from the project root:
    python DataMapping/review/clean_review_duplicates.py
    python DataMapping/review/clean_review_duplicates.py --apply
"""
from pathlib import Path
import argparse
import hashlib

REVIEW_DIR = Path(__file__).resolve().parent
SKIP_SUFFIXES = {".py"}
SKIP_NAMES = {"organization_manifest.csv", "organize_review_folder.py",
              "clean_review_duplicates.py"}

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true",
                        help="Actually delete exact duplicate root-level files")
    args = parser.parse_args()

    root_files = [p for p in REVIEW_DIR.iterdir() if p.is_file()]
    nested_files = [p for p in REVIEW_DIR.rglob("*")
                    if p.is_file() and p.parent != REVIEW_DIR]

    nested_by_name = {}
    for p in nested_files:
        nested_by_name.setdefault(p.name.lower(), []).append(p)

    duplicates = []
    preserved = []

    for root_file in root_files:
        if root_file.name in SKIP_NAMES or root_file.suffix.lower() in SKIP_SUFFIXES:
            preserved.append((root_file, "script/manifest safety rule"))
            continue

        candidates = nested_by_name.get(root_file.name.lower(), [])
        if not candidates:
            preserved.append((root_file, "no nested file with same name"))
            continue

        root_hash = sha256(root_file)
        identical = [p for p in candidates if sha256(p) == root_hash]
        if identical:
            duplicates.append((root_file, identical))
        else:
            preserved.append((root_file, "same-name nested file differs; preserved"))

    print(f"Review folder: {REVIEW_DIR}")
    print(f"Exact root duplicates found: {len(duplicates)}")
    for root_file, copies in duplicates:
        print(f"DUPLICATE ROOT COPY: {root_file.name}")
        for copy in copies:
            print(f"    Keeping nested copy: {copy.relative_to(REVIEW_DIR)}")

    print(f"\nRoot files preserved: {len(preserved)}")
    for path, reason in preserved:
        print(f"KEEP: {path.name} ({reason})")

    if not args.apply:
        print("\nDRY RUN ONLY. No files were deleted.")
        print("If this plan looks correct, run:")
        print("python DataMapping/review/clean_review_duplicates.py --apply")
        return

    deleted = 0
    for root_file, _copies in duplicates:
        # Recheck at deletion time.
        if not root_file.exists():
            continue
        current_hash = sha256(root_file)
        still_has_copy = any(p.exists() and sha256(p) == current_hash
                             for p in _copies)
        if still_has_copy:
            root_file.unlink()
            print(f"DELETED exact duplicate root copy: {root_file.name}")
            deleted += 1
        else:
            print(f"SKIPPED (nested copy changed): {root_file.name}")

    print(f"\nFinished. Deleted exact duplicate root copies: {deleted}")
    print("All numbered-folder copies and all Python scripts were preserved.")

if __name__ == "__main__":
    main()
