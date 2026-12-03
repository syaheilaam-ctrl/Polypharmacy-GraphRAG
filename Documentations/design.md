# System design

**Research Goal:** Compare three approaches — graph-only, drug-label text-only, and combined GraphRAG (with an LLM) — to test whether combining drug relationships with written label evidence improves medication-risk detection (**RQ1:** does combined detect more correct risks than either source alone?) and reduces unsupported alerts (**RQ2:** does combined produce fewer unsupported alerts with better evidence citations?). The planned deliverable is an LLM-generated structured risk audit listing possible risks with supporting citations and an *insufficient-evidence* option.

Offline extractive analysis, the LLM risk audit (the deliverable above), and development evaluation are now implemented for the three fictional cases. An independent clinical reference and human evidence review remain future work.

## Progress diagram

Green = implemented, yellow = review/expansion needed, grey = planned. This keeps our original source → mapping → retrieval → analysis diagram, with the current retrieval components included.

```mermaid
flowchart TD
    subgraph SRC["Data sources"]
        PKG[("PrimeKG<br/>drug / disease relations")]
        DM[("DailyMed<br/>drug labels")]
        OF[("openFDA<br/>drug labels")]
    end
    subgraph MAP["Dataset mapping"]
        M1["Map PrimeKG drugs to<br/>DailyMed + openFDA label candidates<br/>(DataMapping)"]
        M2["Map symptoms and conditions<br/>to PrimeKG IDs<br/>(DataMapping/main.py)"]
    end
    subgraph PAT["Patient input"]
        P1["3 fictional patients (JSON)<br/>Patients/data"]
        P2["Patient viewer<br/>Patients/show_patients.py"]
    end
    subgraph RET["Retrieval"]
        G1["Neo4j import + patient graph expansion<br/>6 Cypher retrieval templates"]
        T1["Label chunks + embeddings<br/>FAISS / Neo4j search"]
        C1["Combined retrieval<br/>graph-guided label searches<br/>3 evidence packages"]
    end
    subgraph LLM["Analysis and evaluation"]
        L1["Analysis/main.py<br/>Cited extracts + entity audit"]
        E1["Evaluation/main.py<br/>Entity ablation + three-arm checks"]
        S1["Synthesis/main.py<br/>LLM risk audit + three-arm comparison"]
        L2["Future: independent clinical<br/>reference + human review"]
    end
    PKG --> M1
    DM --> M1
    OF --> M1
    P1 --> P2
    M1 -->|"DrugBank IDs, label SetIDs,<br/>sample relations"| P2
    P1 --> M2
    M2 --> G1
    PKG --> G1
    M1 --> T1
    G1 --> C1
    T1 --> C1
    C1 --> L1
    P2 -->|"structured context"| L1
    M2 -->|"entity links"| E1
    L1 --> E1
    C1 -->|"evidence packages"| S1
    S1 -.-> L2
    classDef done fill:#c8e6c9,stroke:#2e7d32,color:#000
    classDef partial fill:#fff3b0,stroke:#b28704,color:#000
    classDef todo fill:#e0e0e0,stroke:#757575,color:#000
    class PKG,DM,OF,P1,P2,M2,G1,T1,C1,L1,E1,S1 done
    class M1 partial
    class L2 todo
```

## Components and connections

| Component | Implementation | Input → output | Connection / boundary |
|---|---|---|---|
| Patient cases | `Patients/show_patients.py` | `Patients/data/*.json` → terminal view | Uses saved normalized copies only when the source hash matches. Viewer joins are not graph traversal. |
| Mapping | `DataMapping/main.py` | PrimeKG rows/catalog, cases, label APIs or saved snapshot → `DataMapping/output/` | Sections cover source loading, HTTP/cache, labels, entity matching, exports, and commands. Namespace/type/ID identify entities; unresolved matches stay explicit. |
| Graph preparation/import | `DataMapping/graph/build.py`, `loader.py` | Shared CSV/JSON → typed Neo4j entities, edges, labels, sections, and metadata | Existing import paths, stable keys, dataset tags, and credential lookup remain compatible with GraphRetrieval. |
| Text preparation | `TextRetrieval/corpus.py` | Full label sections plus demo/review choice → deduplicated sections and chunks | Keeps source origins and review status; never treats duplicate API copies as independent evidence. |
| Model and patient queries | `TextRetrieval/__init__.py` | Pinned downloaded model; observed case fields → focused queries | Existing `download_model` and `patients` imports resolve to this shared module. No training; no answer-bearing notes in queries. |
| Text index/search | `TextRetrieval/engine.py` | Chunks → embeddings/FAISS artifacts → ranked passages or patient results | Same artifact hashes, drug/section filters, provenance, and JSON contracts. Checks are part of the same command. |
| Neo4j text search | `GraphRetrieval/chunk_vector_index.py` | Existing chunks/vectors → linked Neo4j chunks and search results | Vectors are reused; filtered patient queries use exact cosine search. Demo and approved corpora are separate. |
| Graph retrieval | `GraphRetrieval/graph_retrieval.py` | Full PrimeKG and mapped patients → expanded graph and cited facts | Six templates: interactions, drug-condition links, side effects, cascades, alternative explanations, shared proteins. Hierarchy hops are weaker than exact links. |
| Combined retrieval | `GraphRetrieval/combined_retrieval.py` | Graph facts and patient/graph-guided label searches → three evidence packages | Text-only, graph-only, combined share a token cap. A matching-term link does not establish confirmation or causation. |
| Submission notebooks | Root project notebook; `Documentations/Regression_Tests.ipynb` | Existing modules and evidence → visible cell results / test outcomes | Main notebook prepares dependencies/model and executes mapping and local text retrieval, then reads saved graph/combined outputs. Tests are offline. |
| Analysis | `Analysis/main.py` (one Python file) | Saved packages + mappings + original patients → `Analysis/output/` | Nine extractive reports, entity audit, topic notes, review template. Each arm sees only its own package. No LLM/API or extra dependencies. |
| LLM risk synthesis | `Synthesis/main.py` (one Python file) | Saved evidence packages + patient context → `Synthesis/output/` | Structured risk audit per patient × arm via the Anthropic API; each finding cites `G#`/`T#` handles from its own arm or abstains with *insufficient-evidence*. The offline summarize path validates citations and builds the three-arm comparison with no API key. Reads GraphRetrieval output only; never modifies it. |
| Evaluation | `Evaluation/main.py`, `checks.py` (two Python files) | Analysis + saved evidence + development reference + node catalog → `Evaluation/output/` | Exact source/type/ID metrics, name-only ablation, three-arm counts/citations. Optional human review has explicit denominators. Rejects stale retrieval/mapping hashes. |
| Clinical reporting extension | Future | Independent risk inventory and human evidence review → clinical comparison | The LLM risk audit grounds findings in retrieved evidence, but development agreement and citation checks cannot establish clinical accuracy or superiority without an independent reference. |

## Shared artifacts and settings

| Artifact / setting | Current contract |
|---|---|
| Mapping handoff | `DataMapping/output/relationships_mapped.csv`, `drugs.csv`, `mapping_full.json`, `label_sections.jsonl`, `nodes.csv`, `patient_entities.csv`, `manifest.json`, `mapped_patients/`. Paths and formats are unchanged. |
| Text handoff | `TextRetrieval/output/chunks.jsonl`, `embeddings.npy`, `index.faiss`, `manifest.json`. Full provenance and build signatures remain intact. |
| Model / chunking | Frozen `all-MiniLM-L6-v2`, pinned revision; 384 dimensions, max 180 tokens including prefix/special tokens, 30-token overlap. |
| Retrieval | Default top-k 5, normalized cosine; no validated clinical score cutoff. Combined package cap: 3,000 embedding-tokenizer tokens. |
| Saved development scope | 3 patients; 22/23 mapped entity occurrences; 355 label sections → 184 unique sections → 1,126 chunks; graph expansion 295 nodes / 384 edges; 12/4/3 facts per patient. |
| Synthesis output | `Synthesis/output/risk_reports.json` (LLM audit), `risk_reports.txt`, `arm_risk_comparison.csv`, `synthesis_metrics.json`. Citations validated against each arm's package; hashes pin the retrieval/report inputs. |
| Remaining work | Product review, coverage expansion, independent reference answers/splits, and clinical risk precision/recall/F1 plus human evidence-support evaluation. |

Run commands and result links are in the [main README](../README.md). Submission artifacts are in `Documentations/submission items/`. Group-written contribution and LLM statements retain their contents. Existing GraphRetrieval, legacy folders, and dependency files were not changed by this implementation.

## Medical entity linking and evaluation boundaries

PrimeKG harmonizes biomedical resources into a graph. Its source/type/ID fields identify an entity; the node index is graph-local. We use DrugBank ingredients, MONDO diseases, HPO phenotypes, and grouped disease IDs. The [PrimeKG paper](https://doi.org/10.1038/s41597-023-01960-3) describes its construction; our application links mentions to this catalog rather than inventing diagnoses.

The entity audit retains raw mentions, decisions, methods, candidates, and alias notes. Examples expose lay synonyms (nosebleeds/Epistaxis), granularity (stage 3 CKD as a phenotype), context loss (patch site, persistence), and missing concepts (dizziness on standing). Original structured context remains in analysis.json; answer-bearing free-text notes are excluded. Ingredient identity alone cannot approve product route/formulation or establish label availability, as Lepirudin demonstrates. Generated entity_linking_notes.txt collects these examples for the one-pager.

Evaluation matches occurrence keys `(patient_id, category, item_index)` and exact `(source, type, ID)` targets. A wrong accepted target counts as both a false positive and a missed expected link. Correct abstentions enter decision accuracy but not link recall. Empty denominators are null. The name-only ablation uses the same catalog, normalization, and default category types, without supplied IDs, aliases, or special type overrides. Its recall is 13/22 versus 22/22 for saved mapping, with one expected abstention. The author-created reference was inspected alongside the outputs; aliases overlap development annotations and repeated mentions are not independent. These are development agreement scores, not held-out accuracy.

The fixed extractive method copies all items already selected into each package, making citation validity and verbatim rates of 1.0 expected integrity properties. Counts and saved token lengths are descriptive: the common 3,000-token cap does not equalize evidence quantity. Human relevance and patient-risk-support judgments are separate optional metrics, with reviewed counts. Graph-label overlap is not independent confirmation. Clinical risk recall/F1 stays unavailable without an independently reviewed risk inventory.

The LLM risk synthesis (`Synthesis/main.py`) answers the proposal's primary question at the development level: for each arm the model must ground every risk finding in that arm's retrieved evidence or abstain. On the three cases the combined arm grounds the union of the single-arm risks (17 distinct risks vs 11 text-only and 9 graph-only) with zero unsupported alerts and one appropriate abstention. This measures evidence-supported risk coverage, not clinical accuracy or verified causation; the same independent-reference caveats above apply, and LLM generation is non-deterministic.
