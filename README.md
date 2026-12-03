# Polypharmacy-GraphRAG

**Research Goal:** Compare three approaches — graph-only, drug-label text-only, and combined GraphRAG (with an LLM) — to find out whether combining drug relationships with written medical evidence **improves medication-risk detection and reduces unsupported alerts**. The two primary research questions from the proposal are:

- **RQ1:** Does the combined approach detect more correct medication risks than graph-only or text-only retrieval?
- **RQ2:** Does the combined approach produce fewer unsupported alerts and better evidence citations?

The planned deliverable was an *LLM-generated structured audit* listing possible risks with supporting citations and an *insufficient-evidence* option. We evaluate this on three fictional older-adult patient cases.

**Group:** Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.

**Pipeline:** patient input → medical entity linking → text and graph retrieval → combined evidence → extractive analysis → LLM risk synthesis → development evaluation.

## Start here

1. Open [Polypharmacy_GraphRAG.ipynb](Polypharmacy_GraphRAG.ipynb) in VS Code or Jupyter.
2. Select a Python environment as the notebook kernel.
3. Select **Run All**.

The first cell installs project dependencies and downloads the pretrained **all-MiniLM-L6-v2** embedding model when needed. Initial setup requires internet access and may take several minutes; progress is displayed. Saved notebook outputs can also be read without running it.

The notebook reruns offline mapping and local text retrieval, displays **saved** graph/combined results, then runs Analysis, Evaluation, and the LLM risk synthesis. It does not connect to Neo4j or rebuild the full graph. No LLM API key is required: the saved risk reports are displayed, and regenerating them with the live model is optional.

## What is implemented

| Component | What it does | Location |
|---|---|---|
| Patient input | Three fictional cases with medications, conditions, symptoms, and labs. | `Patients/data/`, `Patients/show_patients.py` |
| Data mapping | Links patient mentions to PrimeKG IDs and collects drug-label candidates from DailyMed/openFDA. | `DataMapping/main.py`, `input/`, `output/` |
| Text retrieval | Cleans/chunks labels, creates pretrained MiniLM embeddings, and searches passages using cosine similarity. | `TextRetrieval/corpus.py`, `engine.py`, `__init__.py` |
| Graph retrieval | Retrieves patient-related PrimeKG relationships through Neo4j and assembles text-only, graph-only, and combined packages. | `DataMapping/graph/`, `GraphRetrieval/` |
| Analysis | Produces nine cited extractive reports: three patients × three evidence arms. Preserves structured patient context and mapping gaps. | `Analysis/main.py`, `Analysis/output/` |
| Evaluation | Compares entity links with a development reference, runs an exact-name baseline, and checks evidence packages/citations. | `Evaluation/main.py`, `input/`, `output/` |
| LLM risk synthesis | Generates a structured, citation-grounded medication-risk audit per patient × arm (with an *insufficient-evidence* option) and compares how many evidence-supported risks each arm surfaces. | `Synthesis/main.py`, `Synthesis/output/` |

**How this maps to the goal.** The three retrieval arms (graph-only, text-only, combined) feed the **LLM risk synthesis**, which is the proposal's structured audit: for each patient and arm the LLM lists possible risks, each citing retrieved evidence (`G#` graph facts / `T#` label passages) or abstaining with *insufficient evidence*. The Synthesis stage then compares the arms on the two research questions: how many evidence-supported risks each arm surfaces (**RQ1**) and how many unsupported alerts it produces (**RQ2**). The Analysis stage before it is a simpler extractive baseline that copies retrieved evidence with citations.

**What is not yet established.** These are development-scope results on three fictional cases, scored against an author-created reference, not an independent clinical evaluation. Clinical risk precision/recall/F1, human evidence review, and reviewed label candidates remain future work; no clinical-accuracy or superiority claim is made beyond evidence-supported risk coverage.

## Read the results

| Result | File |
|---|---|
| Mapping counts and unresolved mentions | [Mapping summary](DataMapping/output/Mapping_Results_Visualization.md) |
| Example cough search | [Text search](TextRetrieval/output/output_cough_search.txt) |
| Patient text retrieval | [Patient text results](TextRetrieval/output/output_text_patients.txt) |
| Graph facts and source paths | [Graph results](GraphRetrieval/output/graph_all_patients.json) |
| Three evidence packages per patient | [Combined results](GraphRetrieval/output/combined_all_patients.json) |
| Cited extractive reports | [Patient reports](Analysis/output/patient_reports.txt) |
| Entity-linking examples for the one-pager | [Topic notes](Analysis/output/entity_linking_notes.txt) |
| Evaluation summary and per-arm counts | [Evaluation results](Evaluation/output/evaluation.txt), [arm comparison](Evaluation/output/arm_comparison.csv) |
| LLM risk audit (readable) and three-arm risk comparison | [Risk reports](Synthesis/output/risk_reports.txt), [arm risk comparison](Synthesis/output/arm_risk_comparison.csv) |

Saved results contain **22/23 mapped entity occurrences**, **1,126 text chunks**, and an expanded graph with **295 nodes / 384 edges**. Dizziness on standing remains unresolved; Lepirudin has no indexed label evidence. Each package has a **3,000-token maximum**, although actual lengths differ. In combined results, patient-local `G` handles identify graph facts and `T` handles identify label passages.

The exact-name baseline finds **13/22 expected links**, compared with **22/22** for the saved mapping pipeline, which also correctly abstains once. The reference was created after inspecting development outputs and overlaps configured aliases. These figures measure development agreement, not independent accuracy. Valid, verbatim citations measure extraction integrity, not clinical support.

In the LLM risk audit, **RQ1** (more risks detected): the **combined** arm grounds **17** distinct evidence-supported risks across the three patients, versus **11** for text-only and **9** for graph-only, which combined covers the union of both. **RQ2** (fewer unsupported alerts): every grounded finding cites retrieved evidence, so there are **0 unsupported alerts** across all arms, plus **1** appropriate *insufficient-evidence* abstention (the Lepirudin–Apixaban overlap, which only the graph covers). This supports the proposal's hypothesis on these development cases; it is not an independent clinical evaluation.

## Run Analysis, Synthesis, and Evaluation separately

From the repository root, these stages use only Python's standard library and the saved project files:

```powershell
python -m Analysis.main
python -m Synthesis.main
python -m Evaluation.main
python -m unittest Evaluation.checks
```

Analysis writes to `Analysis/output/`; Synthesis reads the saved evidence packages and writes the risk audit and three-arm comparison to `Synthesis/output/`; Evaluation writes to `Evaluation/output/`. Rerun Analysis before Evaluation when its inputs change. To regenerate the risk reports with the live model instead of the saved copy, install `Synthesis/requirements.txt`, set `ANTHROPIC_API_KEY`, and run `python -m Synthesis.main generate`. To refresh the submission text snapshot, run:

```powershell
python -m Evaluation.main --submission-snapshot
```

For human review, complete `Analysis/output/evidence_review_template.csv`, save a separate copy in `Evaluation/input/`, and pass it with `--reviews path/to/completed_reviews.csv`. Use `yes`/`no` decisions, reviewer, and reason. Missing review scores remain null.

## Documentation and submission

- [System design](Documentations/design.md): architecture and implementation boundaries.
- [Regression notebook](Documentations/Regression_Tests.ipynb): 48 software checks across mapping, graph handoff, text retrieval, Analysis, and Evaluation; these are not clinical tests.
- [Submission items](Documentations/submission%20items/): `github.txt`, `llms_usage.txt`, `contributions.txt`, `output_analysis_evaluation.txt`, `links.txt`, `unshareable_data.txt`, and `other.txt`. The output filename is the descriptive `output_SENSIBLEDESCRIPTOR.txt` item.

## Optional: rebuild individual stages

The notebook and saved results are the simplest starting point. Expand this section only when rebuilding data, indexes, or a Neo4j database.

<details>
<summary>Command-line setup and rebuild commands</summary>

Run commands from the repository root with a Python environment compatible with the project requirements. The verified local environment uses Python 3.13. The notebook installs project packages automatically; command-line users can install them with:

```powershell
python -m pip install -r DataMapping/requirements.txt -r TextRetrieval/requirements.txt
```

View patients and rebuild mapping from saved labels/catalog without calling source APIs:

```powershell
python Patients/show_patients.py
python -m DataMapping.main --input DataMapping/input/sample_primekg.csv --select first --all-rows --nodes DataMapping/output/nodes.csv --saved-labels DataMapping/output/mapping_full.json --offline
```

For fresh source collection, run `python -m DataMapping.main download-nodes`, then run mapping without `--saved-labels` or `--offline`, using `--nodes DataMapping/input/nodes.csv`. Synonyms are in `DataMapping/input/aliases.json`; ambiguous matches remain for review.

Build and search the local text index:

```powershell
python -m TextRetrieval.engine download-model
python -m TextRetrieval.engine build --demo
python -m TextRetrieval.engine search --query "Persistent dry cough" --drug-id DB00492 --output TextRetrieval/output/cough_search.json
python -m TextRetrieval.engine patient --input Patients/data --output TextRetrieval/output/all_patients.json
python -m TextRetrieval.engine check
```

`--demo` allows unreviewed label candidates. For reviewed data, complete `TextRetrieval/input/label_review.example.csv` and replace `--demo` with `--reviews path/to/reviews.csv`. Only `keep` decisions are included. Unchanged builds reuse verified index artifacts; similarity scores are not risk probabilities.

To rebuild graph/combined results, prepare a running Neo4j database and local credentials using [DataMapping/.env.example](DataMapping/.env.example). Download the full PrimeKG `kg.csv` from the [dataset](https://doi.org/10.7910/DVN/IXA7BM); the sample edges cannot reproduce the expanded graph. After building the text index:

```powershell
python -m DataMapping.graph.loader --dry-run
python -m DataMapping.graph.loader
python -m GraphRetrieval.chunk_vector_index load --dry-run
python -m GraphRetrieval.chunk_vector_index load
python -m GraphRetrieval.graph_retrieval expand --kg "C:/data/primekg/kg.csv" --dry-run
python -m GraphRetrieval.graph_retrieval expand --kg "C:/data/primekg/kg.csv"
python -m GraphRetrieval.graph_retrieval patient --output GraphRetrieval/output/graph_results_rerun.json
python -m GraphRetrieval.combined_retrieval --mode demo_unreviewed --output GraphRetrieval/output/combined_results_rerun.json
```

Replace the example `kg.csv` path with your local file. Import/load/expand commands write to Neo4j; dry runs do not connect. On an already prepared database, run only the last two retrieval commands. These example destinations preserve the saved results. To analyze a new combined file, pass it to Analysis with `--retrieval`, then to Evaluation with the same `--retrieval` path. Each command provides `--help`.

</details>
