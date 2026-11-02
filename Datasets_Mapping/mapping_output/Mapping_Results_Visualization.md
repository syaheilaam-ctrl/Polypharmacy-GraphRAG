# PrimeKG drug-label mapping results

> Candidate labels require manual review; no exact formulation has been selected.

## Run overview

- Report generated (UTC): 2026-11-02T21:24:17.586411+00:00
- Relationship rows: **3**
- Unique drug entities: **4**
- Returned candidate records: **39** across both APIs. Shared SetIDs may occur in both sources.

## How the files connect

```mermaid
flowchart LR
    A[Input relationships] --> B[Unique drug entities]
    B --> C[DailyMed labels]
    B --> D[openFDA labels]
    C --> E[Candidate labels and provenance]
    D --> E
    E --> F[Manual product review]
    B --> G[Lookup IDs joined back to rows]
```

Shared drugs reuse lookup results, which repeat across relationship rows. Disease and protein nodes are not searched.

## API coverage

| API | Drugs with candidates | No results | Errors / partial errors | Capped searches |
| --- | --- | --- | --- | --- |
| dailymed | 3 | 1 | 0 | 2 |
| openfda | 2 | 2 | 0 | 1 |

No results refers only to the submitted query. Capped searches returned fewer candidates than the API reported.

## Candidate counts by drug

| Drug | PrimeKG ID | DailyMed returned / reported | openFDA returned / reported |
| --- | --- | --- | --- |
| Rotigotine | DB05271 | 1 / 1 | 0 / 0 |
| Fosinopril | DB00492 | 10 / 25 | 10 / 12 |
| Lepirudin | DB00001 | 0 / 0 | 0 / 0 |
| Apixaban | DB06605 | 10 / 12 | 8 / 8 |

## Matching and identifier evidence

| Drug | API | Exact normalized names | Unverified candidates | Distinct supplied RxCUIs | Status |
| --- | --- | --- | --- | --- | --- |
| Rotigotine | dailymed | 1 | 0 | 0 | candidates_review_required |
| Rotigotine | openfda | 0 | 0 | 0 | no_results |
| Fosinopril | dailymed | 2 | 8 | 0 | candidates_review_required |
| Fosinopril | openfda | 3 | 7 | 5 | candidates_review_required |
| Lepirudin | dailymed | 0 | 0 | 0 | no_results |
| Lepirudin | openfda | 0 | 0 | 0 | no_results |
| Apixaban | dailymed | 10 | 0 | 0 | candidates_review_required |
| Apixaban | openfda | 8 | 0 | 4 | candidates_review_required |

Exact normalized names ignore case, punctuation and spacing. They do not establish identical strength, salt, route, manufacturer or formulation. RxCUIs may identify products rather than ingredients. Counts cover returned candidates only.

## Original relationships

| Row | Source node | Relationship | Target node |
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
    n0 -->|"contraindication"| n1
    n2 -->|"indication"| n1
    n3 -->|"drug_drug"| n4
```

These edges reproduce the input. Label retrieval does not validate an indication, contraindication or specific drug-pair interaction.

## Label-section availability

Counts show candidate records with extracted text, not counts of clinical risks.

| Section | DailyMed candidates with text | openFDA candidates with text |
| --- | --- | --- |
| boxed_warning | 20 | 18 |
| warnings | 1 | 10 |
| warnings_and_cautions | 10 | 8 |
| adverse_reactions | 21 | 18 |
| drug_interactions | 13 | 18 |
| contraindications | 21 | 18 |

Missing text does not imply absence of risk. CSV excerpts have truncation flags; full extracted sections remain in JSON.

## Example candidate provenance

One returned candidate per drug/API is shown for navigation, without ranking or selecting a product.

| Drug | API | Returned SetID | Name evidence |
| --- | --- | --- | --- |
| Rotigotine | dailymed | 939e28c5-f3a9-42c0-9a2d-8d471d82a6e0 | exact_normalized_product_name |
| Fosinopril | dailymed | aee04f17-8ee9-42f5-861f-b6ba17220ca4 | name_search_candidate_unverified |
| Fosinopril | openfda | 0a66f606-5e6f-473d-8a1e-9ef316adb2e2 | phrase_candidate_unverified |
| Apixaban | dailymed | 41a133ef-e461-48ad-8221-b735bdd0ec25 | exact_normalized_product_name |
| Apixaban | openfda | 095a08ac-cf0e-497e-a682-ddef38d6b29c | exact_normalized_product_name |

Retrieval dates, request URLs, cache usage and raw-response paths are recorded by lookup ID in [mapping_full.json](mapping_full.json).

## Errors and partial failures

No API errors or label-detail failures were recorded.

## Review and next steps

1. Confirm that the input contains all intended relationship rows.
2. Review candidate ingredient, formulation, strength, route and manufacturer.
3. Review no-result names for spelling, synonyms or salt names.
4. Expand capped searches if broader coverage is needed.
5. Join reviewed candidates by lookup ID and assess relationship evidence separately.

## Output files

- [relationships_mapped.csv](relationships_mapped.csv): original rows and endpoint summaries.
- [drugs.csv](drugs.csv): unique drug lookup summaries.
- [label_candidates.csv](label_candidates.csv): candidate IDs and label excerpts.
- [mapping_full.json](mapping_full.json): complete extracted results and provenance.
- `cache/`: original API responses.

Use a Markdown preview with Mermaid support to display diagrams. Tables remain readable without it.
