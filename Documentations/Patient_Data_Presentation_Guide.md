# Fictional Patients and Patient Viewer: Guide

> **November 16 update:** The viewer now reads `DataMapping/output/` and its normalized patient copies. See [the unified mapping guide](../DataMapping/README.md) for current commands and schemas. All current conditions and medications, plus six of seven symptom occurrences, map to real PrimeKG nodes; dizziness on standing remains unresolved. The examples below describe the original three-edge mapping prototype and its historical output paths.

A guide for explaining the fictional patient files. All patients are fictional. This is a research prototype, not medical advice.

## What was built

| Item | Location |
|---|---|
| 3 fictional patient files (JSON) | `Patients/data/patient_001.json`, `patient_002.json`, `patient_003.json` |
| Viewer program (Python, standard library only) | `Patients/show_patients.py` |
| Drug and relationship data it reads | `Datasets_Mapping/mapping_output/drugs.csv`, `relationships_mapped.csv` |

Run it:

```
py show_patients.py                        # all patients
py show_patients.py data/patient_002.json  # one patient
py show_patients.py --no-mapping           # skip the mapping lookup
```


### The problem
- Many older adults take several medicines at once. This is called **polypharmacy**.
- Medicines can interact with each other, or with a patient's health conditions.
- The full project uses a knowledge graph (PrimeKG) and drug labels (DailyMed, openFDA) to find these risks.
- Today: the first step. **Fake patient records, and a program that reads them.**

### Where the drugs come from
- Earlier we mapped PrimeKG drugs to official FDA labels. That gave a list of **4 drugs**:
  - Apixaban (blood thinner)
  - Fosinopril (blood pressure)
  - Rotigotine (Parkinson's patch)
  - Lepirudin (IV blood thinner)
- Every patient uses only these drugs, so everything connects to the mapped data.

### The 3 fictional patients

| Patient | Medicines | Conditions | Signs | Why it is interesting |
|---|---|---|---|---|
| **Margaret Ellis, 81F** | Apixaban, Fosinopril, Rotigotine | High blood pressure, atrial fibrillation, Parkinson's | Dizziness on standing, two falls | PrimeKG flags Rotigotine as **contraindicated** with hypertension |
| **Robert Haines, 74M** | Fosinopril, Apixaban | High blood pressure, atrial fibrillation, kidney disease | Dry cough, nosebleeds | Cough may be a side effect of the blood pressure drug |
| **Dorothy Nguyen, 69F** (in hospital) | Lepirudin, Apixaban, Fosinopril | Heparin-induced low platelets, high blood pressure | Bruising, blood in urine | PrimeKG lists a **drug interaction** between the two blood thinners |

### How the program works
- Each patient is a simple **JSON file**: name, age, conditions, medicines, symptoms, labs, notes.
- The program does three things:
  1. **Reads** each patient file.
  2. **Shows** the information in clean tables.
  3. **Looks up** the earlier mapping results: whether each drug has FDA labels, and which PrimeKG relationships involve this patient's drugs and conditions.
- Nothing to install. Only use standard Python.

### What the results show
- Margaret's page: PrimeKG says **Rotigotine is contraindicated with hypertension**.
- Dorothy's page: PrimeKG says **Lepirudin and Apixaban have a synergistic interaction**.
- Margaret and Robert's pages also show Fosinopril as an **indication** for hypertensive disorder (it is meant to treat it).
- This is the **input layer** for GraphRAG: patient data that links to the knowledge graph.
- Limits:
  - Lepirudin returned **no FDA label results**.
  - Label matches still need **manual review**.
  - The program only **displays** data. It does not judge risk.

### Next steps
- Connect patient data to graph and label search.
- Use an LLM to write a risk report with evidence.
- Compare graph-only, label-only and combined approaches.

## In plain words: what the warnings mean

- **PrimeKG** is a large database of known facts about medicines and diseases.
- The program checks whether any of those facts apply to a patient's medicines and conditions, and prints them.
- **Contraindicated** means doctors are warned not to use a medicine in people with a certain condition. Margaret has high blood pressure and uses Rotigotine, and she is dizzy and has fallen. This does not prove the patch is the cause. It is a warning sign worth checking.
- **Synergistic interaction** means two drugs strengthen each other's effect. For two blood thinners, that means more bleeding risk. Dorothy has bruising and blood in her urine.


## How relationships result work

It comes from the PrimeKG data and is copied through unchanged.

1. The input row already carries the label. In `Datasets_Mapping/sample_primekg.csv`:
   `relation=contraindication | x: DB05271 Rotigotine (drug) | y: 5044 hypertensive disorder (disease)`
2. `primekg_mapper.py` keeps the original columns and adds label lookups. That is why `relationships_mapped.csv` has `relation` and `display_relation` columns. It never judges the relation.
3. `show_patients.py` only matches IDs and prints the stored text:

```python
ids = {m.get("drugbank_id") for m in patient["medications"]}
cond_ids = {c.get("primekg_id") for c in patient["conditions"] if c.get("primekg_id")}
for r in rels:
    x, y = r["x_id"], r["y_id"]
    if x in ids and (y in ids or (r["y_type"] == "disease" and y in cond_ids)):
        hits.append([r["display_relation"], r["x_name"], r["y_name"]])
```

For Margaret, `DB05271` is in her medicines and `5044` is the ID of her hypertension condition, so the row matches. The patient files need correct IDs: they are the link between patient and graph.

Limits:
- Only edges in `relationships_mapped.csv` can match. It has **3 rows**, a tiny sample of PrimeKG.
- A condition with no PrimeKG ID (such as Parkinson disease in these files) cannot match any condition edge.

## PrimeKG relation types

The project lists the 30 relation types in `DatasetMapping_Sayan/primekg_loader.py` (`KNOWN_RELATIONS`). The meanings below are general descriptions of PrimeKG, not definitions from the project. Check them against the PrimeKG paper before presenting.

### Drug-related (most important for this project)

| Relation | Meaning | In our 3-row data? |
|---|---|---|
| `indication` | The drug is approved to treat this disease. | Yes |
| `contraindication` | The drug should not be used in people with this disease. | Yes |
| `off-label use` | Used for this disease but not officially approved for it. | No |
| `drug_drug` | Two drugs interact (shown as "synergistic interaction" in our CSV). | Yes |
| `drug_protein` | The drug acts on or binds to this protein. | No |
| `drug_effect` | The drug causes this side effect. | No |

### Disease-related

| Relation | Meaning |
|---|---|
| `disease_disease` | Two diseases are related. |
| `disease_protein` | A protein is linked to the disease. |
| `disease_phenotype_positive` | The disease typically shows this symptom or sign. |
| `disease_phenotype_negative` | The disease typically does not show this symptom or sign. |

### Protein, gene and biology

| Relation | Meaning |
|---|---|
| `protein_protein` | Two proteins interact. |
| `bioprocess_protein` | A protein takes part in this biological process. |
| `molfunc_protein` | A protein has this molecular function. |
| `cellcomp_protein` | A protein is found in this part of the cell. |
| `pathway_protein` | A protein is part of this biological pathway. |
| `phenotype_protein` | A protein is linked to this symptom or trait. |
| `anatomy_protein_present` | A protein is found in this body part or tissue. |
| `anatomy_protein_absent` | A protein is not found in this body part or tissue. |

### Hierarchies (same kind of thing linked to itself)

`anatomy_anatomy`, `bioprocess_bioprocess`, `cellcomp_cellcomp`, `molfunc_molfunc`, `pathway_pathway`, `phenotype_phenotype`: related items of the same kind, such as a part of a larger part.

### Environmental exposures

`exposure_disease`, `exposure_protein`, `exposure_bioprocess`, `exposure_molfunc`, `exposure_cellcomp`, `exposure_exposure`: an exposure, such as a chemical, linked to a disease, protein, biological process, molecular function, cell part or another exposure.

For polypharmacy, the most useful relations are `drug_drug` (two medicines), `contraindication` (drug and disease) and `drug_effect` (drug and side effect). `drug_effect` and `drug_protein` are not in the current 3-row sample, so the current patients cannot show them yet.

