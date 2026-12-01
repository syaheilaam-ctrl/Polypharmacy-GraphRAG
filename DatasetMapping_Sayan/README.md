# PrimeKG → openFDA drug labels

Reads rows from PrimeKG's `kg.csv`, looks up each drug in the
[openFDA drug label API](https://open.fda.gov/apis/drug/label/), and writes the
label details (boxed warning, warnings, contraindications, indications, dosage,
adverse reactions, interactions, and more) to a new CSV.

```
primekg_fda/
├── main.py             # entry point: CLI, picks rows, calls the API layer, writes the CSV
├── primekg_loader.py   # reads kg.csv in chunks and selects rows (never loads all 8.1M rows)
├── fda_api/            # everything that talks to openFDA
│   ├── __init__.py     # the only thing main.py imports from
│   ├── client.py       # HTTP session, API key, retries, rate limiting, error handling
│   └── drug_labels.py  # /drug/label search, best-match picking, label → CSV columns
├── requirements.txt
├── .env.example        # copy to .env and add your API key
└── .gitignore
```

## 1. Set up Python 3.12 on a MacBook Pro

Open Terminal and run these one block at a time.

```bash
# Homebrew (skip if `brew --version` already works)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Apple Silicon (M-series chips) only: put brew on your PATH. Intel Macs can skip this.
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"

# Python 3.12
brew install python@3.12
python3.12 --version            # should print Python 3.12.x
```

Create the project's virtual environment and install the dependencies:

```bash
cd ~/path/to/primekg_fda        # wherever you unzipped this project
python3.12 -m venv .venv
source .venv/bin/activate       # prompt now starts with (.venv)
python --version                # Python 3.12.x
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Run `source .venv/bin/activate` again in every new Terminal window. Homebrew's
Python refuses `pip install` outside a virtual environment
("externally-managed-environment"); that's expected, so always install inside `.venv`.
In VS Code, pick the interpreter with Cmd+Shift+P → "Python: Select Interpreter" → `.venv`.

## 2. Download PrimeKG

macOS has `curl` built in (`wget` isn't installed by default). The file is roughly 1 GB.

```bash
mkdir -p ~/data/primekg
curl -L -o ~/data/primekg/kg.csv https://dataverse.harvard.edu/api/access/datafile/6180620
head -3 ~/data/primekg/kg.csv   # quick check: header + first rows
```

## 3. Add your openFDA API key

openFDA says a key is required; it's free. Request one at
https://open.fda.gov/apis/authentication/, then:

```bash
cp .env.example .env
open -e .env                    # paste the key after OPENFDA_API_KEY=
```

You can also set `PRIMEKG_CSV=/Users/you/data/primekg/kg.csv` in `.env` so you
don't have to pass `--input` each time. `.env` is git-ignored.

## 4. Run

```bash
python main.py --input ~/data/primekg/kg.csv
```

Results go to `output/primekg_fda_labels.csv`. Other examples:

```bash
python main.py -i ~/data/primekg/kg.csv --select first                # literally rows 1–20
python main.py -i ~/data/primekg/kg.csv --relations indication -n 50   # drug → disease rows
python main.py -i ~/data/primekg/kg.csv --max-chars 32000 -o output/excel_safe.csv
python main.py --help
```

### Which 20 rows?

`kg.csv` starts with protein–protein edges, so its literal first 20 rows
contain no drugs and there's nothing to look up. `--select` controls this:

| `--select` | Rows used |
|---|---|
| `unique-drug` (default) | First 20 rows that each bring in a drug not seen yet, so you get 20 different drugs |
| `drug` | First 20 rows involving a drug (may repeat one drug, e.g. its 20 protein targets) |
| `first` | Rows 1–20 exactly as they are (all marked `skipped_no_drug`) |

To change how many rows are used, pass `-n` (e.g. `-n 100`), or change
`DEFAULT_ROWS` near the top of `main.py`.

### Only rows from X to Y

`--start` and `--end` limit the run to a range of `kg.csv` rows (both included).
Row numbers are 0-based and don't count the header, the same numbers as the
`kg_row` output column. (In a text editor, row `N` is on line `N + 2`.)

```bash
python main.py --start 1000 --end 1999                  # drugs found in rows 1000–1999
python main.py --start 0 --end 99 --select first        # exactly rows 0–99, nothing filtered
python main.py --start 5000000 -n 50                    # first 50 drug rows from row 5,000,000 on
python main.py --start 0 --end 500000 --relations indication   # indication rows in that range
```

When `--end` is given, every matching row in the range is processed unless you
also pass `-n`. `--select` and `--relations` still apply inside the range.

The script reads the file in chunks and stops as soon as it has enough rows.
`--relations` narrows the rows to certain edge types. The drug-related ones are
`indication`, `contraindication`, `"off-label use"` (quote it), `drug_protein`,
`drug_drug` and `drug_effect`.

## Output columns

There's one output row per drug in each selected KG row. A `drug_drug` edge
gives two output rows, one per drug. The columns are:

- `kg_row`: 0-based row number in `kg.csv` (header not counted), then all 12 original PrimeKG columns.
- `drug_side` / `drug_name`: which end of the edge (`x` or `y`) is the drug, and its name.
- `fda_status`: `found`, `not_found`, `error`, or `skipped_no_drug`.
- `fda_match_type`: how the chosen label matched. From best to worst:
  `exact_generic_name`, `exact_substance_name`, `exact_brand_name`,
  `salt_or_variant` (e.g. METFORMIN HYDROCHLORIDE for Metformin), `partial_or_combination`.
- `fda_total_matches`: how many labels matched the search; `fda_search_query` is the exact query sent.
- Label identity: `fda_label_id`, `fda_set_id`, `fda_version`, `fda_effective_time`,
  `fda_dailymed_url` (opens the human-readable label on DailyMed).
- Product metadata: `fda_brand_name`, `fda_generic_name`, `fda_substance_name`,
  `fda_manufacturer_name`, `fda_product_type`, `fda_route`, `fda_application_number`,
  `fda_rxcui`, `fda_unii`, `fda_pharm_class_epc`, `fda_pharm_class_moa`.
- Label text: `fda_boxed_warning`, `fda_warnings_and_cautions`, `fda_warnings`,
  `fda_precautions`, `fda_contraindications`, `fda_indications_and_usage`,
  `fda_dosage_and_administration`, `fda_adverse_reactions`, `fda_drug_interactions`,
  `fda_use_in_specific_populations`, `fda_pregnancy`, `fda_overdosage`,
  `fda_mechanism_of_action`, plus OTC sections `fda_purpose`, `fda_do_not_use`,
  `fda_ask_doctor`, `fda_stop_use`.

Newer prescription labels put warnings in `warnings_and_cautions`, while older
and OTC labels use `warnings`, so check both.

## Good to know

- **Name matching is approximate.** PrimeKG uses DrugBank names and openFDA uses
  FDA names, so some drugs won't match. For example, DrugBank's "Acetylsalicylic acid"
  is "ASPIRIN" on labels. Many DrugBank entries are experimental compounds with
  no FDA label, so `not_found` is normal. Check `fda_match_type` before trusting a
  row. A more precise next step is mapping DrugBank IDs to UNII codes and searching
  `openfda.unii`.
- **Each drug costs one API request,** and repeated drugs are served from an
  in-memory cache. openFDA allows 240 requests/minute; the client stays under that
  and retries 429/5xx errors with backoff. An invalid key, a used-up daily quota, or
  no network stops the run, but rows finished so far are still saved.
- **Excel:** label sections can exceed Excel's 32,767-character cell limit. Use
  `--max-chars 32000` if you'll open the CSV in Excel. The file is UTF-8 with a BOM
  so Excel shows symbols like µ and ® correctly.
- **Adding fields:** edit `TEXT_FIELDS` / `OPENFDA_FIELDS` in `fda_api/drug_labels.py`
  (full field list: https://open.fda.gov/apis/drug/label/searchable-fields/).
- **More openFDA endpoints** (adverse events, recalls, NDC): add a module next to
  `drug_labels.py` that reuses `OpenFDAClient`, and export it from `fda_api/__init__.py`.
- openFDA label data isn't verified by FDA and isn't for clinical decisions; see the
  disclaimer on the openFDA label page.
- FYI: the PrimeKG repository now notes that it has been superseded by
  [OptimusKG](https://github.com/mims-harvard/OptimusKG).
