# Polypharmacy-GraphRAG

**Research goal:** Find out whether combining a medication knowledge graph (PrimeKG) with drug-label text helps an LLM catch medication risks in older adults better than using either source alone.

- **RQ1:** Does graph-guided text retrieval detect medication risks more accurately than text-only or graph-only retrieval?
- **RQ2:** Does hybrid retrieval reduce false alarms and unsupported claims?

**Group:** Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.

> All patients are fictional. The output is for research only and is not medical advice.

## What we found

Four fictional patients carry 14 planted medication conflicts. We ran each patient through three retrieval arms (`text_only`, `graph_only`, `combined`) and scored the 12 reports against the answer key.

- All three arms found **13 of 14** planted conflicts. We saw **no accuracy difference** (RQ1).
- Combined retrieval had the **best-supported claims** (9 of 19 fully supported, against 6 and 3) but the **same false alarms** in every arm (RQ2, a small trend).
- The test is small and easy, so these are indications, not proof. The full tables and limitations are in the notebook.

## Start here

Open [Polypharmacy_GraphRAG.ipynb](Polypharmacy_GraphRAG.ipynb) and choose **Run All**. It explains each component, shows a small example of what it does, and ends with the scored results. It reads the saved reports in `LLMReport/reports/`, so it **never calls the OpenAI API** and costs nothing to run.

## Pipeline

```
patient record → map to PrimeKG → search label text + query the graph → pack evidence (3 arms)
              → LLM finds conflicts → LLM recommends actions → citation check → report → score vs answer key
```

1. **Patient record:** a plain-text file with conditions, medicines, symptoms and labs.
2. **Mapping:** names in the record are matched to PrimeKG entries, and each drug's official label text is collected.
3. **Retrieval:** label text is split into passages and embedded for semantic search, and the graph is queried for drug interactions, side effects and similar links.
4. **Evidence packing:** the same 3,000-token budget is filled three ways: text only, graph only, or both.
5. **Report:** two LLM calls (find conflicts, then recommend actions), a check that every citation is real, and a standard report layout.
6. **Scoring:** the notebook compares the reports with `DummyPatientRecord/expected_conflicts.txt`.

More detail, including the diagram, models and formulas, is in [Documentations/design.md](Documentations/design.md).

## Repository guide

| Folder / file | What it is |
|---|---|
| `Polypharmacy_GraphRAG.ipynb` | The main walkthrough and results. Start here. |
| `DummyPatientRecord/` | Four fictional patient records and the answer key (scoring only, never given to the model). |
| `DataMapping/` | Maps patient terms to PrimeKG, collects drug labels, loads the graph into Neo4j, downloads PrimeKG. |
| `TextRetrieval/` | Cleans and chunks label text, builds MiniLM embeddings, runs semantic search. |
| `GraphRetrieval/` | Loads chunks into Neo4j, queries the graph with fixed templates, builds the three evidence packages. |
| `LLMReport/` | Orchestrates everything (`prepare`, `report`), calls the LLM, checks citations, writes reports. Prompts live in `prompts/`. |
| `LLMReport/reports/` | The saved results: 12 reports (4 patients × 3 arms) plus the evidence each one used. |
<<<<<<< HEAD
=======
| `DataMapping/review/` | A manual check of the development patients' drug labels (26 candidates, 3 rejected). Not part of the main pipeline; see its README. |
>>>>>>> origin/feature/llm-analysis
| `Patients/`, `DataMapping/output/` | Three earlier example patients and their mapping, kept for the original pipeline and its tests.  |
| `Documentations/` | Design, proposal, literature review, OpenAI setup guide, regression notebook, submission items. |

## How to run it

### 1. Set up Python (once)

Use Python 3.11 or newer (developed on 3.13). From the repository root:

```powershell
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
python -m pip install -r LLMReport/requirements.txt
```

This also installs the DataMapping and TextRetrieval requirements. The notebook's first cell installs anything still missing and downloads the MiniLM model (about 90 MB) on first use.

### 2. Get PrimeKG (once, about 1 GB)

```powershell
python -m DataMapping.download_primekg
```

This verifies the published checksum and saves `DataMapping/primeKGDataset/kg.csv`.

### 3. Connect Neo4j (once)

Create a free [Neo4j Aura](https://console.neo4j.io) instance and either:

- drop the downloaded `Neo4j-<id>-Created-<date>.txt` file into `DataMapping/neo4jkey/`, or
- copy `DataMapping/.env.example` to `DataMapping/.env` and fill in `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE`.

Wait a few minutes after creating the instance. Free instances pause after a few days of inactivity, so resume it in the Aura console if the connection fails. Credentials are git-ignored; never commit them.

### 4. Run the notebook

Open `Polypharmacy_GraphRAG.ipynb` in VS Code or Jupyter, pick the `.venv` kernel, and **Run All**.

- **First run:** about 5 to 10 minutes. It maps the patients (needs internet for the DailyMed and openFDA label lookups), builds the text index, loads the graph into Neo4j and prepares the evidence packages.
- **Later runs:** about a minute. Finished steps are skipped. Delete `LLMReport/work/` to force a full rebuild.
- **Result:** the last section reproduces the scoring tables and conclusion from the saved reports.

### 5. (Optional) Regenerate the reports with OpenAI

This is the only step that costs money, about 22,000 tokens per report and 12 reports in total. Skip it to reproduce the results from the saved reports.

1. Copy `LLMReport/.env.example` to `LLMReport/.env` and set `OPENAI_API_KEY`. The default model is set in `LLMReport/`; override it with `OPENAI_MODEL` or `--model`.
2. Run each patient (`DP001` to `DP004`) with each arm:

```powershell
python -m LLMReport.medication_report prepare --kg DataMapping/primeKGDataset/kg.csv
python -m LLMReport.medication_report report DP003 --arm combined --print
python -m LLMReport.medication_report report DP003 --arm text_only
python -m LLMReport.medication_report report DP003 --arm graph_only
```

Add `--dry-run` to save only the evidence and prompt without calling OpenAI. Re-run the notebook afterwards and the tables update. The written conclusion text is not automatic, so update it if the numbers change. LLM output varies from run to run, so a new run can word findings differently. See [LLMReport/README.md](LLMReport/README.md) for all options.

## More documentation

- [System design](Documentations/design.md): diagram, models, formulas and design choices.
- [LLMReport README](LLMReport/README.md) and [DataMapping README](DataMapping/README.md): component commands and options.
- [Submission items](Documentations/submission%20items/): contributions, links, LLM usage statement and related files.

