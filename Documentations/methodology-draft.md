# Methodology — Draft Skeleton

---

## 5 Methodology

### 5.1 Pipeline overview

The prototype has six stages: patient input, entity mapping, knowledge-graph retrieval, label-text retrieval, LLM risk reporting, and evaluation.

**[TODO: Figure 1 — pipeline diagram, adapted from the README architecture chart (Section 3).]**

### 5.2 Data sources

- **PrimeKG** [14]. We use version 2.1 of the published node catalog (Harvard Dataverse file 6180617) [24], checked by SHA256 before use. The full edge file (`kg.csv`) is kept locally and not redistributed.
- **FDA drug labels.** We retrieve labels from openFDA [15] and DailyMed [16]. The two services can serve the same SPL document, so a passage found in both counts as one source, not two independent confirmations. We deduplicate by SPL set ID and section content hash.

### 5.3 Synthetic patient profiles

Each patient is a fictional JSON record with age, sex, weight, conditions, medications (DrugBank ID, dose, route, frequency, start date, indication), symptoms with onset dates, lab values, and free-text notes. All patients are fictional, and no real health data is used.

Three profiles exist so far, each built around one risk type:

| Patient | Age, sex | Medications                      | Key findings                                                      | Target risk type                                                              |
| ------- | -------- | -------------------------------- | ----------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| P001    | 81 F     | Apixaban, fosinopril, rotigotine | Hypertension; standing systolic BP 112 vs 148 seated; two falls   | Comorbidity caution (rotigotine contraindicated with hypertension in PrimeKG) |
| P002    | 74 M     | Fosinopril, apixaban             | Stage 3 CKD, eGFR 44, potassium 5.3 mmol/L; dry cough; nosebleeds | Organ caution; possible cascade (ACE-inhibitor cough)                         |
| P003    | 69 F     | Lepirudin, apixaban, fosinopril  | Heparin-induced thrombocytopenia; bruising; blood in urine        | Drug–drug conflict (two anticoagulants)                                       |

**[TODO: final number of profiles, N; how cases are split between development and held-out test sets.]**

### 5.4 Entity mapping

**Drugs to labels.** For each drug, openFDA is searched by generic, brand, and substance name; DailyMed is searched by generic and brand name, and the SPL XML of each candidate is downloaded. Up to ten candidates per drug per source are kept. Candidates are ranked by exact generic, substance, or brand match, then salt variants, then partial or combination matches, with newer labels first. A name match does not establish the same formulation, salt, strength, or route, so every candidate is flagged for manual review before it can be used as evidence.

**Conditions and symptoms to PrimeKG nodes.** Patient conditions map to disease nodes and symptoms to effect/phenotype nodes. Each entity is resolved in this order:

1. A reviewed override, or an ID supplied in the input that matches a real catalog node and its name.
2. A unique exact match on the normalized name.
3. A unique match through an explicit synonym list.
4. Otherwise, broader, ambiguous, or fuzzy matches are reported for review and never accepted automatically.

In the current three patients, 22 of 23 entity occurrences map: all 8 conditions, all 8 medications, and 6 of 7 symptoms. "Dizziness on standing" has no matching node in the catalog. We keep it unmapped rather than substitute a related node, and it stays available to text retrieval.

**[TODO: results of the label review: kept, rejected, and uncertain candidates per drug; drugs with no label (currently lepirudin).]**

### 5.5 Knowledge-graph construction and path retrieval

**[TODO: graph store (NetworkX or Neo4j) and how edges from `relationships_mapped.csv` are loaded.]**

**[TODO: the selected PrimeKG subgraph — the expanded drug set (about 20 drugs, per the data review plan) and the relation types kept: `drug_drug`, `indication`, `contraindication`, `drug_effect`, `drug_protein`.]**

Path templates, one per risk type:

| Risk type                   | Path template                                                          | Example                          |
| --------------------------- | ---------------------------------------------------------------------- | -------------------------------- |
| Prescribing cascade         | Drug A → side effect ← (indication) Drug B                             | **[TODO]**                       |
| Drug–drug conflict          | Drug A – Drug B (`drug_drug`), or Drug A → protein ← Drug B            | Lepirudin – apixaban (P003)      |
| Organ / comorbidity caution | Drug → contraindicated condition, or Drug → effect ← patient condition | Rotigotine → hypertension (P001) |

**[TODO: maximum hop depth (2 or 3) and how hub nodes are limited.]**

### 5.6 Label-text retrieval

The mapping stage produces one record per nonempty label section, with the section text, SPL set ID, version, date, source URL, and a content hash. The current sample holds 355 sections from 26 set IDs across 13 section types, including adverse reactions, drug interactions, precautions, warnings and cautions, contraindications, boxed warnings, and use in specific populations.

**[TODO: chunking rule (size, overlap, whether chunks cross section boundaries).]**
**[TODO: embedding model and vector index (e.g., Sentence Transformers + FAISS); number of passages retrieved, k.]**

### 5.7 Retrieval modes

All three modes receive the same patient profile and pass their evidence to the same LLM prompt.

- **Graph-only.** PrimeKG paths from 5.5, serialized as text, with no label passages.
- **Text-only.** Vector search over label chunks using the patient's medications, conditions, and symptoms as queries, with no graph paths.
- **Hybrid.** PrimeKG paths first. The middle node of each path becomes a targeted query, restricted to the drugs on that path and to their adverse-reaction, drug-interaction, and precaution sections. The LLM receives the paths and the retrieved passages.

**[TODO: exact query construction for the text-only mode; how graph paths are serialized into the prompt.]**

### 5.8 LLM risk report

**[TODO: model name and version, temperature, maximum tokens, and the prompt (in an appendix).]**

The LLM must return strict JSON. Each flagged risk has one verdict, `supported_risk`, `no_risk`, or `insufficient_evidence`, and cites the evidence it relies on. An illustrative output for P002 (schema not final):

```json
{
  "patient_id": "P002",
  "risks": [
    {
      "risk_type": "organ_caution",
      "drugs": ["Fosinopril"],
      "finding": "Hyperkalemia risk with stage 3 chronic kidney disease",
      "verdict": "supported_risk",
      "evidence": {
        "kg_row": ["<PrimeKG row ID>"],
        "fda_set_id": ["<SPL set ID>"],
        "section": "precautions"
      }
    }
  ]
}
```

Outputs that fail schema validation are **[TODO: retried / counted as errors]**.

### 5.9 Evaluation

**Reference labels.** **[TODO: who writes the expected risks for each patient, the evidence each label must cite, and how disagreements are resolved.]** Reference labels are written before any system is run.

**RQ1 metrics.** Precision, recall, and F1 for each retrieval mode, computed over **[TODO: unit — patient–risk pairs, or patient–drug-pair–risk-type triples]**. **[TODO: whether results are also reported per risk type.]**

**RQ2 metrics.**

- _False-positive rate:_ the share of drug pairs labeled safe that a mode flags as `supported_risk`.
- _Citation support rate:_ the share of claims whose cited `fda_set_id` passage actually supports the claim. **[TODO: who judges support, and whether a second reviewer checks a sample.]**

**Error analysis.** We review missed risks, false alarms, and unsupported citations for each mode.

### 5.10 Reproducibility

Each mapping run writes a manifest with input hashes, settings, output counts, and API failures. Raw API responses are cached with retrieval dates, and a run can be rebuilt offline from a saved label snapshot. **[TODO: record the LLM version, prompt, and retrieval settings for every experiment run.]**

---

## New reference

24. Chandak, P. (2022). _PrimeKG_ (Version 2.1) [Data set]. Harvard Dataverse. https://doi.org/10.7910/DVN/IXA7BM
