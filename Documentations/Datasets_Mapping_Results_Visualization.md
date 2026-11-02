# PrimeKG drug-label mapping results

> This report summarizes the saved mapping output. Candidate labels require review; no exact product formulation has been selected.

## Run overview

- Relationship rows: **3**
- Unique drug entities: **4**
- Returned label candidate records: **39** (counts include both APIs; shared SetIDs can occur across APIs).
- Source folder: `C:\Users\syahe\OneDrive\Northeastern University - MSCS\CS6120 - NLP\Final Project\working\repo\Polypharmacy-GraphRAG\Datasets_Mapping\mapping_output`
- This run contains three rows, matching the supplied sample size; it does not represent the full planned ~35-row dataset.

## How the files connect

```mermaid
flowchart LR
    A[PrimeKG relationship rows] --> B[Unique drug entities]
    B --> C[DailyMed name search and label XML]
    B --> D[openFDA label search]
    C --> E[Candidate labels and provenance]
    D --> E
    E --> F[Manual product review]
    B --> G[Lookup IDs joined back to each row]
```

Each row keeps its original relationship and node fields. Repeated drug entities share a lookup ID, so row-level results may repeat the same drug search. Protein and disease nodes are not sent to the APIs.

## API coverage

| API | Drugs with candidates | No results | Errors / partial errors | Capped searches |
| --- | --- | --- | --- | --- |
| dailymed | 3 | 1 | 0 | 2 |
| openfda | 2 | 2 | 0 | 1 |

“No results” applies to the submitted name query. It does not establish that a drug has no label. Capped searches mean that more records were reported than were downloaded.

## Candidate counts by drug

| Drug | PrimeKG ID | DailyMed returned / reported | openFDA returned / reported |
| --- | --- | --- | --- |
| Rotigotine | DB05271 | 1 / 1 | 0 / 0 |
| Fosinopril | DB00492 | 10 / 25 | 10 / 12 |
| Lepirudin | DB00001 | 0 / 0 | 0 / 0 |
| Apixaban | DB06605 | 10 / 12 | 8 / 8 |

### Returned candidate counts

```mermaid
flowchart LR
    drug0["Rotigotine"] --> dm0["DailyMed: 1 returned"]
    drug0 --> fda0["openFDA: 0 returned"]
    drug1["Fosinopril"] --> dm1["DailyMed: 10 returned"]
    drug1 --> fda1["openFDA: 10 returned"]
    drug2["Lepirudin"] --> dm2["DailyMed: 0 returned"]
    drug2 --> fda2["openFDA: 0 returned"]
    drug3["Apixaban"] --> dm3["DailyMed: 10 returned"]
    drug3 --> fda3["openFDA: 8 returned"]
```

## Original relationships

| Row | Source drug / node | Relationship | Target drug / node |
| --- | --- | --- | --- |
| 1 | Rotigotine | contraindication | hypertensive disorder |
| 2 | Fosinopril | indication | hypertensive disorder |
| 3 | Lepirudin | drug_drug | Apixaban |

```mermaid
flowchart LR
    n0["Rotigotine (drug)"]
    n1["hypertensive disorder (disease)"]
    n2["Fosinopril (drug)"]
    n3["Lepirudin (drug)"]
    n4["Apixaban (drug)"]
    n0 -->|contraindication| n1
    n2 -->|indication| n1
    n3 -->|drug_drug| n4
```

Edges above reproduce the input graph. Retrieving a label does not confirm an indication, contraindication, or interaction edge. In particular, finding interaction text for a drug does not verify the specific input drug pair.

## Matching and identifier evidence

| Drug | API | Exact normalized name candidates | Unverified name candidates | Distinct supplied RxCUIs | Status |
| --- | --- | --- | --- | --- | --- |
| Rotigotine | dailymed | 1 | 0 | 0 | candidates_review_required |
| Rotigotine | openfda | 0 | 0 | 0 | no_results |
| Fosinopril | dailymed | 2 | 8 | 0 | candidates_review_required |
| Fosinopril | openfda | 3 | 7 | 5 | candidates_review_required |
| Lepirudin | dailymed | 0 | 0 | 0 | no_results |
| Lepirudin | openfda | 0 | 0 | 0 | no_results |
| Apixaban | dailymed | 10 | 0 | 0 | candidates_review_required |
| Apixaban | openfda | 8 | 0 | 4 | candidates_review_required |

An exact normalized name comparison ignores case, punctuation and spacing. It does not prove identical strength, salt, route, manufacturer or formulation. RxCUIs are counted only when supplied by the source; they may identify products rather than ingredients. Counts refer only to returned candidates.

## Label-section availability

Counts below show candidate records with nonempty extracted text, not counts of adverse events or clinical risks.

| Section | DailyMed candidates with text | openFDA candidates with text |
| --- | --- | --- |
| boxed_warning | 20 | 18 |
| warnings | 1 | 10 |
| warnings_and_cautions | 10 | 8 |
| adverse_reactions | 21 | 18 |
| drug_interactions | 13 | 18 |
| contraindications | 21 | 18 |

Missing text can reflect source coverage, label structure or extraction limits. It must not be read as absence of a warning or interaction. CSV sections are excerpts; truncation flags and full JSON/cache provide the remaining evidence.

## Example candidate provenance

One returned candidate per drug/API is shown for navigation, without ranking or selecting a product.

| Drug | API | Returned SetID | Name evidence | Inspect |
| --- | --- | --- | --- | --- |
| Rotigotine | dailymed | 939e28c5-f3a9-42c0-9a2d-8d471d82a6e0 | exact_normalized_product_name | [DailyMed label](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=939e28c5-f3a9-42c0-9a2d-8d471d82a6e0) |
| Fosinopril | dailymed | aee04f17-8ee9-42f5-861f-b6ba17220ca4 | name_search_candidate_unverified | [DailyMed label](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=aee04f17-8ee9-42f5-861f-b6ba17220ca4) |
| Fosinopril | openfda | 0a66f606-5e6f-473d-8a1e-9ef316adb2e2 | phrase_candidate_unverified | [openFDA record query](https://api.fda.gov/drug/label.json?search=set_id%3A%220a66f606-5e6f-473d-8a1e-9ef316adb2e2%22&limit=1) |
| Apixaban | dailymed | 41a133ef-e461-48ad-8221-b735bdd0ec25 | exact_normalized_product_name | [DailyMed label](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=41a133ef-e461-48ad-8221-b735bdd0ec25) |
| Apixaban | openfda | 095a08ac-cf0e-497e-a682-ddef38d6b29c | exact_normalized_product_name | [openFDA record query](https://api.fda.gov/drug/label.json?search=set_id%3A%22095a08ac-cf0e-497e-a682-ddef38d6b29c%22&limit=1) |

For retrieval timestamps, request URLs, cache usage and complete response evidence, locate the matching lookup ID and API in `mapping_full.json`.

## Review and next steps

1. Confirm that the input contains all intended relationship rows; the saved run has only three.
2. Review candidates against the intended ingredient and product details. Keep multiple candidates when the graph names only an ingredient.
3. Review no-result queries for spelling, synonyms or salt names before deciding whether to run another search.
4. Expand capped searches if broader product coverage is needed.
5. Join reviewed candidates back using lookup IDs; assess evidence for each relationship separately.

## Output file guide

| File | Purpose |
| --- | --- |
| relationships_mapped.csv | Original relationship rows plus endpoint lookup summaries |
| drugs.csv | One lookup summary per unique drug entity |
| label_candidates.csv | Candidate IDs, name evidence and bounded label excerpts |
| mapping_full.json | Full extracted results, API statuses and provenance |
| cache/ | Original responses with retrieval timestamps |

Render this file in a Markdown viewer that supports Mermaid to display the diagrams. Tables remain readable without Mermaid support.
