# Text-only label retrieval

This module searches drug-label evidence independently of the knowledge graph:

**Saved label sections → reviewed/demo corpus → text chunks → local embeddings → FAISS index → cited passages.**

It consumes `DataMapping/output/label_sections.jsonl`. It does not call DailyMed or openFDA, infer new graph relationships, diagnose medication risks, or generate an LLM risk report.

## Setup and first run

Python 3.10+; run from the repository root. Use your project environment (`.venv/Scripts/python.exe` on this Windows setup) in place of `python` if needed.

```powershell
python -m pip install -r TextRetrieval/requirements.txt
python -m TextRetrieval.download_model
python -m TextRetrieval.main build --demo
python -m TextRetrieval.main search --query "Persistent dry cough" --drug-id DB00492 --top-k 5 --output TextRetrieval/output/cough_search.json
python -m TextRetrieval.main patient --input Patients/data/patient_002.json --output TextRetrieval/output/patient_002.json
```

The one-time model download uses Hugging Face. Build and search load only the local model directory, with remote-code execution disabled and CPU inference. No paid API, API key, or model training is required. Model files and generated indexes/results are ignored by Git; recreate them with these commands on another machine.

CPU inference uses four PyTorch threads by default to reduce overhead on short queries; on macOS the default is one thread, because faiss and PyTorch each bundle their own OpenMP library and more than one PyTorch thread crashes there with a segmentation fault. Set `TEXT_RETRIEVAL_THREADS` to a positive integer to change this. Initial model/library loading can take longer than later searches within the same process; batch patient input loads the model only once.

Default model: `sentence-transformers/all-MiniLM-L6-v2`, pinned to commit `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. The download writes its exact source revision. To experiment with another model, use a separate download `--output` folder and pass it as `--model-dir` to build and search. The indexed and query models must match. This is a general-purpose semantic-search baseline, not a model validated specifically for medical-risk detection.

## Demo versus approved labels

Build requires an explicit choice:

- `--demo`: uses candidate labels for development, marks the index and all query outputs as `demo_unreviewed`, and keeps source origins marked as requiring review.
- `--reviews path.csv`: indexes only matching `keep` decisions, and marks the index `approved`. Absent, rejected, and uncertain decisions are excluded. This means approved product selection, not clinical validation of the text or a risk claim.

Copy `label_review.example.csv` into a review file and fill in actual decisions. Fields:

| Field | Meaning |
|---|---|
| `drug_source` | Namespace, normally `DrugBank`. Defaults to DrugBank when absent. |
| `drug_id` | Actual drug ID, e.g. `DB00492`. |
| `api` | Source value from the label export: `dailymed` or `openfda`. |
| `setid` | Actual returned product label SetID. |
| `decision` | `keep`, `reject`, or `uncertain`. |
| `reason` | Review reason, such as ingredient and route agreement. |
| `reviewer` | Person who reviewed the product. |

The join is exact on drug namespace, drug ID, API, and SetID. Duplicate decisions are rejected. Approval applies to the selected product's sections in this export; use a new review when source products or formulations change. The manifest hashes both the exported sections and review file so changes trigger a rebuild. No approvals are fabricated for the demonstration.

```powershell
python -m TextRetrieval.main build --reviews DataMapping/review/label_review.csv --output TextRetrieval/output_approved
python -m TextRetrieval.main search --index TextRetrieval/output_approved --query "Bleeding" --drug-id DB06605
```

If no sections are approved, the command stops rather than silently switching to demo mode. Use a separate index folder when comparing approved evidence and a demo corpus.

## Cleaning, deduplication, and chunks

- Normalize whitespace; retain warning wording, negations, numbers, and source references.
- Merge identical normalized sections only within the same drug namespace/ID and section category. Preserve all label/API/version origins. DailyMed and openFDA copies of the same passage are not independent confirmations.
- Split long sections using the embedding model's tokenizer and character offsets. Prefer sentence boundaries near the end of each window, with 30 tokens of overlap by default. A single long sentence can be split at token boundaries.
- The default 180-token limit includes the drug/section prefix and special tokens. Every embedding input is checked against the limit; the model must not silently truncate label chunks. Chunks never combine different sections or drugs.
- Store unchanged passage text sliced from the whitespace-normalized section, normalized-section character offsets and hash, original source section IDs, label metadata, and available request provenance.
- Merge identical chunks within the same drug/section while keeping all their provenance locations. Similar but nonidentical passages are retained. There is no near-duplicate or clinical-equivalence classifier.

`--max-tokens`, `--overlap`, and `--batch-size` are configurable. The chunk size must fit the chosen model. Changing the model, review file, source sections, or chunk settings changes the build signature. An unchanged build verifies artifact hashes and reuses embeddings.

## Search behavior

The index uses **FAISS IndexFlatIP** over unit-normalized vectors: exact cosine-similarity search. The same local embedding model encodes passages and queries. Metadata filtering occurs before selecting the requested top-k results; filtering cannot accidentally return evidence from a different drug when there are too few eligible passages.

```powershell
python -m TextRetrieval.main search --query "Drug interactions and bleeding" --drug-id DB06605 --section drug_interactions --top-k 5
```

`--drug-id` and `--section` can be repeated. CLI drug filters are DrugBank IDs; the Python `Retriever.search` interface also accepts other `(namespace, ID)` pairs. Without a drug filter, search covers the entire indexed corpus. `--min-score` is an optional relevance cutoff between -1 and 1; there is no validated clinical threshold. Empty filters and absent drugs produce explicit no-evidence statuses. Overlong queries fail with a request to use a focused query.

Each result includes rank, cosine score, chunk ID, drug, section, passage text, token count, and provenance. SetIDs, label URLs, API sources, versions/dates where available, source section IDs, and original request records are inside `provenance[].origins[]`.

Scores indicate text similarity, not risk probability, evidence sufficiency, or confidence that a medication caused a symptom. Without a minimum score, top-k returns the closest eligible passages even for an unrelated question. Product route/formulation suitability remains a review responsibility; the search filter itself operates on drug IDs and section types.

## Patient queries

```powershell
python -m TextRetrieval.main patient --input Patients/data --output TextRetrieval/output/all_patients.json
```

Accepts original patient files or normalized mapping copies. For each indexed medication, generate separate focused queries for each symptom, condition, lab result, and a medication-interaction query. These use observed patient wording and route. No graph paths, expected-risk answers, free-text patient notes, or LLM-generated diagnoses are used in query generation. Numeric lab results are passed as text without deciding whether they are abnormal.

Drug IDs restrict each query to that medication's labels. If no ID is supplied, a unique exact drug-name match is allowed; fuzzy medication mapping is not performed. An explicit failed entity mapping is not silently overridden. Medication coverage is reported separately, so Lepirudin's missing label evidence remains visible. Unmapped symptoms such as dizziness on standing can still be searched as ordinary text.

Symptom and condition query construction stays fixed across future experiments. A later hybrid retriever can call the same `Retriever.search` method with graph-derived queries. The current component is the text-only evidence retriever; an LLM reporting layer remains separate.

## Artifacts and integrity

| File | Purpose |
|---|---|
| `output/chunks.jsonl` | Passage text, stable chunk IDs, metadata, and merged provenance. |
| `output/embeddings.npy` | Normalized float32 passage embeddings, in chunk-row order. |
| `output/index.faiss` | Persisted exact cosine-search index. |
| `output/manifest.json` | Input/review hashes, model source and file fingerprint, chunk settings, counts, library versions, artifact hashes, and demo/approved mode. |
| User-selected result JSON | Query/patient evidence outputs suitable for the later reporting stage. |
| `models/` | Downloaded public model files and source-revision marker. |

Index loading checks artifact hashes, vector dimensions, row counts, and model identity. If files have changed or are missing, rebuild rather than searching mismatched artifacts. The build stages artifacts and publishes the manifest last. Generated outputs do not modify mapping files, patient inputs, or the patient viewer.

## Tests and development verification

```powershell
python -m unittest discover -s TextRetrieval/tests -v
python -m TextRetrieval.smoke_check
```

Unit/integration tests use a small deterministic encoder to isolate filtering, cosine ranking, token-budget coverage, review selection, provenance, persisted reload, stale-model/artifact rejection, and build reuse without downloads. The smoke check additionally uses the **actual downloaded MiniLM model and current labels**, searches for source-text anchors for cough, bleeding, and patch-site reactions, and checks patient medication coverage. Its report is `validation_report.json`.

These are development checks, not a clinical evaluation or held-out retrieval benchmark. For research evaluation, independently annotate relevant source passages, keep development and test cases separate, and measure retrieval Recall@k or another agreed relevance metric before claiming performance improvements.

Verified November 24, 2026: 355 source sections became 184 unique sections and **1,126 chunks**, with 384-dimensional embeddings. All **12 retrieval regression tests** and the existing **15 mapping tests** passed. All three real-model source-text checks found a matching passage at rank 1. Patient retrieval processed 33 queries for P001, 20 for P002, and 16 for P003; Lepirudin was explicitly reported as having no indexed label evidence. CLI search, batch patient output, and reuse of an unchanged index were also verified. The current index is a **demo corpus with unreviewed products**.

Primary references: [Sentence Transformers API](https://www.sbert.net/docs/package_reference/sentence_transformer/model.html), [MiniLM model card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2), and [FAISS cosine similarity](https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances).
