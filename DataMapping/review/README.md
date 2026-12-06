# Drug-label review (development patients)

A manual check of the FDA drug labels found for the **development patients**
(`Patients/data/patient_001-003.json`: apixaban, fosinopril, rotigotine, lepirudin).
It looks at whether an automatic name match really is the patient's product (same
single ingredient, strength and route), which a name search cannot guarantee.

This review is **not part of the main pipeline**. The final run on the four evaluation
patients (DP001-DP004) used the API label candidates without manual review; the paper
reports this as a limitation. The review supports the paper's statement that, of the
development patients' 26 candidate labels, 3 were rejected.

## Result

`04_Label_Review/label_review.csv` (one row per drug and SetID, reviewed 2026-11-23):

| Drug | Candidate labels | Kept | Rejected | Reason |
|---|---|---|---|---|
| Apixaban | 11 | 10 | 1 | Label covers only 2.5 mg tablets; the patient takes 5 mg |
| Fosinopril | 14 | 12 | 2 | Combination product (fosinopril + hydrochlorothiazide) |
| Rotigotine | 1 | 1 | 0 | |
| **Total** | **26** | **23** | **3** | |

Lepirudin has no current label in DailyMed or openFDA (only historical FDA and EU records,
and its EU authorization was withdrawn in 2012); the search record is in `05_Missing_Labels/missing_labels.csv`.

## Folders

| Folder | Contents |
|---|---|
| `01_Scripts/` | The four review scripts (steps 1-4 below) |
| `02_Raw_API_Data/` | Step 1 output: label candidates found by DailyMed and openFDA |
| `03_Extracted_Evidence/` | Steps 2-4 output: deduplicated SetIDs, product-level evidence and automatic triage |
| `04_Label_Review/` | The human keep/reject decisions (`label_review.csv`, with an Excel copy) |
| `05_Missing_Labels/` | Search record for lepirudin, which has no current label |
| `06_Drug_Selection/` | A draft 20-drug shortlist proposed for review; not used by the evaluation patients |

## Re-running the scripts (optional)

Run from the repository root, in order. Steps 1 and 3 call the live DailyMed/openFDA
APIs. No script approves a label; the decisions in `04_Label_Review/` were made by hand.

```
python DataMapping/review/01_Scripts/check_shortlist_labels.py --refresh
python DataMapping/review/01_Scripts/label_validation.py
python DataMapping/review/01_Scripts/build_spl_product_level_evidence_fixed.py
python DataMapping/review/01_Scripts/automated_label_investigator_v2.py
```

Two intermediate files are not included, so steps 2 and 4 need the steps before them
to be re-run first: the raw API snapshot `shortlist_label_api_raw_<time>.json` (step 1)
and `spl_product_level_evidence_v1.csv` (step 3). `spl_product_level_evidence_v2.csv`
is an earlier extraction in a different column format, kept for reference only.
