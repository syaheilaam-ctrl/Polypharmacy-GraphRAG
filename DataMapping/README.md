# Unified dataset mapping

`DataMapping` is the active mapping pipeline. It consolidates Sayan's chunked
PrimeKG loader, openFDA search/ranking helpers, metadata fields, and flattened FDA
schema with DailyMed SPL retrieval, persistent caching, provenance, and patient
entity normalization. The two superseded mapping implementations have been
removed; their source history remains in Git. Their historical outputs and raw
responses are retained locally in ignored `data/legacy_snapshots/` and are not
used by the active pipeline.

This stage prepares evidence for retrieval. The mapping command writes datasets;
the separate Neo4j command imports them as a graph. It does not perform vector
search, validate a clinical interaction, or generate risk reports.

## Folder guide

Start with `main.py` to run mapping, or `neo4j_loader.py` to import its results.
The other Python files are supporting modules, grouped by responsibility:

```text
DataMapping/
├── main.py                 # Mapping command and pipeline orchestration
├── neo4j_loader.py         # Neo4j command (delegates to graph/loader.py)
├── download_nodes.py       # Optional node-catalog download command
├── mapping/
│   ├── entities.py         # Match patient entities to real PrimeKG IDs
│   └── outputs.py          # Export CSV, JSON, label sections, and reports
├── sources/
│   ├── primekg.py          # Read and select PrimeKG relationships
│   ├── http.py             # Shared HTTP requests, caching, and retries
│   ├── labels.py           # DailyMed/openFDA candidates and SPL parsing
│   └── openfda.py          # Shared openFDA search, ranking, and schema helpers
├── graph/
│   ├── build.py            # Convert outputs to graph rows without a connection
│   └── loader.py           # Neo4j connection, schema, and batched writes
├── tests/                  # Offline mapping and graph tests
├── data/                   # Downloaded source data (ignored by Git)
├── output/                 # Generated datasets; unchanged output contract
└── neo4jkey/               # Local connection credentials (ignored by Git)
```

Settings and review files (`.env`, `aliases.json`, and entity overrides) stay at
the folder root. Existing command names, default paths, and output filenames are
unchanged. Internally, mapping runs through **sources → entity matching →
exports**; the separate graph command runs **saved exports → graph rows → Neo4j**.

## Quick start

Use Python 3.10+ and run these commands from the repository root (`py` may replace `python` on Windows):

```powershell
python -m pip install -r DataMapping/requirements.txt
python -m DataMapping.download_nodes
python -m DataMapping.main --input DataMapping/sample_primekg.csv --select first --all-rows --nodes DataMapping/data/nodes.csv
python Patients/show_patients.py
```

`python DataMapping/main.py ...` is also supported. Copy `DataMapping/.env.example` to `DataMapping/.env` to configure `OPENFDA_API_KEY` and an optional `PRIMEKG_CSV`. Real environment variables take precedence. The key is sent through HTTP Basic authentication only to openFDA, and is excluded from URLs, cache records, and the run manifest.

The checked-in output is usable immediately:

```powershell
python Patients/show_patients.py
```

Rebuild it without any API calls or dependencies on the historical folders:

```powershell
python -m DataMapping.main --input DataMapping/sample_primekg.csv --select first --all-rows --nodes DataMapping/output/nodes.csv --saved-labels DataMapping/output/mapping_full.json --offline
```

Offline mode never falls back to the network. A missing cached response is an explicit error. `--saved-labels` imports previous per-drug/API results, including their original request provenance, timestamps, and candidate limits. Its snapshot is authoritative for those drugs; `--max-candidates` does not expand imported results. Omit `--saved-labels` to query or refresh live services.

## Full PrimeKG and row selection

The original full `kg.csv` is not included in this repository. Use your own local file:

```powershell
python -m DataMapping.main --input C:/data/primekg/kg.csv --rows 20 --select unique-drug --nodes DataMapping/data/nodes.csv
python -m DataMapping.main --input C:/data/primekg/kg.csv --start 1000 --end 1999 --select first --nodes DataMapping/data/nodes.csv
python -m DataMapping.main --input C:/data/primekg/kg.csv --relations indication contraindication drug_drug drug_effect --rows 100 --select drug --nodes DataMapping/data/nodes.csv
```

- `--select first`: retain rows without requiring a drug endpoint.
- `--select drug`: retain rows involving a drug at either endpoint.
- `--select unique-drug`: Sayan's selection mode: select rows with a previously unseen primary drug name (x when both endpoints are drugs). This samples rows; it is **not** a complete subgraph and the row limit is **not** an exact unique-drug budget.
- `--start` and `--end`: zero-based input row positions, end inclusive; `kg_row` preserves these positions.
- Default: at most 20 selected rows. With `--end` and no `--rows`, use every matching row in that range. `--all-rows` explicitly removes the row cap.
- Both drug endpoints receive label lookups. Repeated `(source, ID, original name)` entities share a lookup; conflicting names remain separate for review.
- Mapped patient medications also receive label lookups if absent from the selected edges. Thus, patient drugs can increase the lookup count beyond the row sample.
- Non-drug endpoints are never searched in label APIs. Their original relationship rows are retained.

Drug IDs, grouped disease IDs, and all other original fields stay as text. No DrugBank ID is converted into an RxCUI or label SetID. Generated-column collisions are rejected; supply the original edge CSV rather than an already enriched output.

## PrimeKG node catalog

Entity mapping scans a node catalog independently of the relationship-row sample. This avoids limiting symptom and condition coverage to the first 20 drug edges. Supply `--nodes` with the official node CSV or a full edge CSV. If omitted, the input edge CSV itself supplies the catalog, which can leave many entities unresolved when the input is a small sample.

`download_nodes.py` retrieves pinned Dataverse file **6180617**, from [PrimeKG DOI 10.7910/DVN/IXA7BM](https://doi.org/10.7910/DVN/IXA7BM), in its original CSV format. It checks SHA256 before replacing the local file and writes a source metadata sidecar. Raw downloads are ignored by Git. The downloaded original CSV's SHA256, verified November 16, 2026, is:

```text
301644c421b436fb6d5f548954a5d77749d87ff8ecbf27d42f41c07a075a2ad3
```

`output/nodes.csv` contains the relevant drug, disease, and effect/phenotype node types extracted from the supplied catalog, not invented nodes or edges. It is sufficient for offline remapping of these entity types. It does not include protein nodes and is **not** a replacement for the full edge dataset needed for graph retrieval. Sources and IDs must remain paired; `MONDO:5044` and an unrelated `HPO` or `UBERON` ID with the same number are different nodes.

## Patient condition and symptom mapping

Original patient JSON files in `Patients/data/` are preserved. The pipeline writes normalized copies in `output/mapped_patients/`, plus `patient_entities.csv` containing accepted mappings and candidate nodes for review.

Resolution order:

1. Validate a reviewed override, or an existing source/type/ID against actual catalog nodes. Existing input IDs must also agree with the name or explicit synonym.
2. Accept a unique normalized exact name within the allowed entity type.
3. Accept a unique explicit synonym from `aliases.json`. Location, timing, and severity remain in the original patient context; mapping redness to Erythema does not assert that a drug caused it.
4. Report broader or ambiguous matches and fuzzy suggestions for review. These **never** populate accepted `primekg_id` fields.

Conditions normally use disease nodes; symptoms use effect/phenotype nodes. The explicit alias for stage 3 CKD uses its specific HPO phenotype because that is how the published catalog represents this stage. Its `primekg_type` remains `effect/phenotype`, rather than being mislabeled as a disease node. Grouped disease identifiers are kept intact.

Current three-patient result: **22 of 23 entity occurrences mapped** (all 8 condition occurrences, all 8 medication occurrences, and 6 of 7 symptom occurrences). `Dizziness on standing` is `not_in_catalog`: the published catalog has no Dizziness node. Vertigo and orthostatic hypotension are not automatically substituted. Keep the original symptom available to text retrieval. This is an explicit source-coverage limitation, not a fabricated mapping.

To review a suggestion, copy `entity_overrides.example.csv`, add a row with `category`, `query`, actual `source`, actual `id`, optional `node_type`, and a review `reason`, then rerun with `--overrides your_decisions.csv`. Overrides apply to a category/name across patients, must resolve to one real node, and are recorded in the manifest. For a condition represented by a phenotype, explicitly supply `node_type=effect/phenotype`. Use patient context when deciding whether such a global decision is appropriate. Alias decisions and expected clinical-risk answers are separate review tasks.

Mapping statuses include `mapped`, `unmapped`, `not_in_catalog`, `ambiguous`, `review_required`, `invalid_input_id`, and `id_name_conflict`. Invalid source IDs are cleared in normalized copies and preserved in the original patient files; the manifest fingerprints those inputs. Review records explain the failure and provide candidates when available.

## Drug-label evidence and API behavior

- openFDA searches generic, brand, and substance names. All returned candidates are preserved. The flattened FDA CSV presents Sayan's preferred candidate ranking, with `fda_review_required=True`; it does not approve that formulation. Rankings prefer exact generic/substance/brand names, then salt variants, then partial/combination matches, with newer effective dates breaking ties.
- DailyMed searches generic/brand names, then downloads SPL XML for candidate SetIDs. Extraction retains product names, route, organization names, record/version dates, explicitly supplied RxCUIs, and recognized warning/adverse-reaction/interaction and other label sections.
- Default cap: ten candidates per drug per source (`--max-candidates 1..100`). Reported totals, returned counts, and truncation flags expose capped searches.
- Candidate matching does not establish identical formulation, salt, strength, route, or manufacturer. A partial/combination match is not an accepted single-ingredient product match. Review products before selecting evidence for experiments.
- Full label sections are retained in JSON/JSONL. CSV excerpts default to 1,500 characters, with truncation flags; set `--excerpt-chars 0` (alias `--max-chars 0`) for full CSV text.
- One second between new requests by default; `--delay` can change pacing. This is a project setting, not a provider quota. Sessions retry transient failures with backoff. Authentication, quota, and fatal connection failures stop additional lookups for that API during the run while the other API can continue.
- Cache: URL-hashed raw-response records, seven-day TTL by default (`--cache-hours`), `--refresh` to bypass. Offline mode can reuse older records but preserves their retrieval dates. API errors and cache misses remain distinguishable from no-result searches. Candidate XML failures retain the candidate and error.
- Run status is `partial` and process exit code is 1 for API failures; argument/input errors return 2. Interruptions save completed work, mark unfinished drugs, and return 130. A successful run may still contain unresolved entities or unreviewed labels: inspect counts and review statuses before retrieval.
- `network_requests` counts uncached session requests; transport-level retry attempts are not counted separately.

Current quotas, checked November 16, 2026: [openFDA](https://open.fda.gov/apis/authentication/) publishes 240 requests/minute and 1,000/day per IP without a key, or 240/minute and 120,000/day per free key; the page also states that a key is required. No numeric DailyMed rate/daily quota was found in the [official service documentation](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm). Recheck provider policies before scaling.

DailyMed and openFDA can contain the same SPL labels. They are not two independent confirmations. Label-section records include SetID, source, version where available, and content hashes to support deduplication during retrieval.

Import `primekg_postman_collection.json` for manual name and SetID requests. The collection uses generic/brand search for openFDA; the Python pipeline additionally searches substance names. Use actual returned SetIDs, not DrugBank IDs.

## Output contract

| File | Purpose |
|---|---|
| `drugs.csv` | One drug entity per row; namespace, ID, name, per-API status/counts/SetIDs. Viewer contract. |
| `relationships_mapped.csv` | Every selected input edge with original fields, `kg_row`, endpoint lookup IDs and API summaries. Viewer and graph-ingestion contract. |
| `primekg_fda_labels.csv` | Sayan-style flattened FDA fields, one row per drug endpoint (or skipped non-drug row), with explicit product-review flag. `fda_status` retains `found`/`not_found` semantics. |
| `label_candidates.csv` | All candidate products, identifiers, metadata, bounded section excerpts, and truncation flags. |
| `mapping_full.json` | Full candidate sections, metadata, per-API errors, original request provenance, and any snapshot import source. |
| `label_sections.jsonl` | One full nonempty label section per drug/candidate/source: text, section ID/type, source drug, SetID, record/version/date, content SHA256, source URL, and request provenance. Ready for chunking and indexing after product review. |
| `nodes.csv` | Relevant entity-node catalog extracted from the supplied source. |
| `patient_entities.csv` | One patient entity occurrence per row, resolution method/status, accepted ID and candidate nodes. |
| `mapped_patients/` | Normalized patient copies, preserving original context and adding mapping metadata. Use filenames listed in the manifest. |
| `manifest.json` | Schema version, input hashes, settings, output counts, API failure summary, and current mapped-patient filenames. |
| `Mapping_Results_Visualization.md` | Readable run summary and unresolved-entity list. |
| `cache/` | Raw API-response records and original retrieval dates (ignored by Git). |

The viewer defaults to `DataMapping/output/`; override it with `--mapping-dir`. It reads normalized patient copies only when the input's SHA256 matches the run manifest. Changed patient files trigger a rerun warning. Namespace/type/ID matching works in either edge direction. `--no-mapping` shows original patient input without loading mapping outputs.

Regenerate only the Markdown report:

```powershell
python -m DataMapping.main --report-only
```

CSV fields can contain commas, newlines, or spreadsheet formulas from sources. Import IDs as text and disable formula execution when reviewing CSVs in spreadsheet software. Missing label sections do not imply absence of risk. Logs and outputs are research artifacts for fictional cases, not clinical recommendations.

## Neo4j knowledge graph

The graph loader adapts Sayan's original implementation to this
folder's output contract. Mapping remains a separate step; it does not upload
anything automatically. Install `DataMapping/requirements.txt` in your environment
to include the Neo4j driver.

```powershell
# Validate current files and print counts without credentials or network access.
python -m DataMapping.neo4j_loader --dry-run

# Import the validated outputs into the configured Neo4j database.
python -m DataMapping.neo4j_loader
```

Connection settings are `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, and optional
`NEO4J_DATABASE`. The newest `.txt` in `DataMapping/neo4jkey/` is selected, or use
`--keys path/to/keys.txt`. Nonempty values in `DataMapping/.env` override the keys
file; environment variables override both. Local credential files are ignored
by Git. See `.env.example` and `neo4jkey/README.md`.

| Input | Imported content |
|---|---|
| `relationships_mapped.csv` | Each selected PrimeKG edge, in its original direction, with its relation and `kg_row`; both drug and non-drug endpoints. |
| `mapping_full.json` | All DailyMed and openFDA candidate labels, full sections, product metadata, API statuses, and search/request provenance. Drugs without labels remain in the graph. |
| `nodes.csv` + optional `patient_entities.csv` | Canonical metadata and accepted patient entities only; suggestions and the rest of the catalog are excluded. |

Entity identity uses **source + type + ID**. Typed nodes such as `Drug`, `Disease`,
`GeneProtein`, and `EffectPhenotype` also carry `Entity`. PrimeKG relationship
names become uppercase Neo4j types, for example `drug_protein` → `DRUG_PROTEIN`.
No additional clinical relationships are inferred from patient entity matches.

Labels use `Drug -[:HAS_LABEL]-> DrugLabel -[:HAS_SECTION]-> LabelSection`.
Label snapshots distinguish API, SetID, and content/version; section text is not
the truncated CSV excerpt. Metadata links connect labels to `Manufacturer`,
`Route`, `Substance`, `PharmClass`, and `MechanismOfAction` nodes when available.
Candidate labels and their drug links carry `review_required=true`: importing
them does not approve their formulation or establish independent confirmation
across APIs. This uses `HAS_LABEL` rather than the old FDA-only `HAS_FDA_LABEL`.

All imported nodes carry `PGRMapping`, a stable key, and a dataset namespace
(default `polypharmacy`). Batched writes and uniqueness constraints support
repeat imports. For included drugs, obsolete managed label links are removed;
historical label snapshots and edges absent from later inputs remain. A failed
run can leave completed batches; rerun after resolving the failure.

Options: `--input-dir` selects another unified output folder, `--batch-size`
controls batches (default 500, smaller for full-text label writes), and
`--dataset` selects a separate namespace. **`--wipe` deletes only this loader's
tagged nodes in that namespace before importing**; it is an explicit reset,
not the default. The old loader's untagged graph is not migrated or deleted.

The current sample dry run produces **15 entities, 3 PrimeKG relationships,
42 label snapshots (21 per API), and 355 label sections**. Accepted patient
entities without selected edges are present as isolated nodes. Three edges are
insufficient for meaningful graph traversal experiments; larger edge selection
and product review remain necessary. This step loads the graph; graph retrieval
and evaluation are separate work.

## Validation and retrieval handoff

```powershell
python -m unittest discover -s DataMapping/tests -v
```

Tests cover source-ID validation, ambiguous names, synonyms and broader matches, full-text preservation, SPL parsing, pagination/detail errors, raw caching/offline behavior, namespace-aware reversed edges, and the pipeline-to-viewer contract.

The November 16 live sample run completed without API failures: **4 drugs, 3 selected edges, 42 label candidates, 355 nonempty label sections**, and **22/23 mapped patient entities**. Lepirudin returned no labels; this is a coverage gap. The sample edge file still contains only three edges: expanding it and reviewing product candidates remain data-curation work before meaningful retrieval experiments.

For the next stage, consume `relationships_mapped.csv` for graph edges, `label_sections.jsonl` for text chunking, and the manifest-listed `mapped_patients` for patient context. Preserve unresolved entities for text queries and abstention. Do not infer new clinical edges from entity matches or shared labels.
