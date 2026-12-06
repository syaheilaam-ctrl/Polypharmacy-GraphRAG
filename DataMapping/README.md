# DataMapping

DataMapping converts dummy patient records and PrimeKG data into the artifacts used by GraphRetrieval and LLMReport.

## Entry points

The component exposes three top-level Python entry points:

- `main.py` maps patient entities and collects label sections.
- `neo4j_loader.py` imports the prepared graph data into Neo4j.
- `download_primekg.py` downloads and verifies the full PrimeKG file.

The `graph/` and `mapping/` folders contain implementation modules imported by GraphRetrieval and LLMReport. They remain in place because those components use their module paths directly.

## Folders

- `input/` — aliases and small sample inputs.
- `output/` — generated mapping and label artifacts.
- `neo4jkey/` — local Neo4j credential files; never commit secrets.
- `graph/`, `mapping/` — shared implementation modules.
- `tests/` — DataMapping handoff tests.

The full PrimeKG download belongs in `DataMapping/primeKGDataset/`, because it is shared by the project rather than being a DataMapping output.

