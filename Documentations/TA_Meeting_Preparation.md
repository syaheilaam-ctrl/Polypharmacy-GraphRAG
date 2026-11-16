# TA Meeting Preparation

Meeting: Friday, November 20, 2026  
Last updated: November 16, 2026

This is a living document for project progress, next steps, and questions for the TA. Update the progress and questions before future meetings, and recheck API limits when planning a larger collection run.

## Current progress

- Three fictional patient JSON files and a Python patient viewer exist in `Patients/`.
- `DataMapping/` is now the unified mapper, combining Sayan's chunked PrimeKG loader and openFDA matching with DailyMed, persistent caching, source provenance, and patient normalization. The two older folders remain historical references.
- The new live sample run covers three relationships, four drugs, **42 label candidates**, and **355 full-text label sections** across both APIs, with no API failures. Rotigotine now has a result from both sources; Lepirudin still returns no labels.
- The published PrimeKG node catalog validates **22/23 current patient entities**, including every condition and medication. Dizziness on standing remains explicitly unresolved because the catalog has no Dizziness node; the pipeline does not substitute vertigo or infer a diagnosis.
- `Patients/show_patients.py` now reads unified outputs and displays condition/symptom mapping statuses. Retrieval-ready exports include relationship rows, full label sections with provenance, and normalized patient copies.
- Label candidates still need review. Retrieved labels do not independently validate PrimeKG relationships.
- Graph construction and path retrieval, vector retrieval, LLM reporting, and evaluation remain to be implemented. Mapping software is implemented; drug-set expansion and product review remain data-curation work.

## Proposed next steps

1. Agree on a curated drug set, expand beyond the three sample edges, and review label products and available graph relationships.
2. Build a small graph and connect patient entities to relevant graph evidence.
3. Prepare label passages with source identifiers and implement text retrieval.
4. Integrate graph-only, text-only, and combined retrieval with a common LLM report format.
5. Prepare reviewed reference answers and separate development cases from held-out evaluation cases.

These are proposed priorities for discussion, not confirmed TA decisions.

## Dataset terminology and proposed scope

Unless we fine-tune a model, the graph and drug labels are a **retrieval dataset**, not model training data. Fictional patient cases form the development and evaluation dataset.

Proposed scope to discuss:

- **20 carefully selected drugs**, with relevant PrimeKG relationships and reviewed drug labels.
- **30–50 fictional patient cases**, including supported risks, cases with no supported risk, and insufficient-evidence cases.
- Download and cache label evidence once, then reuse it across experiments.

Drug count, graph-edge count, label count, passage count, and patient-case count are different measures. Record them separately. The proposed numbers are discussion targets, not a claim that they are sufficient or already completed.

## API limits and collection estimate

Checked against official documentation on **November 16, 2026**.

| API used by the project | Published request limits | Notes |
|---|---|---|
| openFDA drug-label API | Without a key: **240 requests/minute and 1,000 requests/day per IP**. With a free key: **240 requests/minute and 120,000 requests/day per key**. | The authentication page also says an API key is required, despite listing no-key quotas. Plan to use a free key. |
| DailyMed name search and label XML retrieval | **No numerical request-rate or daily quota found in the official documentation reviewed.** | This does not establish unlimited access. The mapper's default one-second delay is our implementation setting, not a published provider quota. |

Official sources:

- [openFDA authentication and quotas](https://open.fda.gov/apis/authentication/)
- [DailyMed web services](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm)
- [DailyMed label search parameters](https://dailymed.nlm.nih.gov/dailymed/webservices-help/v2/spls_api.cfm)
- [DailyMed label XML retrieval by SetID](https://dailymed.nlm.nih.gov/dailymed/webservices-help/v2/spls_setid_api.cfm)

### Estimated calls for 20 drugs

For `Datasets_Mapping/primekg_mapper.py`, using its default cap of ten candidates per API:

| Source | Estimated calls |
|---|---|
| openFDA | Approximately **20**: one search per unique drug entity; label text is included in the response. |
| DailyMed | Up to **220** under the assumptions below: 20 searches plus up to 200 label XML downloads. |

Assumptions: 20 distinct drug entities, one search page per drug, at most ten DailyMed candidates per drug, no retries, and no reusable cached responses. Additional pages, retries, or follow-up searches can increase calls; cache hits can reduce them. The mapper reuses lookups for repeated `(source, ID, original name)` entities, so graph-row count does not directly determine API-call count.

## Questions to ask the TA

### 1. Is our proposed dataset size sufficient?

“PrimeKG is large, so we propose limiting the project to **20 carefully selected drugs**, their relevant graph relationships, and reviewed drug labels, with **30–50 fictional patient cases** for development and evaluation. We would download and cache labels once to limit API calls. Is this scope sufficient for the course project, or would you expect broader coverage?”

### 2. How should we select the drugs and relationships?

“Should we prioritize drugs that cover our three target risk categories—drug interactions, prescribing cascades, and drug–condition cautions—or use a more representative sample? How can we avoid selecting only examples where our combined approach is likely to succeed?”

### 3. How should we establish reliable expected answers?

“Since we do not have clinical reviewers, would a written annotation rubric, source-supported expected answers, and independent review by two teammates be acceptable? How should we label cases where PrimeKG and drug-label evidence disagree or evidence is missing?”

### 4. What makes the three-way comparison fair?

“We plan to keep the patient cases, LLM, instructions, and output format fixed across graph-only, text-only, and combined retrieval. Should we also control the evidence or token budget, and would precision, recall, F1, and citation support be sufficient?”

### 5. What should we prioritize for the next milestone?

“We currently have patient inputs, drug-label mapping scripts, and sample outputs. Should our next priority be a complete pipeline on a small set of cases, or expanding and reviewing the dataset before integrating graph retrieval, text retrieval, and the LLM?”

## TA feedback and agreed actions

To be completed after the meeting.

| Topic | TA feedback / decision | Action | Owner | Target date |
|---|---|---|---|---|
| Dataset size and scope | Pending | | | |
| Drug selection | Pending | | | |
| Reference answers | Pending | | | |
| Evaluation design | Pending | | | |
| Next milestone | Pending | | | |

## Update history

- **November 16, 2026:** Created initial meeting preparation notes, five TA questions, proposed dataset scope, and verified API-limit references.
- **November 16, 2026:** Updated progress after implementing the unified mapper, connecting the patient viewer, validating condition/symptom IDs, and collecting fresh sample labels.
