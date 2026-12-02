# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Validates and imports graph batches between mapping and graph retrieval.
# Output: Prints counts and writes Neo4j nodes, relationships, constraints, and indexes in live mode.
"""Our batched Neo4j import from the shared mapping outputs.

Run: python -m DataMapping.graph.loader --dry-run
Live import is a separate explicit command, never part of mapping or a dry run.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'DataMapping.graph'

from dotenv import dotenv_values

from .build import build_graph_rows, summarize

HERE = Path(__file__).resolve().parent.parent
DEFAULT_KEYS_DIR = HERE / 'neo4jkey'
CONNECTION_KEYS = ('NEO4J_URI', 'NEO4J_USERNAME', 'NEO4J_PASSWORD', 'NEO4J_DATABASE')
logger = logging.getLogger(__name__)

CONSTRAINTS = {'pgr_mapping_key': 'FOR (n:PGRMapping) REQUIRE n.key IS UNIQUE'}
INDEXES = {'pgr_entity_identity': 'FOR (n:Entity) ON (n.source, n.type, n.id)',
           'pgr_entity_name': 'FOR (n:Entity) ON (n.name)',
           'pgr_section_type': 'FOR (n:LabelSection) ON (n.section)'}

NODE_QUERY = '''
UNWIND $rows AS row
MERGE (n:PGRMapping {key: $dataset + ':' + row.key})
SET n:Entity:`%s`, n.dataset = $dataset,
    n.id = row.id, n.name = row.name, n.names = row.names,
    n.type = row.type, n.source = row.source, n.node_index = row.node_index
'''
EDGE_QUERY = '''
UNWIND $rows AS row
MATCH (x:PGRMapping {key: $dataset + ':' + row.x_key})
MATCH (y:PGRMapping {key: $dataset + ':' + row.y_key})
MERGE (x)-[r:`%s` {mapping_key: row.key}]->(y)
SET r.kg_row = row.kg_row, r.relation = row.relation,
    r.display_relation = row.display_relation, r.dataset = $dataset
'''
DRUG_STATUS_QUERY = '''
UNWIND $rows AS row
MATCH (d:PGRMapping {key: $dataset + ':' + row.key})
SET d.lookup_ids = row.lookups, d.label_statuses_json = row.statuses_json,
    d.label_errors_json = row.errors_json
WITH d, row
OPTIONAL MATCH (d)-[old:HAS_LABEL]->(l:PGRMapping)
WHERE l.dataset = $dataset
  AND old.dataset = $dataset AND NOT old.mapping_key IN row.link_keys
DELETE old
'''
LABEL_QUERY = '''
UNWIND $rows AS row
MERGE (l:PGRMapping {key: $dataset + ':' + row.key})
SET l:DrugLabel, l.dataset = $dataset, l.api = row.api, l.set_id = row.set_id,
    l.label_id = row.label_id, l.version = row.version,
    l.effective_time = row.effective_time, l.published_date = row.published_date,
    l.dailymed_url = row.dailymed_url, l.product_names = row.product_names,
    l.title = row.title, l.review_required = row.review_required,
    l.detail_error = row.detail_error, l.application_numbers = row.application_numbers,
    l.rxcuis = row.rxcuis, l.uniis = row.uniis, l.brand_names = row.brand_names,
    l.generic_names = row.generic_names, l.product_types = row.product_types
FOREACH (sec IN row.sections |
    MERGE (s:PGRMapping {key: $dataset + ':' + sec.key})
    SET s:LabelSection, s.dataset = $dataset, s.section = sec.section,
        s.title = sec.title, s.text = sec.text, s.text_sha256 = sec.text_sha256,
        s.set_id = row.set_id, s.api = row.api
    MERGE (l)-[:HAS_SECTION]->(s))
'''
ATTRIBUTE_QUERY = '''
UNWIND $rows AS row
MATCH (l:PGRMapping {key: $dataset + ':' + row.label_key})
MERGE (a:PGRMapping {key: $dataset + ':attribute:%s:' + row.name})
SET a:`%s`, a.dataset = $dataset, a.name = row.name
MERGE (l)-[:`%s`]->(a)
'''
DRUG_LABEL_LINK_QUERY = '''
UNWIND $rows AS row
MATCH (d:PGRMapping {key: $dataset + ':' + row.drug_key})
MATCH (l:PGRMapping {key: $dataset + ':' + row.label_key})
MERGE (d)-[r:HAS_LABEL {mapping_key: row.key}]->(l)
SET r.dataset = $dataset, r.lookup_id = row.lookup_id, r.api = row.api,
    r.match_type = row.match_type, r.total_matches = row.total_matches,
    r.search_query = row.search_query, r.search_truncated = row.search_truncated,
    r.review_required = row.review_required, r.requests_json = row.requests_json
'''
ATTRIBUTES = (
    ('manufacturers', 'Manufacturer', 'MANUFACTURED_BY'),
    ('routes', 'Route', 'HAS_ROUTE'), ('substances', 'Substance', 'CONTAINS_SUBSTANCE'),
    ('pharm_classes', 'PharmClass', 'HAS_PHARM_CLASS'),
    ('mechanisms', 'MechanismOfAction', 'HAS_MECHANISM'),
)


def find_keys_file(explicit=None):
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ValueError('Specified Neo4j keys file does not exist')
        return path
    files = sorted(DEFAULT_KEYS_DIR.glob('*.txt'), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def load_connection(keys_file=None):
    settings = {}
    for path in (keys_file, HERE / '.env'):
        if path and Path(path).is_file():
            settings.update({k: v for k, v in dotenv_values(path).items()
                             if k in CONNECTION_KEYS and v})
    settings.update({k: os.environ[k] for k in CONNECTION_KEYS if os.environ.get(k)})
    missing = [key for key in CONNECTION_KEYS[:3] if not settings.get(key)]
    if missing:
        raise ValueError('Missing Neo4j connection settings: ' + ', '.join(missing))
    return settings


def batches(rows, size):
    if size < 1:
        raise ValueError('Batch size must be positive')
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def run_batched(session, query, rows, batch_size, dataset):
    for batch in batches(rows, batch_size):
        session.execute_write(lambda tx, b=batch: tx.run(query, rows=b, dataset=dataset).consume())


def create_schema(session):
    for name, body in CONSTRAINTS.items():
        session.run(f'CREATE CONSTRAINT {name} IF NOT EXISTS {body}').consume()
    for name, body in INDEXES.items():
        session.run(f'CREATE INDEX {name} IF NOT EXISTS {body}').consume()


def wipe(session, dataset):
    """Explicit --wipe removes only this loader's tagged nodes in this dataset."""
    while True:
        count = session.run('MATCH (n:PGRMapping {dataset: $dataset}) '
            'WITH n LIMIT 1000 DETACH DELETE n RETURN count(*) AS deleted',
            dataset=dataset).single()['deleted']
        if count == 0:
            break


def load_graph(session, graph, batch_size=500, dataset='polypharmacy'):
    for label, rows in graph['nodes_by_label'].items():
        # These tokens come only from the validated conversion helpers.
        if not label.isalnum() or not label[0].isalpha():
            raise ValueError('Invalid node label')
        run_batched(session, NODE_QUERY % label, rows, batch_size, dataset)
    for kind, rows in graph['edges_by_type'].items():
        if not kind.replace('_', '').isalnum() or not kind[0].isalpha():
            raise ValueError('Invalid edge type')
        run_batched(session, EDGE_QUERY % kind, rows, batch_size, dataset)
    run_batched(session, DRUG_STATUS_QUERY, graph['drugs'], batch_size, dataset)
    run_batched(session, LABEL_QUERY, graph['labels'], max(1, batch_size // 10), dataset)
    for field, label, relation in ATTRIBUTES:
        rows = [{'label_key': row['key'], 'name': value} for row in graph['labels']
                for value in row[field]]
        run_batched(session, ATTRIBUTE_QUERY % (label, label, relation), rows, batch_size, dataset)
    run_batched(session, DRUG_LABEL_LINK_QUERY, graph['drug_label_links'], batch_size, dataset)


def database_counts(session, dataset):
    return session.run('MATCH (n:PGRMapping {dataset: $dataset}) '
        'UNWIND labels(n) AS label RETURN label, count(*) AS count ORDER BY label',
        dataset=dataset).data()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-dir', type=Path, default=HERE / 'output')
    parser.add_argument('--keys', type=Path)
    parser.add_argument('--dataset', default='polypharmacy', help='Isolated loader namespace in Neo4j')
    parser.add_argument('--batch-size', type=int, default=500)
    parser.add_argument('--dry-run', action='store_true', help='Validate and count; do not read credentials or connect')
    parser.add_argument('--wipe', action='store_true', help='Delete this dataset\'s tagged nodes before importing')
    parser.add_argument('-v', '--verbose', action='store_true')
    args = parser.parse_args(argv)
    if args.batch_size < 1 or not args.dataset.strip():
        parser.error('Require positive batch-size and nonempty dataset')
    if args.wipe and args.dry_run:
        parser.error('--wipe cannot be combined with --dry-run')
    return args


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    # Never enable driver debug logs when credential files are in use.
    logging.getLogger('neo4j').setLevel(logging.WARNING)
    try:
        graph = build_graph_rows(args.input_dir)
        print(json.dumps({'dataset': args.dataset, 'dry_run': args.dry_run,
                          'counts': summarize(graph)}, indent=2))
        if args.dry_run:
            return 0
        settings = load_connection(find_keys_file(args.keys))
        from neo4j import GraphDatabase
        with GraphDatabase.driver(settings['NEO4J_URI'],
                auth=(settings['NEO4J_USERNAME'], settings['NEO4J_PASSWORD'])) as driver:
            driver.verify_connectivity()
            with driver.session(database=settings.get('NEO4J_DATABASE') or None) as session:
                create_schema(session)
                if args.wipe:
                    wipe(session, args.dataset)
                load_graph(session, graph, args.batch_size, args.dataset)
                print(json.dumps({'database_node_counts': database_counts(session, args.dataset)}, indent=2))
        return 0
    except ImportError:
        logger.error('Install dependencies: python -m pip install -r DataMapping/requirements.txt')
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('Invalid graph input or configuration (%s): %s', type(exc).__name__, exc)
        return 2
    except Exception as exc:
        # Driver/server messages may contain connection details; do not print secrets.
        logger.error('Neo4j import failed (%s); check connectivity, credentials and database access.',
                     type(exc).__name__)
        return 1


if __name__ == '__main__':
    sys.exit(main())
