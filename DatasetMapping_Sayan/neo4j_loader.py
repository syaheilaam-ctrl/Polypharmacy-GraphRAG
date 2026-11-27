"""
Load the PrimeKG + openFDA output CSV into a Neo4j knowledge graph.

Standalone script: it only reads the CSV that main.py writes, and main.py doesn't use it.

Graph model

PrimeKG part (one node per x_/y_ end of an edge, one relationship per kg.csv row):

    (:Entity:Drug {node_index, id, name, type, source, fda_status, fda_error})
        -[:DRUG_PROTEIN {kg_row, relation, display_relation}]->
    (:Entity:GeneProtein {node_index, id, name, type, source})

    Every PrimeKG node gets :Entity plus a label made from its x_type/y_type
    (drug -> :Drug, gene/protein -> :GeneProtein, disease -> :Disease, ...).
    The relationship type comes from the `relation` column
    (drug_protein -> DRUG_PROTEIN, off-label use -> OFF_LABEL_USE, ...).

openFDA part (only for drugs whose label was found):

    (:Drug)-[:HAS_FDA_LABEL {match_type, total_matches, search_query}]->(:DrugLabel {set_id, ...})
    (:DrugLabel)-[:MANUFACTURED_BY]->(:Manufacturer {name})
    (:DrugLabel)-[:HAS_ROUTE]->(:Route {name})
    (:DrugLabel)-[:CONTAINS_SUBSTANCE]->(:Substance {name})
    (:DrugLabel)-[:HAS_PHARM_CLASS]->(:PharmClass {name})                 # fda_pharm_class_epc
    (:DrugLabel)-[:HAS_MECHANISM]->(:MechanismOfAction {name})            # fda_pharm_class_moa
    (:DrugLabel)-[:HAS_SECTION]->(:LabelSection {id, section, title, text})  # warnings, dosage, ...

Re-running is safe: everything is MERGEd on a key, so rows are updated, not duplicated.

Usage:
    python neo4j_loader.py                       # load output/primekg_fda_labels.csv
    python neo4j_loader.py --csv output/other.csv
    python neo4j_loader.py --dry-run             # parse the CSV and show counts, no database
    python neo4j_loader.py --wipe                # delete this script's nodes first, then load

Connection details are read from the newest .txt file in neo4jkey/ (the file Neo4j Aura
gives you), or from --keys. NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD / NEO4J_DATABASE
environment variables override the file.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import dotenv_values

PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CSV = PROJECT_DIR / "output" / "primekg_fda_labels.csv"
DEFAULT_KEYS_DIR = PROJECT_DIR / "neo4jkey"
CONNECTION_KEYS = ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE")


LABEL_META_COLUMNS = frozenset({
    "fda_status", "fda_match_type", "fda_total_matches", "fda_search_query", "fda_error",
    "fda_label_id", "fda_set_id", "fda_version", "fda_effective_time", "fda_dailymed_url",
    "fda_brand_name", "fda_generic_name", "fda_substance_name", "fda_manufacturer_name",
    "fda_product_type", "fda_route", "fda_application_number", "fda_rxcui", "fda_unii",
    "fda_pharm_class_epc", "fda_pharm_class_moa",
})
REQUIRED_COLUMNS = (
    "kg_row", "relation", "display_relation",
    "x_index", "x_id", "x_type", "x_name", "x_source",
    "y_index", "y_id", "y_type", "y_name", "y_source",
    "drug_side", "drug_name", "fda_status", "fda_set_id",
)


OWNED_LABELS = (
    "Entity", "DrugLabel", "LabelSection", "Manufacturer", "Route",
    "Substance", "PharmClass", "MechanismOfAction",
)
CONSTRAINTS = {
    "entity_node_index": "FOR (n:Entity) REQUIRE n.node_index IS UNIQUE",
    "druglabel_set_id": "FOR (n:DrugLabel) REQUIRE n.set_id IS UNIQUE",
    "labelsection_id": "FOR (n:LabelSection) REQUIRE n.id IS UNIQUE",
    "manufacturer_name": "FOR (n:Manufacturer) REQUIRE n.name IS UNIQUE",
    "route_name": "FOR (n:Route) REQUIRE n.name IS UNIQUE",
    "substance_name": "FOR (n:Substance) REQUIRE n.name IS UNIQUE",
    "pharmclass_name": "FOR (n:PharmClass) REQUIRE n.name IS UNIQUE",
    "moa_name": "FOR (n:MechanismOfAction) REQUIRE n.name IS UNIQUE",
}
INDEXES = {
    "entity_name": "FOR (n:Entity) ON (n.name)",
    "entity_id": "FOR (n:Entity) ON (n.id)",
    "labelsection_section": "FOR (n:LabelSection) ON (n.section)",
}

logger = logging.getLogger("neo4j_loader")



def blank_to_none(value: str) -> str | None:
    value = value.strip()
    return value or None


def to_int(value: str) -> int | None:
    value = value.strip()
    return int(value) if value else None


def split_list(value: str) -> list[str]:
    """'A; B; A' -> ['A', 'B'] (openFDA joins multi-value fields with '; ')."""
    seen: dict[str, None] = {}
    for part in value.split(";"):
        if part := part.strip():
            seen.setdefault(part)
    return list(seen)


def strip_class_suffix(name: str) -> str:
    """'Corticosteroid [EPC]' -> 'Corticosteroid'."""
    return re.sub(r"\s*\[[^\]]+\]\s*$", "", name).strip()


def node_label(node_type: str) -> str:
    
    # PrimeKG type -> Neo4j label: 'gene/protein' -> 'GeneProtein', 'drug' -> 'Drug'.

    label = "".join(word.capitalize() for word in re.split(r"[^A-Za-z0-9]+", node_type) if word)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", label):
        raise ValueError(f"Can't make a node label from type {node_type!r}")
    return label


def relationship_type(relation: str) -> str:
    
    # PrimeKG relation -> Neo4j relationship type: 'off-label use' -> 'OFF_LABEL_USE'

    rel_type = re.sub(r"[^A-Za-z0-9]+", "_", relation).strip("_").upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", rel_type):
        raise ValueError(f"Can't make a relationship type from relation {relation!r}")
    return rel_type


def read_csv(path: Path) -> pd.DataFrame:
    path = path.expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"CSV not found: {path}")
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path.name} doesn't look like main.py output (missing: {', '.join(missing)})")
    return df


def build_graph_rows(df: pd.DataFrame) -> dict[str, Any]:
    
    # Turn CSV rows into de-duplicated node/relationship rows, grouped for batching.

    section_columns = [c for c in df.columns if c.startswith("fda_") and c not in LABEL_META_COLUMNS]

    nodes_by_label: dict[str, dict[int, dict]] = defaultdict(dict)
    edges_by_type: dict[str, dict[int, dict]] = defaultdict(dict)
    drugs: dict[int, dict] = {}
    labels: dict[str, dict] = {}
    drug_label_links: dict[tuple[int, str], dict] = {}

    for rec in df.to_dict("records"):
        
        for side in ("x", "y"):
            index = to_int(rec[f"{side}_index"])
            if index is None:
                continue
            nodes_by_label[node_label(rec[f"{side}_type"])][index] = {
                "node_index": index,
                "id": blank_to_none(rec[f"{side}_id"]),
                "name": blank_to_none(rec[f"{side}_name"]),
                "type": blank_to_none(rec[f"{side}_type"]),
                "source": blank_to_none(rec[f"{side}_source"]),
            }

        
        kg_row, x_index, y_index = to_int(rec["kg_row"]), to_int(rec["x_index"]), to_int(rec["y_index"])
        if None not in (kg_row, x_index, y_index):
            edges_by_type[relationship_type(rec["relation"])][kg_row] = {
                "kg_row": kg_row,
                "x_index": x_index,
                "y_index": y_index,
                "relation": rec["relation"],
                "display_relation": blank_to_none(rec["display_relation"]),
            }

        side = rec["drug_side"].strip()
        if side not in ("x", "y"):
            continue

        drug_index = to_int(rec[f"{side}_index"])
        drugs[drug_index] = {
            "node_index": drug_index,
            "status": blank_to_none(rec["fda_status"]),
            "error": blank_to_none(rec.get("fda_error", "")),
        }

        set_id = blank_to_none(rec["fda_set_id"])
        if set_id is None:
            continue
        drug_label_links[(drug_index, set_id)] = {
            "node_index": drug_index,
            "set_id": set_id,
            "match_type": blank_to_none(rec.get("fda_match_type", "")),
            "total_matches": to_int(rec.get("fda_total_matches", "")),
            "search_query": blank_to_none(rec.get("fda_search_query", "")),
        }
        if set_id in labels:
            continue
        labels[set_id] = {
            "set_id": set_id,
            "label_id": blank_to_none(rec.get("fda_label_id", "")),
            "version": to_int(rec.get("fda_version", "")),
            "effective_time": blank_to_none(rec.get("fda_effective_time", "")),
            "dailymed_url": blank_to_none(rec.get("fda_dailymed_url", "")),
            "brand_name": blank_to_none(rec.get("fda_brand_name", "")),
            "generic_name": blank_to_none(rec.get("fda_generic_name", "")),
            "product_type": blank_to_none(rec.get("fda_product_type", "")),
            "application_numbers": split_list(rec.get("fda_application_number", "")),
            "rxcuis": split_list(rec.get("fda_rxcui", "")),
            "uniis": split_list(rec.get("fda_unii", "")),
            "manufacturers": split_list(rec.get("fda_manufacturer_name", "")),
            "routes": split_list(rec.get("fda_route", "")),
            "substances": split_list(rec.get("fda_substance_name", "")),
            "pharm_classes": [strip_class_suffix(c) for c in split_list(rec.get("fda_pharm_class_epc", ""))],
            "mechanisms": [strip_class_suffix(c) for c in split_list(rec.get("fda_pharm_class_moa", ""))],
            "sections": [
                {
                    "id": f"{set_id}:{column.removeprefix('fda_')}",
                    "section": column.removeprefix("fda_"),
                    "title": column.removeprefix("fda_").replace("_", " ").capitalize(),
                    "text": rec[column].strip(),
                }
                for column in section_columns
                if rec[column].strip()
            ],
        }

    return {
        "nodes_by_label": {label: list(rows.values()) for label, rows in nodes_by_label.items()},
        "edges_by_type": {rel: list(rows.values()) for rel, rows in edges_by_type.items()},
        "drugs": list(drugs.values()),
        "labels": list(labels.values()),
        "drug_label_links": list(drug_label_links.values()),
    }


def summarize(graph: dict[str, Any]) -> list[str]:
    lines = []
    for label, rows in sorted(graph["nodes_by_label"].items()):
        lines.append(f"  :{label} nodes: {len(rows):,}")
    for rel, rows in sorted(graph["edges_by_type"].items()):
        lines.append(f"  :{rel} relationships: {len(rows):,}")
    labels = graph["labels"]
    lines.append(f"  :DrugLabel nodes: {len(labels):,} (linked from {len(graph['drug_label_links']):,} drugs)")
    for key, name in [("manufacturers", "Manufacturer"), ("routes", "Route"), ("substances", "Substance"),
                      ("pharm_classes", "PharmClass"), ("mechanisms", "MechanismOfAction")]:
        distinct = {value for label in labels for value in label[key]}
        lines.append(f"  :{name} nodes: {len(distinct):,}")
    sections = Counter(s["section"] for label in labels for s in label["sections"])
    lines.append(f"  :LabelSection nodes: {sum(sections.values()):,}")
    return lines




def find_keys_file(explicit: Path | None) -> Path | None:
    if explicit is not None:
        if not explicit.expanduser().is_file():
            raise FileNotFoundError(f"Neo4j keys file not found: {explicit}")
        return explicit.expanduser()
    candidates = sorted(DEFAULT_KEYS_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if len(candidates) > 1:
        logger.info("Several key files in %s; using the newest, %s", DEFAULT_KEYS_DIR.name, candidates[0].name)
    return candidates[0] if candidates else None


def load_connection(keys_file: Path | None) -> dict[str, str]:
    settings = {k: v for k, v in (dotenv_values(keys_file) if keys_file else {}).items() if v}
    settings |= {k: os.environ[k] for k in CONNECTION_KEYS if os.environ.get(k)}
    missing = [k for k in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD") if not settings.get(k)]
    if missing:
        where = keys_file or f"{DEFAULT_KEYS_DIR}/*.txt"
        raise ValueError(f"Missing {', '.join(missing)} (looked in {where} and environment variables)")
    return settings


def batches(rows: list[dict], size: int) -> Iterator[list[dict]]:
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def run_batched(session, query: str, rows: list[dict], batch_size: int, what: str) -> None:
    for number, batch in enumerate(batches(rows, batch_size), start=1):
        session.execute_write(lambda tx, b=batch: tx.run(query, rows=b).consume())
        logger.debug("%s: batch %d (%d rows)", what, number, len(batch))
    logger.info("Loaded %s: %d", what, len(rows))


def create_schema(session) -> None:
    for name, body in CONSTRAINTS.items():
        session.run(f"CREATE CONSTRAINT {name} IF NOT EXISTS {body}").consume()
    for name, body in INDEXES.items():
        session.run(f"CREATE INDEX {name} IF NOT EXISTS {body}").consume()
    logger.info("Constraints and indexes are in place.")


def wipe(session) -> None:
    """Delete every node this script creates (and their relationships), in small batches."""
    where = " OR ".join(f"n:{label}" for label in OWNED_LABELS)
    total = 0
    while True:
        deleted = session.run(
            f"MATCH (n) WHERE {where} WITH n LIMIT 5000 DETACH DELETE n RETURN count(*) AS deleted"
        ).single()["deleted"]
        total += deleted
        if deleted == 0:
            break
    logger.info("Wiped %d existing nodes.", total)


NODE_QUERY = """
UNWIND $rows AS row
MERGE (n:Entity {node_index: row.node_index})
SET n:`%s`, n.id = row.id, n.name = row.name, n.type = row.type, n.source = row.source
"""

EDGE_QUERY = """
UNWIND $rows AS row
MATCH (x:Entity {node_index: row.x_index})
MATCH (y:Entity {node_index: row.y_index})
MERGE (x)-[r:`%s` {kg_row: row.kg_row}]->(y)
SET r.relation = row.relation, r.display_relation = row.display_relation
"""

# Also drops the drug's old label link, so a re-run with a different match doesn't leave it behind.

DRUG_STATUS_QUERY = """
UNWIND $rows AS row
MATCH (d:Entity {node_index: row.node_index})
SET d.fda_status = row.status, d.fda_error = row.error
WITH d
OPTIONAL MATCH (d)-[old:HAS_FDA_LABEL]->()
DELETE old
"""

# Clear a label's attribute links and sections before re-adding them, so removed values go away.

CLEAR_LABEL_QUERY = """
UNWIND $rows AS row
MATCH (l:DrugLabel {set_id: row.set_id})
OPTIONAL MATCH (l)-[old:MANUFACTURED_BY|HAS_ROUTE|CONTAINS_SUBSTANCE|HAS_PHARM_CLASS|HAS_MECHANISM]->()
DELETE old
WITH DISTINCT l
OPTIONAL MATCH (l)-[:HAS_SECTION]->(s:LabelSection)
DETACH DELETE s
"""

LABEL_QUERY = """
UNWIND $rows AS row
MERGE (l:DrugLabel {set_id: row.set_id})
SET l.label_id = row.label_id,
    l.version = row.version,
    l.effective_time = CASE WHEN row.effective_time IS NULL THEN null ELSE date(row.effective_time) END,
    l.dailymed_url = row.dailymed_url,
    l.brand_name = row.brand_name,
    l.generic_name = row.generic_name,
    l.product_type = row.product_type,
    l.application_numbers = row.application_numbers,
    l.rxcuis = row.rxcuis,
    l.uniis = row.uniis
FOREACH (name IN row.manufacturers |
    MERGE (m:Manufacturer {name: name}) MERGE (l)-[:MANUFACTURED_BY]->(m))
FOREACH (name IN row.routes |
    MERGE (r:Route {name: name}) MERGE (l)-[:HAS_ROUTE]->(r))
FOREACH (name IN row.substances |
    MERGE (s:Substance {name: name}) MERGE (l)-[:CONTAINS_SUBSTANCE]->(s))
FOREACH (name IN row.pharm_classes |
    MERGE (p:PharmClass {name: name}) MERGE (l)-[:HAS_PHARM_CLASS]->(p))
FOREACH (name IN row.mechanisms |
    MERGE (m:MechanismOfAction {name: name}) MERGE (l)-[:HAS_MECHANISM]->(m))
FOREACH (sec IN row.sections |
    MERGE (s:LabelSection {id: sec.id})
    SET s.section = sec.section, s.title = sec.title, s.text = sec.text, s.set_id = row.set_id
    MERGE (l)-[:HAS_SECTION]->(s))
"""

DRUG_LABEL_LINK_QUERY = """
UNWIND $rows AS row
MATCH (d:Entity {node_index: row.node_index})
MATCH (l:DrugLabel {set_id: row.set_id})
MERGE (d)-[r:HAS_FDA_LABEL]->(l)
SET r.match_type = row.match_type, r.total_matches = row.total_matches, r.search_query = row.search_query
"""


def load_graph(session, graph: dict[str, Any], batch_size: int) -> None:

    for label, rows in graph["nodes_by_label"].items():
        run_batched(session, NODE_QUERY % label, rows, batch_size, f":{label} nodes")
    for rel, rows in graph["edges_by_type"].items():
        run_batched(session, EDGE_QUERY % rel, rows, batch_size, f":{rel} relationships")
    run_batched(session, DRUG_STATUS_QUERY, graph["drugs"], batch_size, "drug FDA statuses")
    
    

    label_batch = max(1, batch_size // 10)
    run_batched(session, CLEAR_LABEL_QUERY, graph["labels"], label_batch, "labels cleared for refresh")
    run_batched(session, LABEL_QUERY, graph["labels"], label_batch, ":DrugLabel nodes with sections")
    run_batched(session, DRUG_LABEL_LINK_QUERY, graph["drug_label_links"], batch_size, ":HAS_FDA_LABEL links")


def database_counts(session) -> Iterable[str]:
    for record in session.run(
        "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS count ORDER BY label"
    ):
        yield f"  :{record['label']} {record['count']:,}"
    for record in session.run(
        "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS count ORDER BY type"
    ):
        yield f"  -[:{record['type']}]-> {record['count']:,}"




def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load main.py's PrimeKG + openFDA CSV into Neo4j.")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV,
                        help="CSV written by main.py (default: output/primekg_fda_labels.csv)")
    parser.add_argument("--keys", type=Path, default=None,
                        help="Neo4j connection file (default: newest .txt in neo4jkey/)")
    parser.add_argument("--batch-size", type=int, default=500,
                        help="rows per write transaction (default: 500)")
    parser.add_argument("--wipe", action="store_true",
                        help="delete the nodes this script creates before loading (other data is kept)")
    parser.add_argument("--dry-run", action="store_true",
                        help="read the CSV and show what would be loaded, without connecting")
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug logging")

    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("neo4j").setLevel(logging.WARNING)

    try:
        df = read_csv(args.csv)
        graph = build_graph_rows(df)
    except (OSError, ValueError) as exc:
        logger.error("Couldn't read %s: %s", args.csv, exc)
        return 2
    logger.info("Read %d CSV rows from %s. To load:\n%s", len(df), args.csv, "\n".join(summarize(graph)))
    if args.dry_run:
        return 0

    try:
        settings = load_connection(find_keys_file(args.keys))
    except (OSError, ValueError) as exc:
        logger.error("%s", exc)
        return 2

    try:
        from neo4j import GraphDatabase
        from neo4j.exceptions import Neo4jError, ServiceUnavailable, AuthError
    except ImportError:
        logger.error("The neo4j package isn't installed. Run: pip install -r requirements.txt")
        return 2

    uri, database = settings["NEO4J_URI"], settings.get("NEO4J_DATABASE") or None
    try:
        with GraphDatabase.driver(uri, auth=(settings["NEO4J_USERNAME"], settings["NEO4J_PASSWORD"])) as driver:
            driver.verify_connectivity()
            logger.info("Connected to %s (database: %s)", uri, database or "default")
            with driver.session(database=database) as session:
                create_schema(session)
                if args.wipe:
                    wipe(session)
                load_graph(session, graph, args.batch_size)
                logger.info("Done. The database now has:\n%s", "\n".join(database_counts(session)))
    except AuthError as exc:
        logger.error("Neo4j rejected the username/password: %s", exc.message)
        return 1
    except ServiceUnavailable as exc:
        logger.error("Can't reach Neo4j at %s (a new Aura instance can take a few minutes): %s", uri, exc)
        return 1
    except Neo4jError as exc:
        logger.error("Neo4j error: %s", exc.message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
