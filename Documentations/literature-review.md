# Literature Review & Synthesis — Week 1 (Kamya)

**Project:** CS6120 — Polypharmacy GraphRAG Project  
**Week:** 1 (Oct 30 – Nov 5)  
**Owner:** Kamya

---

## 1. Chandak, Huang & Zitnik (2023) — PrimeKG
**Type:** Peer-reviewed (Scientific Data)  
**Full citation:** Chandak, P., Huang, K., & Zitnik, M. (2023). Building a knowledge graph to enable precision medicine. *Scientific Data*, 10, 67. https://doi.org/10.1038/s41597-023-01960-3  
**Role in our project:** Source of structured drug/disease/side-effect relationships (graph arm).

### Methods
- Constructs PrimeKG, a precision-medicine knowledge graph integrating 20 biomedical resources across 10 biological scales.
- ~129,000 nodes and ~4 million relationships; edges are **typed** (e.g., drug–disease, drug–effect, disease–phenotype, indication, contraindication, off-label use).
- Harmonizes identifiers across sources and exposes the graph for downstream ML/analytics.

### Findings
- A multi-scale, multi-source graph supports drug repurposing and disease–gene prioritization.
- Graph structure captures clinically meaningful relationships not available in any single source.

### Limitations
- Static snapshot (no temporal updates).
- Relationship coverage varies by drug/disease.
- Edge semantics are heterogeneous; not all clinically validated.
- No built-in natural-language evidence or citation per edge.

### How we use it
- PrimeKG is our **structured relationship source** for the graph-only and combined GraphRAG arms.
- Used for 2–3-hop cascade paths: `Drug A → side effect/symptom → condition ← Drug B`.
- We load a **selected subgraph** only (per proposal scope).

---

## 2. Lewis et al. (2020) — Retrieval-Augmented Generation (RAG)
**Type:** Peer-reviewed (NeurIPS)  
**Full citation:** Lewis, P., Perez, E., Piktus, A., et al. (2020). Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *Advances in Neural Information Processing Systems (NeurIPS)*, 33. https://proceedings.neurips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e-Abstract.html  
**Role in our project:** Architectural template for the text-only RAG arm.

### Methods
- Couples a parametric seq2seq generator (BART) with a non-parametric dense retriever (DPR) over a Wikipedia index.
- Compares RAG-Sequence vs. RAG-Token variants; retriever and generator trained jointly.

### Findings
- RAG outperforms closed-book generation on knowledge-intensive tasks (open-domain QA, fact verification, Jeopardy QG).
- Produces more specific, diverse, factual outputs; retrieved passages provide a form of provenance.

### Limitations
- Retrieval quality bounds generation quality.
- Model can still hallucinate or misattribute retrieved content.
- Evaluated on general-domain Wikipedia, not biomedical label text.
- No explicit citation-verification mechanism.

### How we use it
- Template for our **text-only RAG arm**: retrieve DailyMed label passages, then LLM synthesis.
- Motivates our **citation-verification step** (since RAG alone does not guarantee grounding).

---

## 3. Xiong et al. (2024) — Benchmarking RAG for Medicine (MIRAGE)
**Type:** Peer-reviewed (Findings of ACL)  
**Full citation:** Xiong, G., Jin, Q., Lu, Z., & Zhang, A. (2024). Benchmarking Retrieval-Augmented Generation for Medicine. *Findings of the Association for Computational Linguistics: ACL 2024*. https://aclanthology.org/2024.findings-acl.372/  
**Role in our project:** Informs evaluation design (citation support, held-out cases, retriever choice).

### Methods
- Introduces MIRAGE, a medical RAG benchmark (~7,600 questions; 5 clinical task types; 7 corpora).
- Evaluates retrieval methods, rerankers, and LLM generators in in-domain and out-of-domain settings.

### Findings
- Medical RAG performance is highly sensitive to retriever choice and corpus.
- General-purpose retrievers can lag domain-specific ones.
- LLMs often fail to ground answers reliably in retrieved evidence; performance degrades out-of-domain.
- Establishes that **evidence grounding/citation support must be measured**, not assumed.

### Limitations
- QA framing, not multi-drug risk detection.
- Limited label-corpus coverage.
- Does not model graph-structured relationships.

### How we use it
- Motivates our **citation-support metric** and **held-out test-set separation**.
- Justifies comparing retrieval/embedding choices rather than assuming one works.

---

## 4. Soman et al. (2024) — KG-Enhanced LLM for Medical Reasoning (KGGPT)
**Type:** Peer-reviewed (NeurIPS D&B)  
**Full citation:** Soman, K., Rose, P. W., Morris, J. H., et al. (2024). Biomedical Knowledge Graph-Enhanced Large Language Model for Medical Reasoning. *NeurIPS 2024 Datasets & Benchmarks Track*.  
**⚠️ VERIFY:** Confirm exact author order, venue, and year against the official publication before final submission.  
**Role in our project:** Supports the combined GraphRAG hypothesis (graph + text complementarity).

### Methods
- Integrates a biomedical knowledge graph with an LLM by converting graph triples into natural-language statements injected into the prompt (KG-enhanced prompting).
- Evaluated on medical reasoning and diagnosis tasks.

### Findings
- KG-augmented LLMs improve reasoning accuracy and reduce unsupported claims vs. text-only prompting.
- Structured and textual evidence are **complementary**.

### Limitations
- Triple-to-text serialization can lose relational context.
- Sensitive to graph coverage and quality.
- Limited evaluation on polypharmacy / multi-drug scenarios.

### How we use it
- Directly supports our **combined GraphRAG arm**: injecting graph paths alongside retrieved label text should yield better-supported risk detection than either alone.
- Informs how we **serialize graph paths into LLM prompts**.

---

## 5. Ryu, Kim & Lee (2018) — Deep Learning for DDI Prediction (Review)
**Type:** Peer-reviewed (PNAS)  
**Full citation:** Ryu, J. Y., Kim, H. U., & Lee, S. Y. (2018). Deep learning improves prediction of drug–drug and drug–food interactions. *Proceedings of the National Academy of Sciences (PNAS)*, 115(18), E4304–E4311.  
**⚠️ VERIFY:** If your group prefers a different fifth paper (e.g., a prescribing-cascade or Beers Criteria paper), swap it here — the synthesis structure still holds.  
**Role in our project:** Justifies graph-traversal templates for interaction/cascade detection and hop-depth choice.

### Methods
- Deep-learning approach (graph/feature-based) predicting drug–drug and drug–food interactions from structured drug data.
- Leverages multi-source drug features and interaction networks.

### Findings
- Graph/network-based models capture multi-hop DDI mechanisms that pairwise co-occurrence methods miss.
- Performance depends heavily on edge-type coverage and negative-sample construction.

### Limitations
- Evaluated on structured DDI databases without written label warnings.
- Limited clinical validation; class imbalance issues.

### How we use it
- Justifies our **Cypher graph-traversal templates** for interactions and cascades.
- Informs our choice of **hop depth (2–3 hops)** and handling of missing/unbalanced edge types.

---

## Cross-Paper Synthesis

| Theme | What the literature shows | Implication for our project |
|---|---|---|
| Structured vs. textual evidence | Graphs capture typed multi-hop relations; text captures nuanced warnings + provenance | Justifies our three-arm comparison (graph-only, text-only, combined) |
| Retrieval quality matters | RAG is sensitive to retriever, embedding model, corpus (Xiong et al.) | Tune and report embedding/retriever choices; use held-out cases |
| Grounding is not automatic | LLMs hallucinate/misattribute even with retrieval (Lewis; Xiong) | Citation-verification step + "insufficient evidence" option are necessary |
| Complementarity | KG-enhanced LLMs improve reasoning vs. text-only (Soman et al.) | Core hypothesis for combined GraphRAG |
| DDI/cascade structure | Multi-hop graph models outperform pairwise methods (Ryu et al.) | Informs Cypher templates and 2–3-hop path design |

### Key takeaways for our research questions
- **RQ1 (does combined detect more correct risks?):** Supported by complementarity evidence (Soman et al.).
- **RQ2 (fewer unsupported alerts + better citations?):** Grounding is not automatic (Lewis; Xiong) → combined arm must be evaluated on citation support.
- **RQ3 (which risk types benefit most?):** Graph structure suited to cascades/interactions (Ryu et al.); text suited to label warnings.
- **RQ4 (graph depth / # passages):** Informed by Ryu et al. (multi-hop) and Xiong et al. (retriever sensitivity).
- **RQ5 (symptom/brand vs generic handling):** Entity-normalization risk flagged across all sources; must be handled in ingestion.

---

## Open Items before final submission
- [ ] Verify exact citation details for Paper 4 (Soman et al.) and Paper 5 (Ryu et al.).
- [ ] Confirm GitHub repo URL (current shared link returns 404).
- [ ] Confirm with Syaheila that `Documentations/` is the agreed location.
