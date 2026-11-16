# PrimeKG → DailyMed and openFDA

> Historical implementation. Use [DataMapping](../DataMapping/README.md) for the unified mapper and patient-viewer outputs. The files below are retained as the original mapping experiment.

Save ALL your pasted relationship rows in `input.csv` with the headers shown in `sample_primekg.csv`. The sample contains only three rows from the supplied preview, not the full input. Quote cells containing commas; export as UTF-8 CSV. The script reads all rows; it does not sample them.

## Run

Python 3.10+; no packages to install:

```powershell
python primekg_mapper.py input.csv --output mapping_output
```

On Windows, `py` can replace `python`. To try the supplied sample, replace `input.csv` with `sample_primekg.csv`.

Optional free openFDA key (supported as a Basic Auth username, never saved in provenance):

```powershell
$env:OPENFDA_API_KEY = 'YOUR_KEY'
python primekg_mapper.py input.csv
```

## Outputs and interpretation

- `relationships_mapped.csv`: every original column and row, plus x/y lookup IDs, source statuses and candidate SetIDs. Shared drug lookup results repeat across relationship rows. Non-drug endpoints get `not_drug`; proteins and diseases are never searched.
- `drugs.csv`: one lookup per unique `(source, ID, original name)` entity. Conflicting names for an ID stay separate for review.
- `label_candidates.csv`: one row per returned label candidate; exact normalized full product-name comparison, SetID, available RxCUIs, warnings, boxed warnings, adverse reactions, interactions and contraindications excerpts. Use lookup IDs to join to relationships.
- `mapping_full.json`: full extracted candidate sections, metadata, request URLs, retrieval times, cache hits and raw-response file paths. `cache/` stores original API response bodies.

Every nonempty search is marked for manual review. “Exact normalized product name” ignores case/punctuation/spacing only; it does not establish an exact formulation, salt equivalence, strength, route or manufacturer. Phrase/title candidates are unverified. No candidate is automatically selected. Multiple labels may be different products or repackagers. RxCUIs, when supplied, may describe products rather than ingredients. Missing IDs remain blank; IDs are never derived from DrugBank identifiers or invented.

Name-only matching can miss synonyms or salts. No-results means only that this query found no labels; an API error is reported separately. This maps entities to label candidates; it does not validate PrimeKG indications, contraindications or drug–drug edges, and a label interaction excerpt is not evidence about the particular drug pair in a relationship.

Defaults: at most 10 candidates per drug per API, one second between network requests, five attempts for temporary failures, 45-second request timeout, seven-day disk cache. Use `--max-candidates 100`, `--delay 2`, `--cache-hours 24`, or `--refresh` as needed. `total_reported`, `returned` and `search_truncated` expose bounded searches. DailyMed label-detail failures retain candidates with an error. Search-level errors do not stop other drugs/APIs. Cached results retain their original retrieval date; refresh for a new snapshot.

Excerpts default to 1,500 characters per section with explicit truncation flags; change using `--excerpt-chars` (maximum 10,000). CSV uses proper quoting and UTF-8 BOM. Full content stays in JSON/cache. Original input fields are never truncated or rewritten; identifiers should be imported into Excel as Text to avoid automatic conversion. Treat CSVs as data: original fields can contain spreadsheet formulas, so use a text import with formula execution disabled. No missing section implies absence of clinical risk.

## Postman

Import `primekg_postman_collection.json`. Each request runs independently: Method GET, Authorization No Auth, Body none. Collection variables: `drug_name` initially Rotigotine, `setid` initially blank. Copy a real SetID from a search response before running either SetID request. Do not paste a DrugBank ID into `setid`.

| Request | URL | Params | Accept header |
|---|---|---|---|
| DailyMed name | `https://dailymed.nlm.nih.gov/dailymed/services/v2/spls.json` | `drug_name={{drug_name}}`, `name_type=both`, `pagesize=10`, `page=1` | `application/json` |
| DailyMed label | `https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{{setid}}.xml` | none | `*/*` |
| openFDA name | `https://api.fda.gov/drug/label.json` | `search=openfda.generic_name:"{{drug_name}}" OR openfda.brand_name:"{{drug_name}}"`, `limit=10`, `skip=0` | `application/json` |
| openFDA SetID | `https://api.fda.gov/drug/label.json` | `search=set_id:"{{setid}}"`, `limit=1` | `application/json` |

Enter query values in Postman's Params tab; let Postman encode spaces and quotes. No JSON request bodies. For openFDA only, optionally switch Authorization to Basic Auth with your API key as username and blank password. Do not share exported keys. A label returned through DailyMed need not exist in openFDA. Compare returned `openfda.generic_name`/`brand_name`, manufacturer, route and other product details; a quoted search is not a guaranteed full-name exact match. For additional pages, increment DailyMed `page`; increase openFDA `skip` by the request's `limit`.

Official documentation verified November 2, 2026:

- [DailyMed v2 name-search parameters](https://dailymed.nlm.nih.gov/dailymed/webservices-help/v2/spls_api.cfm)
- [DailyMed label XML](https://dailymed.nlm.nih.gov/dailymed/webservices-help/v2/spls_setid_api.cfm)
- [openFDA query parameters](https://open.fda.gov/apis/query-parameters/)
- [openFDA authentication and quotas](https://open.fda.gov/apis/authentication/)

The current authentication page says an API key is required, while also listing no-key quotas (240 requests/minute, 1,000/day per IP). Configure a free key if unauthenticated calls are rejected or for larger runs. Key quota currently lists 120,000/day. The script's conservative pacing does not prevent daily quota exhaustion.

