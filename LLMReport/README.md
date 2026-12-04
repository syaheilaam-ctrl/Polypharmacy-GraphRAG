# LLM medication conflict report

`medication_report.py` turns one patient record into a medication conflict report:

**patient record → PrimeKG mapping → Neo4j evidence (graph facts + label passages) → OpenAI, in two LangChain steps → report**

Step 1 finds the conflicts (drug interactions, drug–condition problems, side effects that explain symptoms, prescribing cascades, opposing or duplicate drugs, dose and lab concerns). Step 2 recommends what to do about each one: stop, substitute, reduce, monitor, with alternatives checked against the patient's other drugs. Both steps return structured JSON (OpenAI structured outputs), and the script renders the text report itself, so every report has the same layout.

The patients are fictional and the output is for a clinician to review. It is not medical advice.

## Setup

From the repository root, in your environment:

```bash
python -m pip install -r LLMReport/requirements.txt
```
```bash
cp LLMReport/.env.example LLMReport/.env
```

Put your key in `LLMReport/.env` as `OPENAI_API_KEY=sk-...`; it is git-ignored. The `OPENAI_API_KEY` environment variable works too. The default model is `gpt-6.2-sol`; change it with `OPENAI_MODEL` in `.env` or `--model`.

## Load the dummy patients (once, and after editing a record)

```bash
python -m LLMReport.medication_report prepare
```

This runs the existing pipeline for every `DummyPatientRecord/patient_*.txt`, into `LLMReport/work/` and the separate Neo4j dataset `dummy`, so the original three patients in `polypharmacy` are untouched:

1. map medicines, symptoms and conditions to PrimeKG and fetch the drug labels (`DataMapping.main`, about 3 minutes);
2. build the text index (`TextRetrieval.main build`);
3. import the graph, load the chunks and vector index, and add the PrimeKG edges around the patients (`DataMapping.neo4j_loader`, `GraphRetrieval.chunk_vector_index load`, `GraphRetrieval.graph_retrieval expand`).

`--local-only` stops before Neo4j. `--offline` reuses cached label responses. Expansion needs the full `kg.csv`: pass `--kg` or set `PRIMEKG_CSV`.

## Write a report

```bash
python -m LLMReport.medication_report report DP003 --print
```

The patient can be an ID (`DP003`), a record path, or a mapped JSON such as `DataMapping/output/mapped_patients/patient_002.json`, which uses the `polypharmacy` dataset. Each run saves `LLMReport/reports/<ID>_<arm>_<time>.txt` and a `.json` with the structured answer, the evidence sent, token usage, prompt hashes and settings.

| Option | Default | Meaning |
|---|---|---|
| `--arm` | `combined` | Evidence the model sees: `combined`, `text_only` or `graph_only`. Run all three to compare the arms |
| `--dry-run` | off | Save the evidence and the exact prompt; no OpenAI call |
| `--model` | `gpt-6.2-sol` | Any OpenAI chat model with structured outputs |
| `--reasoning-effort` | model default | `low` to `max`, for reasoning models |
| `--budget-tokens` | 3000 | Evidence budget, the same for every arm |
| `--graph-share` | 0.4 | Most of the combined budget graph facts may use |
| `--include-notes` | off | Also send the record's NOTES. Left out by default because notes can give away the answer |

## Files

| File | What it is |
|---|---|
| `medication_report.py` | The script: record parsing, `prepare`, retrieval, the two LangChain steps, citation check, report |
| `prompts/system_prompt.txt` | Role, evidence rules and clinical reasoning rules, shared by both steps |
| `prompts/analysis_prompt.txt` | Step 1: conflict categories, severity and evidence-support scales |
| `prompts/recommendation_prompt.txt` | Step 2: actions, alternatives, monitoring and urgency |
| `aliases.json` | Synonyms the dummy records need, added to `DataMapping/aliases.json` at run time |
| `.env.example` | Where the OpenAI key goes |

Prompts use `{placeholders}` for the patient record, coverage note and evidence. The script refuses a prompt whose placeholders change, so write a literal brace as `{{` or `}}`.

## Record format (`DummyPatientRecord/patient_*.txt`)

Header lines (`Patient ID:`, `Age:`, `Sex:`, `Weight (kg):`, `Record date:`), then sections of `- ` items with `|`-separated fields:

```text
CONDITIONS
- Atrial fibrillation | since 2019
MEDICATIONS
- Warfarin | 5 mg | oral | once daily | started 2019-04-02 | for stroke prevention | DrugBank DB00682
SYMPTOMS
- Melena | onset 2026-11-04 | moderate | black, tarry stools
LABS
- INR | 4.6 | ratio | 2026-11-05
NOTES
Free text.
```

Use names in the PrimeKG catalog (or add a synonym to `aliases.json`). `prepare` warns about any term it cannot map; unmapped terms are still searched in label text. `DummyPatientRecord/expected_conflicts.txt` is the answer key for scoring reports; the script never reads it.

## How the evidence is packed

PrimeKG lists an interaction for most pairs of common drugs, and patients on five or six of them get 40 to 90 graph facts, most of them proteins two drugs share. So graph facts go in risk order (interactions, contraindications, exact side-effect matches and cascades first, then hierarchy steps, then shared proteins, then indications), and in the combined arm they take at most 40% of the budget. Label passages linked to those facts come next, then the remaining patient-query passages. The prompts tell the model that a bare PrimeKG interaction carries no severity, and that a side effect seen in both sources is one source seen twice.

