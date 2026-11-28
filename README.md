# Polypharmacy-GraphRAG
Polypharmacy risk detection using knowledge graphs, drug labels, and LLMs.

## 1. Project Overview

This project explores how AI can help identify possible medication risks in older adults who take multiple medications.

Taking several medications can sometimes lead to drug interactions or prescribing cascades, where a side effect from one medication is mistaken for a new medical condition and treated with another medication.

We aim to build a small research prototype using **GraphRAG (Graph Retrieval-Augmented Generation)** to identify possible risks and provide explanations supported by medical evidence.

Our main research question is:

**Does combining knowledge graph relationships and drug-label information help identify medication risks more accurately than using either source alone?**

## 2. How Our System Works

Our proposed workflow:

1. **Patient Input:** Read fictional patient information, including medications, symptoms, medical conditions, and relevant lab results.
2. **Data Mapping:** Match medication and symptom names to identifiers used in biomedical datasets.
3. **Knowledge Graph:** Retrieve relationships between medications, diseases, and symptoms using PrimeKG.
4. **Text Retrieval:** Search relevant drug-label information from DailyMed using embeddings and vector search.
5. **LLM Analysis:** Use a language model to analyze retrieved evidence and generate a structured risk report.
6. **Evaluation:** Compare the results of graph-only, text-only, and combined GraphRAG approaches.

We will use fictional patient cases for development and evaluation. This is a research prototype, not a clinical decision-making tool.

## 3. Project Status and Architecture

*Status as of Nov 27.* Green = implemented, yellow = partial or data review / expansion still needed, grey = not started.

```mermaid
flowchart TD
    subgraph SRC["Data sources"]
        PKG[("PrimeKG<br/>drug / disease relations")]
        DM[("DailyMed<br/>drug labels")]
        OF[("openFDA<br/>drug labels")]
    end

    subgraph MAP["Dataset mapping"]
        M1["Map PrimeKG drugs to<br/>DailyMed + openFDA label candidates<br/>(DataMapping)"]
        M2["Map symptoms and conditions<br/>to PrimeKG IDs<br/>(DataMapping/mapping/entities.py)"]
    end

    subgraph PAT["Patient input"]
        P1["3 fictional patients (JSON)<br/>Patients/data"]
        P2["Patient viewer<br/>Patients/show_patients.py"]
    end

    subgraph RET["Retrieval"]
        G1["Neo4j graph import<br/>Path retrieval pending"]
        T1["Label text chunks<br/>+ embeddings + vector index"]
    end

    subgraph LLM["Analysis and evaluation"]
        L1["LLM risk report<br/>with cited evidence"]
        E1["Evaluate: graph-only vs<br/>text-only vs combined"]
    end

    PKG --> M1
    DM --> M1
    OF --> M1
    P1 --> P2
    M1 -->|"DrugBank IDs, label SetIDs,<br/>3 sample relations"| P2
    P1 --> M2
    M2 --> G1
    PKG --> G1
    M1 --> T1
    G1 --> L1
    T1 --> L1
    P2 -.->|"patient context"| L1
    L1 --> E1

    classDef done fill:#c8e6c9,stroke:#2e7d32,color:#000
    classDef partial fill:#fff3b0,stroke:#b28704,color:#000
    classDef todo fill:#e0e0e0,stroke:#757575,color:#000
    class PKG,DM,OF,P1,P2,M2,T1 done
    class M1,G1 partial
    class L1,E1 todo
```

### What is done and what is next

| # | Component | Status | What exists / what is missing |
|---|---|---|---|
| 1 | Fictional patient input | Done | 3 patients in `Patients/data/`. `Patients/show_patients.py` reads and displays them. |
| 2 | Drug to label mapping | Implemented; review pending | Unified `DataMapping/` combines Sayan's chunked loader and openFDA matching with DailyMed, caching, provenance, and shared output tables. The saved run still uses **3 sample edges / 4 drugs**. Candidate products require review; expand the drug set next. |
| 3 | Patient to PrimeKG link | Prototype | `Patients/show_patients.py` reads `DataMapping/output/`, uses normalized patient copies, and matches both edge directions by namespace, type, and ID. This is an ID join, not graph traversal. |
| 4 | Symptom and condition mapping | Implemented | Uses the published PrimeKG node catalog, explicit synonyms, validated input IDs, and reviewable overrides. **22/23 current patient entities map**, including every condition and medication. Dizziness on standing remains explicitly unresolved because the catalog has no Dizziness node. |
| 5 | Knowledge graph | Import implemented; retrieval pending | `DataMapping/graph/` converts current outputs and imports typed entities, PrimeKG edges, candidate labels and sections into Neo4j. Offline validation covers the current sample; patient path retrieval remains to be implemented. |
| 6 | Text retrieval | Implemented; demo corpus | `TextRetrieval/` cleans and chunks saved label sections, embeds them with local MiniLM, builds a FAISS cosine-search index, and retrieves cited evidence for queries or patient files. Approved-label selection is supported; current development uses explicitly marked unreviewed demo evidence. |
| 7 | LLM risk report | Not started | **Due Week 4.** |
| 8 | Evaluation | Not started | Needs expected-risk answers for each patient, then precision, recall and F1 for the three approaches. **Due Week 5.** |


## 4. Datasets and Technologies

### Run the unified mapping pipeline

Python 3.10+; run from the repository root:

```powershell
python -m pip install -r DataMapping/requirements.txt
python -m DataMapping.download_nodes
python -m DataMapping.main --input DataMapping/sample_primekg.csv --select first --all-rows --nodes DataMapping/data/nodes.csv
python Patients/show_patients.py
```

The checked-in outputs can be viewed immediately without network calls. For a fully offline rebuild using the saved label snapshot and node catalog:

```powershell
python -m DataMapping.main --input DataMapping/sample_primekg.csv --select first --all-rows --nodes DataMapping/output/nodes.csv --saved-labels DataMapping/output/mapping_full.json --offline
```

See [DataMapping/README.md](DataMapping/README.md) for full-dataset selection, API configuration, output schemas, entity-review decisions, and tests. `DataMapping/` is the single mapping implementation; superseded versions are available in Git history.

### Import the knowledge graph

```powershell
python -m DataMapping.neo4j_loader --dry-run
# After validating the inputs, import into the configured running instance:
python -m DataMapping.neo4j_loader
```

The loader reads local credentials from `DataMapping/neo4jkey/`, `.env`, or
environment variables. See the mapping guide for connection settings and schema.

### Run text-only retrieval

```powershell
python -m pip install -r TextRetrieval/requirements.txt
python -m TextRetrieval.download_model
python -m TextRetrieval.main build --demo
python -m TextRetrieval.main search --query "Persistent dry cough" --drug-id DB00492 --output TextRetrieval/output/cough_search.json
python -m TextRetrieval.main patient --input Patients/data --output TextRetrieval/output/all_patients.json
```

The model download is needed once. Embedding and search then run locally using saved label text, independently of the knowledge graph. Final experiments should build with a reviewed label-selection CSV instead of `--demo`. See [TextRetrieval/README.md](TextRetrieval/README.md) for review format, index settings, source metadata, and verification commands. Retrieved passages are evidence candidates; LLM risk reporting remains a later component.

### Data Sources
- **[PrimeKG](https://github.com/mims-harvard/PrimeKG):** Biomedical relationships between drugs, diseases, symptoms, and other entities.
- **[DailyMed](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm):** Drug labels, warnings, and adverse reactions.
- **[openFDA](https://open.fda.gov/apis/drug/label/):** API access to drug-label information.

### Planned Technologies
- Python and pandas for data processing
- Neo4j for knowledge graph storage; path retrieval is pending
- Sentence Transformers for text embeddings
- FAISS or another vector database for text retrieval
- OpenAI, Claude, or another available LLM for report generation
- scikit-learn for evaluation metrics

The tools may change as we explore the datasets and confirm what works best for the project.

### Repository guide

| Location | Purpose |
|---|---|
| [DataMapping](DataMapping/README.md) | Source loading, entity mapping, label collection, exports, and Neo4j import. |
| [TextRetrieval](TextRetrieval/README.md) | Label chunking, embeddings, vector index, and patient evidence search. |
| `Patients/` | Original fictional patient JSON and the terminal viewer. |
| [design.md](design.md) | End-to-end methodology, current results, and remaining research work. |
| `Documentations/` | Proposal source/PDF, research drafts, team plan, TA notes, and patient presentation guide. |

Superseded mapping code and duplicate guides were removed after consolidation.
The proposal's editable Word source is retained in `Documentations/` alongside
its PDF. Earlier mapping outputs and raw responses are preserved locally under
ignored `DataMapping/data/legacy_snapshots/`; older source versions remain in Git.

## 5. Project Timeline

| Week | Dates | Main Goal |
|---|---|---|
| 1 | Oct 30 – Nov 5 | Set up repository, explore datasets, and prepare sample patient input |
| 2 | Nov 6 – 12 | Build and test a small biomedical knowledge graph |
| 3 | Nov 13 – 19 | Prepare drug-label text and implement vector retrieval |
| 4 | Nov 20 – 26 | Integrate retrieval components and generate LLM reports |
| 5 | Nov 27 – Dec 3 | Evaluate results and compare the three approaches |
| 6 | Dec 4 – 8 | Finalize the research paper, code, documentation, and submission |

## 6. GitHub Collaboration

To keep our work organized and avoid conflicts, we'll follow a simple Git workflow.

1. Use `main` as our stable branch.
2. Create a feature branch when starting a new task, such as `feature/drug-mapping`.
3. Commit and push changes to the feature branch.
4. Open a Pull Request (PR) when changes are ready.
5. Have another team member review the PR before merging into `main`.

## 7. Project Deliverables

By the final submission, we aim to have the items below. Status as of Nov 27.

| # | Deliverable | Status |
|---|---|---|
| 1 | A small biomedical knowledge graph | Neo4j loader implemented and validated offline; path retrieval pending |
| 2 | Searchable drug-label passages | Implemented; product review and corpus expansion pending |
| 3 | Graph-only, text-only, and combined GraphRAG approaches | Not started |
| 4 | A working Python research prototype | In progress |
| 5 | Evaluation using fictional patient cases | In progress |
| 6 | Comparison of precision, recall, F1-score, and evidence support | Not started |
| 7 | A write up research paper | In progress |
| 8 | A technical one-pager | Not started |
| 9 | Documentation explaining how to run the project | In progress |
