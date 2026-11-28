# Polypharmacy-GraphRAG: system design

Updated: November 27, 2026. Results below reflect the November 16 mapping run and November 24 retrieval verification.

**Research question:** Does combining graph relationships and drug-label text improve evidence-supported medication-risk detection over either source alone?

The prototype currently maps data and retrieves label passages. Graph retrieval, LLM risk reporting and the final research comparison are still planned. All patient cases are fictional.

## 1. System overview

Numbers connect the diagram to the workflow table. **Green = implemented; grey and dashed arrows = planned.** The current text index uses unreviewed demo products.

```mermaid
flowchart LR
    A["1. Evidence sources<br/>PrimeKG + drug labels"]
    B["2. Fictional patient"]
    C["3. Map and prepare data"]
    D["4. Search label text"]
    E["5. Search graph"]
    F["6. Report risks<br/>with evidence"]
    G["7. Compare<br/>three approaches"]

    A --> C
    B --> C
    C --> D
    B -->|"Patient queries"| D
    C -.-> E
    D -.->|"Passages"| F
    E -.->|"Paths"| F
    B -.->|"Patient context"| F
    F -.-> G

    classDef implemented fill:#e8f5e9,stroke:#388e3c,color:#000
    classDef planned fill:#eeeeee,stroke:#9e9e9e,color:#000
    class A,B,C,D implemented
    class E,F,G planned
```

There are two stages: **prepare evidence** by mapping sources and building the index; then **search for a patient** using the saved evidence. Text search works independently of the knowledge graph. The patient viewer displays information; it does not control the pipeline.

## 2. How each step works

| Ref. / area | Input from | Processing and technology | Output / status |
|---|---|---|---|
| **1. Data sources** | PrimeKG CSV files; DailyMed and openFDA APIs. | PrimeKG provides typed relationships and node identifiers. HTTP GET retrieves DailyMed JSON search results and SPL XML, and openFDA label JSON. | Graph records, candidate products and full label sections. **Implemented.** |
| **2. Patient input** | Team-authored JSON in `Patients/data/`. | Store medications, symptoms, conditions and labs. `show_patients.py` displays the case and joins saved relationships by namespace, type and ID in either direction. It checks the input hash before using a normalized copy. | Patient context, mapping status and terminal tables. **Implemented; this join is not graph traversal.** |
| **3. Dataset mapping** | Sources from **1** and cases from **2**. | `DataMapping/` uses pandas chunked CSV loading, drug-name matching, XML/JSON extraction, cached requests, pacing and retries. Patient entities use validated IDs, exact names, explicit synonyms and reviewed overrides. | Drug summaries, selected edges, full label text and normalized patient copies, all with source references. **Implemented; product review and dataset expansion pending.** |
| **4. Text retrieval** | Full label sections from **3**; query text or patient JSON from **2**. | `TextRetrieval/` selects reviewed products or explicit demo evidence, removes exact duplicates, creates overlapping token chunks, embeds with local MiniLM, and searches normalized vectors using FAISS cosine similarity. Drug/section filters apply before top-k selection. | Ranked passages with scores, drug, section, chunk ID, SetID, source links and provenance. Missing medication coverage is explicit. **Implemented.** |
| **5. Graph retrieval** | Selected PrimeKG edges and mapped patient IDs from **3**. | `DataMapping/graph/` prepares and imports a typed Neo4j graph, including both APIs' candidate label snapshots and full sections. **Planned:** patient-specific direct/short multi-hop path traversal. | Graph import implemented and validated offline; retrieved paths remain pending. |
| **6. Analysis** | Patient context and passages from **4**, paths from **5**, or both. | **Planned:** a fixed evidence-conditioned LLM prompt, structured output and an insufficient-evidence option. Model/provider and final schema remain undecided. | Risk reports with evidence citations. |
| **7. Evaluation** | Reports from **6** and independently reviewed expected answers. | **Planned:** compare graph-only, text-only and combined retrieval on identical held-out cases, with a fixed generator and scoring rubric. | Precision, recall, F1, citation support and error analysis. |

Important boundaries:

- **Matching is not approval.** A matching drug name does not establish the correct ingredient combination, route, strength or formulation. Human product review is needed; approved-label CSV mode includes only `keep` decisions. Ambiguous/fuzzy entity suggestions never become accepted IDs automatically.
- **Preserve source identity.** Keep namespaces and grouped IDs intact. The full node catalog supplies entity mappings independently of the small edge sample. DailyMed/openFDA can contain the same SPL material; deduplication preserves all origins without treating copies as independent confirmations.
- **Retrieval is not a risk verdict.** Similarity measures textual relevance, not clinical probability. Patient queries use observations and medication IDs, exclude free-text notes that may reveal expected answers, and do not interpret lab values as abnormal. Unresolved symptoms can still be searched as text.

## 3. Current results and limits

These are **development results**, not a held-out benchmark or evidence of clinical accuracy. The current label corpus is explicitly marked **demo/unreviewed**.

| Ref. | Verified result | Meaning / limitation |
|---|---|---|
| **1–3** | **3 selected relationship rows, 4 drugs, 3 fictional patients; 42 label candidate records.** | Collection and mapping work on a small sample. Candidate counts include overlapping sources and do not represent approved unique products. |
| **3** | **22/23 patient entity occurrences mapped**, including every current condition and medication. | Dizziness on standing remains unresolved because the catalog lacks a suitable Dizziness node; no substitute diagnosis is inferred. |
| **3–4** | No label candidates returned for **Lepirudin** in the current collection. | This coverage gap stays visible; another drug's passages are not substituted. |
| **4** | **355 sections → 184 unique sections → 1,126 chunks**, with **384-dimensional embeddings**. | The saved corpus is indexed and searchable, with source references retained. |
| **4** | All **3 development searches** found a matching source-text anchor at **rank 1**; **69 focused patient queries** completed. | Cough, bleeding and patch-site examples exercise the actual model. This does not establish general retrieval or risk-detection performance. |
| **3–5** | **25 mapping/graph tests + 12 retrieval tests passed.** | Tested software behavior includes filtering, provenance, token limits, persistence and failure handling. Tests do not measure medical correctness. |
| **5–7** | Graph retrieval, reporting and final comparison remain unimplemented. | There are no final risk-detection precision, recall, F1 or citation-support results yet. |

Evidence: [mapping summary](DataMapping/output/Mapping_Results_Visualization.md) and [real-model development checks](TextRetrieval/validation_report.json).

## 4. Model and search settings

These are **starting defaults**, not settings selected through completed tuning. The embedding model is pretrained and frozen; no model training or paid embedding API is used. Embedding and search run locally after the initial model download.

| Choice | Current setting and reason | Proposed development exploration |
|---|---|---|
| Embeddings | Pinned `all-MiniLM-L6-v2`; 384 dimensions. Lightweight semantic-search baseline; chunks and queries use the same model. | Judge relevance on medication queries; compare another appropriate model if scope permits. |
| Chunk size | **180 tokens maximum**, including metadata prefix and special tokens; prefer sentence boundaries. Prevents silent model truncation. | Compare **128, 180 and 224**, each within the model limit. |
| Overlap | **30 tokens**, retaining context across chunk boundaries. | Compare **0 and 30**; inspect missing evidence and redundancy. |
| Retrieval | **Top-k = 5**; exact cosine search with FAISS `IndexFlatIP`; no default score cutoff. FAISS is an index, not a trained predictive model. | Compare **k = 3, 5 and 10** using annotated evidence and Recall@k. Tune any cutoff on development data only. |
| LLM reporting | Not selected or implemented. | Choose a model, prompt, schema and generation settings; freeze these across final retrieval conditions. |

## 5. Implementation requirements and remaining work

This table covers the assignment's **Implementation (45 points)** criteria from [pages 4–5 of the course instructions](../../../cs6120_finalproject_fall2026.pdf). It separates what exists from what is needed to complete the research study.

| Criterion | Current evidence | Remaining work |
|---|---|---|
| **Methodology** | Mapping and text retrieval preserve evidence needed to compare complementary sources. | Implement **5–7** and the shared experiment runner. Keep cases, generator, instructions and output schema consistent; document evidence budgets and comparison rules. |
| **Datasets** | Structured identifiers, provenance, deduplication and explicit coverage gaps support traceable loading. | Expand and justify the curated drug set, approve products, document source versions/case composition and independently review reference answers. Synthetic examples do not establish clinical generalizability. |
| **Models and hyperparameters** | Correct shared embedding space, token limits, normalized cosine search and recorded model revision. | Explore the settings in section 4 systematically; justify model choices and record each experiment. Current defaults are not demonstrated to be optimal. |
| **Results and data splits** | Source-text checks and software tests demonstrate prototype behavior, with limitations reported. | Establish separate development and held-out test cases before tuning. Annotate relevant passages for retrieval Recall@k; score risk reports with precision, recall, F1 and citation support. A training split is needed if training/fine-tuning is introduced. Report false alerts, missed risks, abstentions and negative findings honestly. |
| **Structure, comments and reproducibility** | Modular Python files, documented commands, tests, pinned model revision, input hashes, settings and artifact integrity checks. | Review comments/interfaces and have a teammate reproduce from a clean setup. Preserve final dependency versions, prompts, input splits, predictions and evaluation settings. Local checks are not an independent reproduction of final research results. |

**Next sequence:** review and expand the data → establish development/test cases and evidence annotations → implement graph retrieval and reporting → tune on development cases → freeze settings and run the three-way evaluation.

## 6. Files and running the system

| Handoff | File(s) | Used by |
|---|---|---|
| Original patient input | `Patients/data/patient_*.json` | Mapping, viewer and text retrieval. |
| Mapped cases and entity decisions | `DataMapping/output/mapped_patients/`, `patient_entities.csv` | Viewer, optional normalized retrieval input and future graph queries. Original patient files remain unchanged. |
| Selected graph edges and drug summaries | `DataMapping/output/relationships_mapped.csv`, `drugs.csv` | Viewer and future graph ingestion. Preserve original relation fields and `kg_row`. |
| Full label evidence | `DataMapping/output/label_sections.jsonl`, `mapping_full.json` | Product review and text-index preparation. Use full text, not truncated CSV excerpts. |
| Search index and passages | `TextRetrieval/output/chunks.jsonl`, `embeddings.npy`, `index.faiss`, `manifest.json` | Text search. Input/model hashes detect stale artifacts; unchanged builds reuse embeddings. |
| Retrieved evidence | Query or patient result JSON; current example: `TextRetrieval/output/all_patients.json` | Manual inspection and the future reporting layer. These are passages, not risk reports. |

For setup, commands and detailed schemas, use [DataMapping/README.md](DataMapping/README.md) and [TextRetrieval/README.md](TextRetrieval/README.md). Inspect cases with `python Patients/show_patients.py`. Model weights and indexes are derived artifacts that can be recreated; source identifiers, review decisions and experiment settings must remain traceable.
