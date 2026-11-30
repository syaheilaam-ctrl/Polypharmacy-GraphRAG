# Polypharmacy & Multi-Drug Cascade Auditor for Geriatric Care — Research Paper Draft

**Authors:** Sayan Pramanik, Syaheila Abd Majid, Kamya Kanara, Muchen Qi


---

## Abstract

**[TODO: write last, about 150–200 words: the problem (hidden medication risks in older adults on many drugs), the approach (graph-guided retrieval over PrimeKG and FDA drug labels), the setup (N synthetic patients, three retrieval modes, same LLM), the headline results for RQ1 and RQ2, and the main conclusion.]**

## 1 Introduction

Polypharmacy is now common in older adults. In a nationally representative U.S. cohort aged 62–85, concurrent use of five or more prescription medications rose from 30.6% in 2005–2006 to 35.8% in 2010–2011 [1]. Each added drug raises the risk of adverse drug events, drug–drug interactions, and non-adherence [2]. U.S. adults aged 65 and older had an estimated 99,628 emergency hospitalizations per year for adverse drug events in 2007–2009, nearly half of them in adults 80 or older [3].

A medication review must catch three kinds of risk hidden in a patient's medication list:

1. **Prescribing cascades.** A side effect of Drug A is misread as a new condition and treated with Drug B, instead of revisiting Drug A [4, 5]. A systematic review of 101 studies found cascades across many drug classes, such as calcium channel blockers followed by loop diuretics, and amiodarone followed by levothyroxine [6].
2. **Drug–drug conflicts.** Two drugs act on the same protein or elimination pathway, such as the CYP3A4 enzyme, and together cause toxicity. In older Ontario residents taking glyburide, those hospitalized for hypoglycemia were 6.6 times as likely to have received co-trimoxazole in the preceding week [7].
3. **Organ and comorbidity cautions.** A drug is unsafe given the patient's diagnoses or impaired kidney or liver function. The 2023 AGS Beers Criteria list drugs best avoided in adults 65 and older, in general or with specific diseases and conditions [8].

Finding these risks means linking facts that live in different places: the medication list, a symptom, a lab flag, a drug's mechanism, and the warnings in its label. Large language models (LLMs) encode substantial clinical knowledge [9], but they also produce fluent content that is not supported by any source [10]. Retrieval-augmented generation (RAG) reduces this by conditioning the model on retrieved documents that also serve as provenance [11]. Which evidence to retrieve for multi-drug safety questions, and how, remains open.

We study this question with a research prototype: an automated medication-risk auditor. It takes a synthetic older-adult patient profile, searches a biomedical knowledge graph (PrimeKG) and a corpus of FDA drug labels (from DailyMed and openFDA), and returns a structured safety report in which every flagged risk cites its graph path and label passage. The prototype is not a clinical tool, and all patients are fictional.

## 2 Background and related work

### 2.1 Graph models of drug interactions

Network methods treat polypharmacy risk as link prediction. Decagon builds a multimodal graph of protein–protein, drug–protein, and drug–drug side-effect edges and predicts the specific side effect a drug pair produces, outperforming baselines by up to 69% [12]. DeepDDI uses drug names and chemical structures to predict 86 DDI types as human-readable sentences, with 92.4% mean accuracy on DrugBank [13]. Both predict whether an interaction exists; neither returns patient-specific evidence a reviewer can check.

PrimeKG is the graph we use. It integrates 20 resources to describe 17,080 diseases with 4,050,249 relationships across ten biological scales, including drug–protein, indication, contraindication, and off-label-use edges [14]. Typed edges make 2-hop bridges such as Drug A → shared protein ← Drug B directly queryable. An edge, however, carries no dose, route, formulation, or population context.

### 2.2 Drug labels as evidence

FDA drug labels hold the text a pharmacist would consult: adverse reactions, drug interactions, precautions, and use in specific populations. openFDA exposes these labels, together with adverse-event and recall data, through public APIs [15]. The National Library of Medicine's DailyMed publishes the underlying Structured Product Labeling (SPL) documents [16]. Labels are authoritative and citable by their SPL set ID, but each describes one product. A label rarely names every drug it may interact with.

### 2.3 Retrieval-augmented generation in medicine

RAG pairs a generator with a retriever over an external corpus, which improves factual accuracy on knowledge-intensive tasks [11]. The MIRAGE benchmark (7,663 questions; 41 combinations of corpora, retrievers, and LLMs) found that medical RAG improves six LLMs' accuracy by up to 18% over chain-of-thought prompting, with results sensitive to the corpus and retriever chosen [17]. Retrieval does not guarantee grounding: across seven LLMs, 50–90% of answers to medical questions were not fully supported by the sources they cited [18].

### 2.4 Graph-augmented retrieval

GraphRAG methods add structure to retrieval. Microsoft's GraphRAG builds an entity graph from documents and summarizes its communities to answer corpus-wide questions [19]. A recent survey organizes the field into graph indexing, graph-guided retrieval, and graph-enhanced generation [20]. HippoRAG combines a knowledge graph with Personalized PageRank and outperforms standard RAG on multi-hop question answering by up to 20% [21]. In biomedicine, KG-RAG retrieves context from the SPOKE knowledge graph, cuts token use by more than 50%, and gave Llama-2 a 71% boost on a hard multiple-choice set [22]. MedGraphRAG links user documents to credible medical sources and controlled vocabularies to produce evidence-based answers [23].

## 3 The gap: neither source is enough alone

Prior work either predicts interactions from graphs without readable evidence [12, 13], or grounds LLMs in text or graphs for general medical question answering [17, 21–23]. To our knowledge, no study tests whether a knowledge graph should _direct_ retrieval over drug-label text when auditing one patient's medication list for cascades, conflicts, and organ cautions. Nor has anyone measured whether doing so reduces unsupported alerts. Each source on its own fails in a predictable way.

| Retrieval mode                                 | What it finds                                                              | What it misses                                                                                                                                   |
| ---------------------------------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Text-only (vector search over drug-label chunks) | Warnings stated in a single drug's label                                   | Indirect links: Drug A's label almost never names Drug B, so a pair joined only through a shared protein or symptom is never retrieved           |
| Graph-only (PrimeKG traversal)                 | 2-hop bridges such as Drug A → protein or symptom ← Drug B                 | Context: route, formulation, dose, and population. Densely connected nodes make many pairs look related, which we expect to inflate false alarms |
| Hybrid (graph-guided text search)              | The bridge from PrimeKG, then the label passages that confirm or reject it | Risks absent from both sources (to be measured)                                                                                                  |

Our preliminary mapping study shows the graph-only failure. In a 20-row PrimeKG sample, 18 drugs, 17 of them corticosteroids, share a drug–protein "carrier" edge to SERPINA6 (corticosteroid-binding globulin). The graph treats all 18 alike. When we matched each drug to an openFDA label, the 14 matched products spanned five routes: six topical, four oral, two nasal, one ophthalmic, and one inhaled; the other four drugs had no match. Route belongs to the product, not the drug: hydrocortisone matched a topical label, although oral hydrocortisone also exists. A PrimeKG drug node therefore cannot tell a skin cream from a tablet with systemic exposure, but the product's label can.

## 4 Our approach and research questions

We propose graph-guided text retrieval. PrimeKG runs first and proposes candidate bridges between a patient's drugs, symptoms, and conditions. The middle node of each path then becomes a targeted query over the adverse-reaction, drug-interaction, and precaution sections of the relevant drug labels.

Consider a fictional 74-year-old patient who takes the ACE inhibitor fosinopril, has stage 3 chronic kidney disease (eGFR 44 mL/min/1.73 m²), and has a serum potassium of 5.3 mmol/L. A path such as fosinopril → hyperkalemia ← stage 3 chronic kidney disease would trigger a search for "hyperkalemia" in the fosinopril labels, whose precautions section addresses it. The graph proposes the link; the label passage confirms that it applies.

The LLM receives the path and the passages and must return strict JSON: a verdict of `supported_risk`, `no_risk`, or `insufficient_evidence`, plus the PrimeKG row (`kg_row`) and the label's SPL set ID (`fda_set_id`) that support it. We evaluate on **[N]** synthetic older-adult patient profiles, each with reference risk labels. The LLM, prompt, and output format stay fixed across three retrieval modes: graph-only, text-only, and hybrid.

**RQ1. Does graph-guided text retrieval detect medication risks more accurately than text-only or graph-only retrieval?** We compare precision, recall, and F1 against the reference labels for each mode.

**RQ2. Does hybrid retrieval reduce false alarms and unsupported claims?** We measure the false-positive rate on drug pairs labeled safe, and the citation support rate: the share of claims whose cited `fda_set_id` passage actually supports them.

We expect hybrid retrieval to raise recall over text-only retrieval, because the graph surfaces indirect links. We also expect it to lower false positives relative to graph-only retrieval, because label text can reject bridges that do not apply to the patient.

## 5 Methodology

### 5.1 Pipeline overview

The prototype has six stages: patient input, entity mapping, knowledge-graph retrieval, label-text retrieval, LLM risk reporting, and evaluation.

**[TODO: Figure 1 — pipeline diagram, adapted from the architecture chart in the repository README.]**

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

**[TODO: final number of profiles, N; the split is described in 5.9.]**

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

We store the graph in Neo4j. An import step converts the mapping outputs into graph records without changing any source identifier. Each entity is a node identified by its source, type, and ID, and labelled by its PrimeKG type, such as drug, disease, or effect/phenotype. Each selected PrimeKG edge becomes a relationship named after its PrimeKG relation, such as `CONTRAINDICATION` or `DRUG_DRUG`, and keeps its original `kg_row`. Candidate labels from both APIs are added as label nodes keyed by SPL set ID, with their sections attached and a link to the drug they were retrieved for. Beyond the selected edges, only accepted patient entities and label drugs are added; the rest of the node catalog is not imported. The import has been validated offline on the current sample. Patient-specific path retrieval is not yet implemented.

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

**Cleaning and deduplication.** Whitespace is normalized, but warning wording, negations, and numbers are kept. Identical sections are merged only within the same drug and section type, keeping every label, API, and version they came from. In the current sample, 355 sections reduce to 184 unique sections.

**Chunking.** Long sections are split with the embedding model's own tokenizer into chunks of at most 180 tokens, counting a drug and section prefix, with 30 tokens of overlap. Splits prefer sentence boundaries. A chunk never spans two sections or two drugs, and every chunk is checked against the token limit so the model never truncates it silently. The current sample yields 1,126 chunks.

**Embedding and search.** Chunks and queries are embedded with the pretrained Sentence Transformers [25] model `all-MiniLM-L6-v2` [26], pinned to a fixed revision, frozen, and run locally on CPU (384 dimensions). We search with a FAISS [27] `IndexFlatIP` index over unit-normalized vectors, which gives exact cosine-similarity search. Drug and section filters are applied before the top-k passages are selected, so a query never returns another drug's label for lack of eligible passages. The default is k = 5 with no score cutoff. Each passage carries its score, chunk ID, drug, section, SPL set ID, and source link. A similarity score measures textual relevance only, not risk probability.

**Label approval.** The index can be built from approved products only, using the label review's `keep` decisions. The current index is a development build over unreviewed candidates. **[TODO: rebuild from the approved label review before the final experiments.]**

**Settings exploration.** These are starting defaults, not tuned values. **[TODO: on development cases only, compare chunk sizes of 128, 180, and 224 tokens, overlap of 0 and 30, and k = 3, 5, and 10, using Recall@k against annotated relevant passages; report the chosen settings.]**

### 5.7 Retrieval modes

All three modes receive the same patient profile and pass their evidence to the same LLM prompt.

- **Graph-only.** PrimeKG paths from 5.5, serialized as text, with no label passages.
- **Text-only.** For each of the patient's medications, a separate focused query is built for each symptom, condition, and lab result, plus one medication-interaction query. Each query is restricted to that medication's labels. Queries use the patient's own wording; lab values are passed as text without being judged abnormal. Free-text clinical notes are excluded, because they can reveal the expected answer. The current three patients produce 69 queries (33, 20, and 16). A medication with no indexed label, currently lepirudin, is reported as having no evidence instead of borrowing another drug's passages.
- **Hybrid.** PrimeKG paths first. The middle node of each path becomes a targeted query, run through the same search function as the text-only mode and restricted to the drugs on that path and to their adverse-reaction, drug-interaction, and precaution sections. The LLM receives the paths and the retrieved passages.

**[TODO: how graph paths are serialized into the prompt; the evidence budget per mode, so that no mode wins simply by passing more text.]**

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

**Data splits.** Development and held-out test cases are separated before any tuning; all settings in 5.6 are chosen on development cases and then frozen. **[TODO: number of cases in each split.]**

**Reference labels.** **[TODO: who writes the expected risks for each patient, the evidence each label must cite, and how disagreements are resolved.]** Reference labels are written before any system is run.

**Retrieval quality.** Relevant label passages are annotated for each case, and text retrieval is scored with Recall@k. **[TODO: annotation procedure.]**

**RQ1 metrics.** Precision, recall, and F1 for each retrieval mode, computed over **[TODO: unit — patient–risk pairs, or patient–drug-pair–risk-type triples]**. **[TODO: whether results are also reported per risk type.]**

**RQ2 metrics.**

- _False-positive rate:_ the share of drug pairs labeled safe that a mode flags as `supported_risk`.
- _Citation support rate:_ the share of claims whose cited `fda_set_id` passage actually supports the claim. **[TODO: who judges support, and whether a second reviewer checks a sample.]**

**Error analysis.** We review missed risks, false alarms, and unsupported citations for each mode.

### 5.10 Reproducibility

Each mapping run writes a manifest with input hashes, settings, output counts, and API failures. Raw API responses are cached with retrieval dates, and a run can be rebuilt offline from a saved label snapshot. The text index records its own manifest: input and review-file hashes, the pinned model revision, chunk settings, library versions, and artifact hashes; a changed input or model forces a rebuild instead of a search against stale files. The current code passes 25 mapping and graph tests and 12 retrieval tests. These check software behavior, not medical correctness. **[TODO: a teammate reproduces the results from a clean setup; record the LLM version, prompt, and retrieval settings for every experiment run.]**

## 6 Results

**[TODO: fill once the three retrieval modes have been run on the held-out patients.]**

### 6.1 RQ1: Risk detection

| Retrieval mode | Precision | Recall | F1 |
| -------------- | --------- | ------ | -- |
| Graph-only     | [TODO]    | [TODO] | [TODO] |
| Text-only      | [TODO]    | [TODO] | [TODO] |
| Hybrid         | [TODO]    | [TODO] | [TODO] |

**[TODO: the same metrics by risk type (prescribing cascade, drug–drug conflict, organ/comorbidity caution), if reported.]**

### 6.2 RQ2: False alarms and citation support

| Retrieval mode | False-positive rate | Citation support rate |
| -------------- | ------------------- | --------------------- |
| Graph-only     | [TODO]              | [TODO]                |
| Text-only      | [TODO]              | [TODO]                |
| Hybrid         | [TODO]              | [TODO]                |

**[TODO: share of `insufficient_evidence` verdicts per mode, and schema-validation failures, if any.]**

### 6.3 Worked example

**[TODO: one patient (e.g., P002) traced through all three modes: the evidence each mode retrieved and the verdict it returned.]**

## 7 Discussion

### 7.1 What the results show

**[TODO: answer RQ1 and RQ2 directly, then explain where each mode succeeded or failed, using examples from the error analysis.]**

### 7.2 Limitations

**[TODO: expand each point into prose.]**

- All patients are fictional and the evaluation set is small (N **[TODO]**); results may not generalize to real records.
- Label candidates are matched by name and reviewed by hand; a wrong product match can supply the wrong evidence.
- DailyMed and openFDA can serve the same SPL label, so the two sources are not independent confirmations.
- PrimeKG is a static snapshot, and its edge coverage varies by drug; a missing edge looks the same as a safe pair to graph-only retrieval.
- Some patient entities have no PrimeKG node (e.g., "dizziness on standing"), and some drugs have no label found (e.g., lepirudin in the current sample).
- The embedding model is a general-purpose semantic-search baseline, not one trained or validated on medical text.
- Reference risk labels were written by the team, not by clinicians.
- The prototype is a research tool, not a clinical decision aid.

### 7.3 Future work

**[TODO]**

## 8 Conclusion

**[TODO: two or three sentences restating the finding and its implication.]**

## References

1. Qato, D. M., Wilder, J., Schumm, L. P., Gillet, V., & Alexander, G. C. (2016). Changes in prescription and over-the-counter medication and dietary supplement use among older adults in the United States, 2005 vs 2011. _JAMA Internal Medicine_, 176(4), 473–482. https://doi.org/10.1001/jamainternmed.2015.8581
2. Maher, R. L., Hanlon, J., & Hajjar, E. R. (2014). Clinical consequences of polypharmacy in elderly. _Expert Opinion on Drug Safety_, 13(1), 57–65. https://doi.org/10.1517/14740338.2013.827660
3. Budnitz, D. S., Lovegrove, M. C., Shehab, N., & Richards, C. L. (2011). Emergency hospitalizations for adverse drug events in older Americans. _New England Journal of Medicine_, 365(21), 2002–2012. https://doi.org/10.1056/NEJMsa1103053
4. Rochon, P. A., & Gurwitz, J. H. (1997). Optimising drug treatment for elderly people: The prescribing cascade. _BMJ_, 315(7115), 1096–1099. https://doi.org/10.1136/bmj.315.7115.1096
5. Rochon, P. A., & Gurwitz, J. H. (2017). The prescribing cascade revisited. _The Lancet_, 389(10081), 1778–1780. https://doi.org/10.1016/S0140-6736(17)31188-1
6. Doherty, A. S., Shahid, F., Moriarty, F., et al. (2022). Prescribing cascades in community-dwelling adults: A systematic review. _Pharmacology Research & Perspectives_, 10(5), e01008. https://doi.org/10.1002/prp2.1008
7. Juurlink, D. N., Mamdani, M., Kopp, A., Laupacis, A., & Redelmeier, D. A. (2003). Drug-drug interactions among elderly patients hospitalized for drug toxicity. _JAMA_, 289(13), 1652–1658. https://doi.org/10.1001/jama.289.13.1652
8. American Geriatrics Society Beers Criteria Update Expert Panel. (2023). American Geriatrics Society 2023 updated AGS Beers Criteria for potentially inappropriate medication use in older adults. _Journal of the American Geriatrics Society_, 71(7), 2052–2081. https://doi.org/10.1111/jgs.18372
9. Singhal, K., Azizi, S., Tu, T., Mahdavi, S. S., et al. (2023). Large language models encode clinical knowledge. _Nature_, 620(7972), 172–180. https://doi.org/10.1038/s41586-023-06291-2
10. Ji, Z., Lee, N., Frieske, R., Yu, T., et al. (2023). Survey of hallucination in natural language generation. _ACM Computing Surveys_, 55(12), 1–38. https://doi.org/10.1145/3571730
11. Lewis, P., Perez, E., Piktus, A., Petroni, F., et al. (2020). Retrieval-augmented generation for knowledge-intensive NLP tasks. _Advances in Neural Information Processing Systems_, 33. https://proceedings.neurips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html (arXiv:2005.11401)
12. Zitnik, M., Agrawal, M., & Leskovec, J. (2018). Modeling polypharmacy side effects with graph convolutional networks. _Bioinformatics_, 34(13), i457–i466. https://doi.org/10.1093/bioinformatics/bty294
13. Ryu, J. Y., Kim, H. U., & Lee, S. Y. (2018). Deep learning improves prediction of drug–drug and drug–food interactions. _Proceedings of the National Academy of Sciences_, 115(18), E4304–E4311. https://doi.org/10.1073/pnas.1803294115
14. Chandak, P., Huang, K., & Zitnik, M. (2023). Building a knowledge graph to enable precision medicine. _Scientific Data_, 10, 67. https://doi.org/10.1038/s41597-023-01960-3
15. Kass-Hout, T. A., Xu, Z., Mohebbi, M., Nelsen, H., et al. (2016). OpenFDA: An innovative platform providing access to a wealth of FDA's publicly available data. _Journal of the American Medical Informatics Association_, 23(3), 596–600. https://doi.org/10.1093/jamia/ocv153
16. U.S. National Library of Medicine. (n.d.). _DailyMed_. Retrieved November 19, 2026, from https://dailymed.nlm.nih.gov/dailymed/
17. Xiong, G., Jin, Q., Lu, Z., & Zhang, A. (2024). Benchmarking retrieval-augmented generation for medicine. In _Findings of the Association for Computational Linguistics: ACL 2024_ (pp. 6233–6251). https://doi.org/10.18653/v1/2024.findings-acl.372
18. Wu, K., Wu, E., Wei, K., Zhang, A., et al. (2025). An automated framework for assessing how well LLMs cite relevant medical references. _Nature Communications_, 16, 3615. https://doi.org/10.1038/s41467-025-58551-6
19. Edge, D., Trinh, H., Cheng, N., Bradley, J., et al. (2024). From local to global: A Graph RAG approach to query-focused summarization. arXiv:2404.16130. https://arxiv.org/abs/2404.16130
20. Peng, B., Zhu, Y., Liu, Y., Bo, X., et al. (2024). Graph retrieval-augmented generation: A survey. arXiv:2408.08921. https://arxiv.org/abs/2408.08921
21. Gutiérrez, B. J., Shu, Y., Gu, Y., Yasunaga, M., & Su, Y. (2024). HippoRAG: Neurobiologically inspired long-term memory for large language models. _Advances in Neural Information Processing Systems_, 37. https://arxiv.org/abs/2405.14831
22. Soman, K., Rose, P. W., Morris, J. H., Akbas, R. E., et al. (2024). Biomedical knowledge graph-optimized prompt generation for large language models. _Bioinformatics_, 40(9), btae560. https://doi.org/10.1093/bioinformatics/btae560
23. Wu, J., Zhu, J., Qi, Y., Chen, J., et al. (2024). Medical Graph RAG: Towards safe medical large language model via graph retrieval-augmented generation. arXiv:2408.04187. https://arxiv.org/abs/2408.04187
24. Chandak, P. (2022). _PrimeKG_ (Version 2.1) [Data set]. Harvard Dataverse. https://doi.org/10.7910/DVN/IXA7BM
25. Reimers, N., & Gurevych, I. (2019). Sentence-BERT: Sentence embeddings using Siamese BERT-networks. In _Proceedings of the 2019 Conference on Empirical Methods in Natural Language Processing and the 9th International Joint Conference on Natural Language Processing (EMNLP-IJCNLP)_ (pp. 3980–3990). https://doi.org/10.18653/v1/D19-1410
26. Wang, W., Wei, F., Dong, L., Bao, H., Yang, N., & Zhou, M. (2020). MiniLM: Deep self-attention distillation for task-agnostic compression of pre-trained transformers. arXiv:2002.10957. https://arxiv.org/abs/2002.10957
27. Johnson, J., Douze, M., & Jégou, H. (2021). Billion-scale similarity search with GPUs. _IEEE Transactions on Big Data_, 7(3), 535–547. https://doi.org/10.1109/TBDATA.2019.2921572
