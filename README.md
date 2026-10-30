# Polypharmacy-GraphRAG
Polypharmacy risk detection using knowledge graphs, drug labels, and LLMs.

## 1. Project Overview

This project explores how AI can help identify possible medication risks in older adults who take multiple medications.

Taking several medications can sometimes lead to drug interactions or prescribing cascades, where a side effect from one medication is mistaken for a new medical condition and treated with another medication.

We aim to build a small research prototype using **GraphRAG (Graph Retrieval-Augmented Generation)** to identify possible risks and provide explanations supported by medical evidence.

Our main research question is:

**Does combining knowledge graph relationships and drug-label information help identify medication risks more accurately than using either source alone?**

## 2. How Our System Works

Our proposed workflow:

1. **Patient Input:** Read fictional patient information, including medications, symptoms, medical conditions, and relevant lab results.
2. **Data Mapping:** Match medication and symptom names to identifiers used in biomedical datasets.
3. **Knowledge Graph:** Retrieve relationships between medications, diseases, and symptoms using PrimeKG.
4. **Text Retrieval:** Search relevant drug-label information from DailyMed using embeddings and vector search.
5. **LLM Analysis:** Use a language model to analyze retrieved evidence and generate a structured risk report.
6. **Evaluation:** Compare the results of graph-only, text-only, and combined GraphRAG approaches.

We will use fictional patient cases for development and evaluation. This is a research prototype, not a clinical decision-making tool.

## 3. Datasets and Technologies

### Data Sources
- **[PrimeKG](https://github.com/mims-harvard/PrimeKG):** Biomedical relationships between drugs, diseases, symptoms, and other entities.
- **[DailyMed](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm):** Drug labels, warnings, and adverse reactions.
- **[openFDA](https://open.fda.gov/apis/drug/label/):** API access to drug-label information.

### Planned Technologies
- Python and pandas for data processing
- NetworkX or Neo4j for knowledge graphs
- Sentence Transformers for text embeddings
- FAISS or another vector database for text retrieval
- OpenAI, Claude, or another available LLM for report generation
- scikit-learn for evaluation metrics

The tools may change as we explore the datasets and confirm what works best for the project.

## 4. Project Timeline

| Week | Dates | Main Goal |
|---|---|---|
| 1 | Oct 30 – Nov 5 | Set up repository, explore datasets, and prepare sample patient input |
| 2 | Nov 6 – 12 | Build and test a small biomedical knowledge graph |
| 3 | Nov 13 – 19 | Prepare drug-label text and implement vector retrieval |
| 4 | Nov 20 – 26 | Integrate retrieval components and generate LLM reports |
| 5 | Nov 27 – Dec 3 | Evaluate results and compare the three approaches |
| 6 | Dec 4 – 8 | Finalize the research paper, code, documentation, and submission |

## 5. GitHub Collaboration

To keep our work organized and avoid conflicts, we'll follow a simple Git workflow.

1. Use `main` as our stable branch.
2. Create a feature branch when starting a new task, such as `feature/drug-mapping`.
3. Commit and push changes to the feature branch.
4. Open a Pull Request (PR) when changes are ready.
5. Have another team member review the PR before merging into `main`.

## 6. Project Deliverables

By the final submission, we aim to have:

- A working Python research prototype
- A small biomedical knowledge graph
- Searchable drug-label passages
- Graph-only, text-only, and combined GraphRAG approaches
- Evaluation using fictional patient cases
- Comparison of precision, recall, F1-score, and evidence support
- A write up research paper 
- A technical one-pager
- Documentation explaining how to run the project
