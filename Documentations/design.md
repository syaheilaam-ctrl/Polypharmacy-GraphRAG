# System design

**Goal:** Compare three ways of giving an LLM evidence for a medication-risk review (label text only, knowledge graph only, or both) and measure which finds more real conflicts with fewer false alarms (RQ1 and RQ2).

The system takes a fictional patient record, finds evidence for that patient, asks an LLM to report the medication conflicts, and checks the report. Nothing is trained: the project uses a pretrained embedding model, an existing knowledge graph and an existing LLM. Run instructions are in the [README](../README.md); results are in the [notebook](../Polypharmacy_GraphRAG.ipynb).

## How the components fit together

```mermaid
flowchart TD
    subgraph IN["Inputs"]
        REC["Patient records<br/>DummyPatientRecord/*.txt"]
        KG["PrimeKG knowledge graph<br/>kg.csv"]
        LAB["Drug labels<br/>DailyMed + openFDA"]
        KEY["Answer key<br/>expected_conflicts.txt<br/>(scoring only)"]
    end

    subgraph PREP["Preparation (run once)"]
        DM["DataMapping<br/>rule-based entity linking<br/>label collection"]
        TR["TextRetrieval<br/>chunk, then embed<br/>MiniLM-L6, 384 numbers"]
        NEO[("Neo4j<br/>graph + vector index<br/>of label chunks")]
    end

    subgraph RET["Retrieval (per patient)"]
        TS["Text search<br/>cosine similarity<br/>+ rank fusion"]
        GS["Graph search<br/>6 fixed Cypher templates"]
        PK["Evidence packing<br/>3,000-token budget"]
    end

    subgraph ARMS["Three arms, same budget"]
        A1["text_only"]
        A2["graph_only"]
        A3["combined<br/>graph facts max 40%"]
    end

    subgraph GEN["LLMReport"]
        L1["LLM step 1<br/>find conflicts (JSON)"]
        L2["LLM step 2<br/>recommend actions (JSON)"]
        CC["Citation check<br/>+ report layout"]
    end

    EV["Notebook scoring<br/>recall, precision,<br/>support, citations"]

    REC --> DM
    KG --> DM
    LAB --> DM
    DM --> TR
    DM --> NEO
    TR --> NEO
    NEO --> TS
    NEO --> GS
    TS --> PK
    GS --> PK
    PK --> A1 & A2 & A3
    A1 & A2 & A3 --> L1 --> L2 --> CC
    CC --> EV
    KEY -.-> EV
```

Solid arrows are data flow. The dotted arrow means the answer key is only used at the end and is never shown to the model.

## Components, methods and NLP concepts

| Component | What it does | NLP / model concept | Key settings |
|---|---|---|---|
| **DummyPatientRecord** | Four fictional patients with planted conflicts, plus the answer key. | Section-based text parsing. Record notes are hidden from the model because they can give the answer away. | 14 planted conflicts, with "not a conflict" traps. |
| **DataMapping** | Links each medicine, condition and symptom in a record to a PrimeKG entry; collects each drug's label sections. | **Entity linking** (rule-based, not trained): supplied ID, then exact normalized name, then alias or synonym. Unmapped terms are kept visible. | 53 of 54 terms mapped in our run. |
| **TextRetrieval** | Splits label text into passages and builds a searchable index. | **Chunking** with overlap; **WordPiece tokenization**; **sentence embeddings** (`all-MiniLM-L6-v2`, a small transformer) for **semantic search**. | 180-token chunks, 30-token overlap, 384 dimensions, 5,761 chunks. |
| **GraphRetrieval** | Loads chunks into Neo4j, asks the graph about the patient's drugs and conditions, then builds the evidence packages. | **Knowledge-graph retrieval** with templates; **vector search** in Neo4j; **hybrid retrieval** fused by reciprocal rank. | 6 templates, top 5 passages per query, 3 per graph-guided query. |
| **LLMReport** | Runs the pipeline, calls the LLM twice, validates citations, writes the report. | **Retrieval-augmented generation**; **structured output** (JSON schema); **prompt chaining**; **citation grounding**. | OpenAI chat model, two calls per report. |
| **Notebook scoring** | Compares reports with the answer key. | Precision, recall, F1 and claim-support counts. | Matching by drug names. |

### The six graph templates

| Template | Question it asks the graph |
|---|---|
| `drug_interaction` | Do two of the patient's drugs have an interaction edge? |
| `drug_condition` | Is a drug contraindicated, indicated or used off-label for one of the patient's conditions? |
| `side_effect` | Is a patient symptom a known side effect of one of the patient's drugs? |
| `prescribing_cascade` | Could a side effect of drug A be treated by drug B? |
| `condition_explains` | Could a patient condition explain a symptom instead of a drug? |
| `shared_protein` | Do two drugs act on the same protein? |

A match one hierarchy step away (a parent or child term) is reported as weaker than an exact match.

## The three arms

All arms see the same patient, model, prompts and 3,000-token budget. Only the evidence differs, so a difference in results comes from the type of evidence, not the amount.

| Arm | Evidence the LLM sees | Source of passages and facts |
|---|---|---|
| `text_only` | Label passages only | Patient-based queries over the label chunks, fused by rank. |
| `graph_only` | Graph facts only | Template results, ordered by risk. |
| `combined` | Graph facts (at most 40% of the budget), then label passages linked to those facts, then the remaining patient-query passages | Graph facts guide narrower label searches, so passages explain the facts. |

Every item has a handle (`G1`, `G2` for graph facts, `T1`, `T2` for label passages) that the LLM must cite.

## Formulas

| Where | Formula | Plain meaning |
|---|---|---|
| Chunking | step = window − overlap = 180 − 30 = 150 tokens | Each passage starts 150 tokens after the previous one, so neighbouring passages share 30 tokens and a sentence is not cut off without context. |
| Embedding | passage → vector **e** ∈ ℝ³⁸⁴, then **ê** = **e** / ‖**e**‖ | The model turns text into 384 numbers; scaling to length 1 makes comparison fair. |
| Semantic search | cos(**q**, **c**) = **q̂** · **ĉ** | Similarity of a question and a passage. 1 means very similar meaning. It is not a risk probability. |
| Rank fusion (RRF) | score(c) = Σ over query lists 1 / (60 + rank of c in that list) | A passage found by several queries, or ranked high in one, gets a higher score. 60 is the usual constant. |
| Evidence budget | graph facts fill up to 0.4 × 3000 = 1,200 tokens; every item is added while used + item tokens ≤ limit; total ≤ 3,000 | Fixed budget for fairness. The same size limit applies to every arm. |
| Citation check | valid = \|cited handles ∩ handles in the package\| / \|cited handles\| | Flags invented or out-of-package handles. A valid handle does not prove the claim is true. |
| Recall | TP / (TP + FN) = found / expected | Share of planted conflicts the report found. We got 13 / 14 = 93%. |
| Precision | TP / (TP + FP) = found / reported | Share of reported conflicts that are in the key. We got 13 / 19 = 68%. |
| F1 | 2·P·R / (P + R) = 2TP / (2TP + FP + FN) | One number balancing both. We got 26 / 33 ≈ 0.79. |

## Data and files passed between components

| Artifact | Made by | Used by |
|---|---|---|
| `LLMReport/work/mapping/` (mapped patients, label sections, drug and entity tables) | DataMapping | TextRetrieval, Neo4j loader |
| `LLMReport/work/text_index/` (`chunks.jsonl`, `embeddings.npy`, `manifest.json`) | TextRetrieval | Notebook search demo, chunk loader |
| Neo4j dataset `dummy` (graph nodes and edges, label chunks, vector index) | Neo4j loader, `GraphRetrieval.chunk_vector_index`, `GraphRetrieval.graph_retrieval expand` | GraphRetrieval |
| `LLMReport/reports/<ID>_<arm>_<time>.json` and `.txt` | LLMReport | Notebook scoring |
| `LLMReport/reports/<ID>_<arm>_<time>_evidence.json` | `report --dry-run` | Notebook retrieval section |

`LLMReport/work/` is rebuilt on demand and is not committed. `LLMReport/reports/` is committed because it holds the results.

## Design choices

- **Same budget, same prompts, same cases** for every arm, so the comparison is fair.
- **No model training.** Embeddings, the graph and the LLM are used as provided, which keeps the project reproducible.
- **Exact search.** The index is small (5,761 chunks), so search is an exact dot product, with no approximate index needed.
- **Evidence is a candidate, not a verdict.** A graph edge or a similar passage suggests a risk but does not prove it. PrimeKG side effects were mined from drug labels, so a side effect that appears in both the graph and a label is one source seen twice.
- **Answer key kept apart.** The model never sees `expected_conflicts.txt` or the record notes.
- **Cost control.** The notebook only reads saved reports; paid LLM calls happen only when you run `report` yourself.

## Limits

- Four fictional patients and 14 planted conflicts: too few for statistical claims.
- Matching to the answer key is by drug names, so it is approximate; extra findings were not reviewed by a clinician.
- "Evidence support" is the LLM's own rating of its claims.
- Drug labels come from public APIs (up to 3 candidate labels per drug) and were not reviewed by a person.

