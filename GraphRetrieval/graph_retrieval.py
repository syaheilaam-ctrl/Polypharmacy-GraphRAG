# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Expands PrimeKG around mapped patients in Neo4j; the graph-only retrieval arm.
# Output: GraphRetrieval/output/graph_all_patients.json (cited graph facts with kg.csv provenance).
"""Patient-scoped PrimeKG evidence from Neo4j: the graph-only retrieval arm.

The graph from DataMapping.neo4j_loader holds only the 3 sample PrimeKG edges,
too few to query. `expand` adds the PrimeKG relationships around the patients'
mapped entities from the full kg.csv. `patient` runs fixed Cypher templates for
each patient and writes evidence records with citation handles (G1, G2, ...) and
kg.csv row provenance.

What `expand` imports (rows whose left side is a patient entity; no label API
lookups):
  - side effects, indications, contraindications, off-label uses and protein
    links of every patient drug
  - interactions between two patient drugs
  - phenotype and disease hierarchy edges next to patient symptoms and conditions
  - disease features (disease_phenotype_positive) that link those diseases to the
    side effects and symptoms above, for the cascade and alternative-explanation
    templates
New nodes get the same identity (source + type + ID) and keys as the graph
loader's, so they join the existing Drug nodes, their labels and their chunks.

Query templates (keyed on source + ID, never on a bare ID or a name):
  drug_interaction     DRUG_DRUG edge between two of the patient's drugs
  drug_condition       contraindication, indication or off-label edge from a
                       patient drug to a patient condition, exact or one
                       DISEASE_DISEASE hop away
  side_effect          DRUG_EFFECT edge from a patient drug to a patient symptom
                       (or phenotype-type condition), exact or one
                       PHENOTYPE_PHENOTYPE hop away
  prescribing_cascade  side effects of patient drug A are features of a patient
                       condition that another patient drug B is used for
  condition_explains   a patient condition lists a patient symptom as a feature,
                       an alternative explanation to a side effect
  shared_protein       two patient drugs act on the same protein

A hierarchy hop is weaker than an exact match: PrimeKG labels those edges
"parent-child" in both directions, so a hop only means "related". A hop is
reported only when no exact edge links the same entities. Graph edges are
evidence candidates, not risk verdicts. PrimeKG side effects come from SIDER,
which was mined from drug labels, so a side effect in both the graph and a label
is not two independent confirmations.

Run from the repository root after `python -m DataMapping.neo4j_loader`:

    python -m GraphRetrieval.graph_retrieval expand --dry-run
    python -m GraphRetrieval.graph_retrieval expand
    python -m GraphRetrieval.graph_retrieval patient --output GraphRetrieval/output/graph_all_patients.json

Needs DataMapping/requirements.txt (neo4j, python-dotenv) and the full kg.csv
(--kg, or the PRIMEKG_CSV environment variable).
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import sys

if __package__ in (None, ''):
    # Direct execution: make the repository root importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from DataMapping.graph.build import key_for, node_label, relationship_type

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MAPPING_DIR = ROOT / 'DataMapping' / 'output'
DEFAULT_PATIENTS = DEFAULT_MAPPING_DIR / 'mapped_patients'
DEFAULT_KG = ROOT / 'DatasetMapping_Sayan' / 'primeKGDataset' / 'kg.csv'
KG_COLUMNS = ('relation', 'display_relation', 'x_index', 'x_id', 'x_type', 'x_name', 'x_source',
              'y_index', 'y_id', 'y_type', 'y_name', 'y_source')
DRUG_RELATIONS = frozenset({'drug_effect', 'indication', 'contraindication', 'off-label use',
                            'drug_protein'})
USE_RELATIONS = frozenset({'indication', 'off-label use'})
TEMPLATES = ('drug_interaction', 'drug_condition', 'side_effect', 'prescribing_cascade',
             'condition_explains', 'shared_protein')
USE_WORDS = {'CONTRAINDICATION': 'contraindicated in', 'INDICATION': 'indicated for',
             'OFF_LABEL_USE': 'used off-label for'}
PATIENT_FIELDS = (('medications', 'medication', 'drug_name'), ('symptoms', 'symptom', 'name'),
                  ('conditions', 'condition', 'name'))
NOTE = ('Graph relationships are evidence candidates from PrimeKG, not risk verdicts. '
        'Hierarchy hops are weaker than exact matches.')
logger = logging.getLogger(__name__)

DATASET_NODES = 'MATCH (n:PGRMapping {dataset: $dataset}) RETURN count(n) AS nodes'
NODE_WRITE = '''
UNWIND $rows AS row
MERGE (n:PGRMapping {key: $dataset + ':' + row.key})
ON CREATE SET n.id = row.id, n.name = row.name, n.names = [row.name], n.type = row.type,
              n.source = row.source, n.node_index = row.node_index
SET n:Entity:%(label)s, n.dataset = $dataset
'''
EDGE_WRITE = '''
UNWIND $rows AS row
MATCH (x:PGRMapping {key: $dataset + ':' + row.x_key})
MATCH (y:PGRMapping {key: $dataset + ':' + row.y_key})
MERGE (x)-[r:%(type)s {mapping_key: row.key}]->(y)
SET r.kg_row = row.kg_row, r.relation = row.relation, r.display_relation = row.display_relation,
    r.dataset = $dataset, r.kg_file = $kg_file, r.expansion = true
'''
DELETE_STALE_EDGES = '''
MATCH (:PGRMapping {dataset: $dataset})-[r]->(:PGRMapping {dataset: $dataset})
WHERE r.expansion = true AND NOT r.mapping_key IN $keys
WITH r LIMIT 1000
DELETE r
RETURN count(*) AS deleted
'''
COUNT_EXPANSION = '''
MATCH (:PGRMapping {dataset: $dataset})-[r]->(:PGRMapping {dataset: $dataset})
WHERE r.expansion = true
RETURN count(r) AS edges
'''
SET_EXPANSION = '''
MERGE (g:PGRMapping {key: $dataset + ':graph_expansion'})
SET g:GraphExpansion, g.dataset = $dataset, g += $props
'''
EXPANSION_INFO = '''
MATCH (g:GraphExpansion:PGRMapping {dataset: $dataset})
RETURN g.status AS status, g.kg_file AS kg_file, g.kg_sha256 AS kg_sha256,
       g.edges AS edges, g.nodes AS nodes, g.loaded_utc AS loaded_utc
'''

DRUG_INTERACTION = '''
MATCH (a:Drug:PGRMapping {dataset: $dataset})-[r:DRUG_DRUG]-(b:Drug:PGRMapping {dataset: $dataset})
WHERE [a.source, a.id] IN $drug_keys AND [b.source, b.id] IN $drug_keys AND a.key < b.key
RETURN a.source AS a_source, a.id AS a_id, a.name AS a_name,
       b.source AS b_source, b.id AS b_id, b.name AS b_name,
       collect(DISTINCT r.display_relation) AS relations,
       collect(DISTINCT {kg_file: r.kg_file, kg_row: r.kg_row}) AS edges
'''
DRUG_CONDITION = '''
MATCH (d:Drug:PGRMapping {dataset: $dataset})-[r:CONTRAINDICATION|INDICATION|OFF_LABEL_USE]->(t:PGRMapping {dataset: $dataset})
WHERE [d.source, d.id] IN $drug_keys AND [t.source, t.id] IN $condition_keys
RETURN d.source AS d_source, d.id AS d_id, d.name AS d_name, type(r) AS rel_type,
       t.source AS t_source, t.id AS t_id, t.name AS t_name,
       t.source AS c_source, t.id AS c_id, t.name AS c_name, 'exact' AS match,
       collect(DISTINCT {kg_file: r.kg_file, kg_row: r.kg_row}) AS edges, [] AS hop_edges
UNION ALL
MATCH (d:Drug:PGRMapping {dataset: $dataset})-[r:CONTRAINDICATION|INDICATION|OFF_LABEL_USE]->(t:PGRMapping {dataset: $dataset})-[h:DISEASE_DISEASE]-(c:PGRMapping {dataset: $dataset})
WHERE [d.source, d.id] IN $drug_keys AND [c.source, c.id] IN $condition_keys
  AND NOT [t.source, t.id] IN $condition_keys
RETURN d.source AS d_source, d.id AS d_id, d.name AS d_name, type(r) AS rel_type,
       t.source AS t_source, t.id AS t_id, t.name AS t_name,
       c.source AS c_source, c.id AS c_id, c.name AS c_name, 'hierarchy_1hop' AS match,
       collect(DISTINCT {kg_file: r.kg_file, kg_row: r.kg_row}) AS edges,
       collect(DISTINCT {kg_file: h.kg_file, kg_row: h.kg_row}) AS hop_edges
'''
SIDE_EFFECT = '''
MATCH (d:Drug:PGRMapping {dataset: $dataset})-[r:DRUG_EFFECT]->(p:EffectPhenotype:PGRMapping {dataset: $dataset})
WHERE [d.source, d.id] IN $drug_keys AND [p.source, p.id] IN $phenotype_keys
RETURN d.source AS d_source, d.id AS d_id, d.name AS d_name,
       p.source AS t_source, p.id AS t_id, p.name AS t_name,
       p.source AS s_source, p.id AS s_id, p.name AS s_name, 'exact' AS match,
       collect(DISTINCT {kg_file: r.kg_file, kg_row: r.kg_row}) AS edges, [] AS hop_edges
UNION ALL
MATCH (d:Drug:PGRMapping {dataset: $dataset})-[r:DRUG_EFFECT]->(p:EffectPhenotype:PGRMapping {dataset: $dataset})-[h:PHENOTYPE_PHENOTYPE]-(s:EffectPhenotype:PGRMapping {dataset: $dataset})
WHERE [d.source, d.id] IN $drug_keys AND [s.source, s.id] IN $phenotype_keys
  AND NOT [p.source, p.id] IN $phenotype_keys
RETURN d.source AS d_source, d.id AS d_id, d.name AS d_name,
       p.source AS t_source, p.id AS t_id, p.name AS t_name,
       s.source AS s_source, s.id AS s_id, s.name AS s_name, 'hierarchy_1hop' AS match,
       collect(DISTINCT {kg_file: r.kg_file, kg_row: r.kg_row}) AS edges,
       collect(DISTINCT {kg_file: h.kg_file, kg_row: h.kg_row}) AS hop_edges
'''
PRESCRIBING_CASCADE = '''
MATCH (a:Drug:PGRMapping {dataset: $dataset})-[e:DRUG_EFFECT]->(p:EffectPhenotype:PGRMapping {dataset: $dataset}),
      (dis:PGRMapping {dataset: $dataset})-[f:DISEASE_PHENOTYPE_POSITIVE]->(p),
      (b:Drug:PGRMapping {dataset: $dataset})-[u:INDICATION|OFF_LABEL_USE]->(dis)
WHERE [a.source, a.id] IN $drug_keys AND [b.source, b.id] IN $drug_keys AND a.key <> b.key
  AND [dis.source, dis.id] IN $condition_keys
RETURN a.source AS a_source, a.id AS a_id, a.name AS a_name,
       b.source AS b_source, b.id AS b_id, b.name AS b_name,
       dis.source AS dis_source, dis.id AS dis_id, dis.name AS dis_name, type(u) AS use_type,
       collect(DISTINCT {source: p.source, id: p.id, name: p.name}) AS phenotypes,
       collect(DISTINCT {kg_file: e.kg_file, kg_row: e.kg_row}) AS effect_edges,
       collect(DISTINCT {kg_file: f.kg_file, kg_row: f.kg_row}) AS feature_edges,
       collect(DISTINCT {kg_file: u.kg_file, kg_row: u.kg_row}) AS use_edges
'''
CONDITION_EXPLAINS = '''
MATCH (c:PGRMapping {dataset: $dataset})-[f:DISEASE_PHENOTYPE_POSITIVE]->(p:EffectPhenotype:PGRMapping {dataset: $dataset})
WHERE [c.source, c.id] IN $condition_keys AND [p.source, p.id] IN $symptom_keys
RETURN c.source AS c_source, c.id AS c_id, c.name AS c_name,
       p.source AS t_source, p.id AS t_id, p.name AS t_name,
       p.source AS s_source, p.id AS s_id, p.name AS s_name, 'exact' AS match,
       collect(DISTINCT {kg_file: f.kg_file, kg_row: f.kg_row}) AS edges, [] AS hop_edges
UNION ALL
MATCH (c:PGRMapping {dataset: $dataset})-[f:DISEASE_PHENOTYPE_POSITIVE]->(p:EffectPhenotype:PGRMapping {dataset: $dataset})-[h:PHENOTYPE_PHENOTYPE]-(s:EffectPhenotype:PGRMapping {dataset: $dataset})
WHERE [c.source, c.id] IN $condition_keys AND [s.source, s.id] IN $symptom_keys
  AND NOT [p.source, p.id] IN $symptom_keys
RETURN c.source AS c_source, c.id AS c_id, c.name AS c_name,
       p.source AS t_source, p.id AS t_id, p.name AS t_name,
       s.source AS s_source, s.id AS s_id, s.name AS s_name, 'hierarchy_1hop' AS match,
       collect(DISTINCT {kg_file: f.kg_file, kg_row: f.kg_row}) AS edges,
       collect(DISTINCT {kg_file: h.kg_file, kg_row: h.kg_row}) AS hop_edges
'''
SHARED_PROTEIN = '''
MATCH (a:Drug:PGRMapping {dataset: $dataset})-[ra:DRUG_PROTEIN]->(g:PGRMapping {dataset: $dataset})<-[rb:DRUG_PROTEIN]-(b:Drug:PGRMapping {dataset: $dataset})
WHERE [a.source, a.id] IN $drug_keys AND [b.source, b.id] IN $drug_keys AND a.key < b.key
RETURN a.source AS a_source, a.id AS a_id, a.name AS a_name,
       b.source AS b_source, b.id AS b_id, b.name AS b_name,
       g.source AS g_source, g.id AS g_id, g.name AS g_name,
       collect(DISTINCT ra.display_relation) AS a_roles,
       collect(DISTINCT rb.display_relation) AS b_roles,
       collect(DISTINCT {kg_file: ra.kg_file, kg_row: ra.kg_row})
         + collect(DISTINCT {kg_file: rb.kg_file, kg_row: rb.kg_row}) AS edges
'''
TEMPLATE_QUERIES = dict(zip(TEMPLATES, (DRUG_INTERACTION, DRUG_CONDITION, SIDE_EFFECT,
                                        PRESCRIBING_CASCADE, CONDITION_EXPLAINS, SHARED_PROTEIN)))
ENTITY_PRESENCE = '''
UNWIND $keys AS key
OPTIONAL MATCH (n:PGRMapping {dataset: $dataset, source: key[0], id: key[1]})
RETURN key, count(n) > 0 AS in_graph
'''
DRUG_EDGE_COUNTS = '''
UNWIND $drug_keys AS key
MATCH (d:Drug:PGRMapping {dataset: $dataset, source: key[0], id: key[1]})-[r]->(t:PGRMapping {dataset: $dataset})
RETURN key, type(r) AS rel_type, count(DISTINCT t) AS targets
'''


class GraphRetrievalError(RuntimeError):
    """The database is not in the state this script expects."""


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read_rows(session, query, params=None):
    return session.run(query, params or {}).data()


def batches(rows, size):
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def patient_seeds(mapping_dir):
    """PrimeKG (source, ID) of every accepted patient entity, by PrimeKG node type."""
    path = Path(mapping_dir) / 'patient_entities.csv'
    seeds = {'drug': set(), 'effect/phenotype': set(), 'disease': set()}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not {'status', 'primekg_source', 'primekg_type', 'primekg_id'} <= set(reader.fieldnames or []):
            raise ValueError('patient_entities.csv is missing its mapping columns')
        for row in reader:
            if row['status'] == 'mapped' and row['primekg_type'] in seeds:
                seeds[row['primekg_type']].add((row['primekg_source'], row['primekg_id']))
    if not seeds['drug']:
        raise ValueError('patient_entities.csv has no mapped patient medications')
    return seeds


def kg_rows(path):
    """(kg_row, row) for each kg.csv row; kg_row is 0-based with the header not counted."""
    with Path(path).open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream)
        if not set(KG_COLUMNS) <= set(reader.fieldnames or []):
            raise ValueError(f'{Path(path).name} is not a PrimeKG edge file (missing columns)')
        yield from enumerate(reader)


def select_edges(kg_path, seeds):
    """Two passes over kg.csv: edges leaving patient entities, then the disease features
    that connect those diseases to the side effects and symptoms found in pass one."""
    drugs, phenotypes, diseases = seeds['drug'], seeds['effect/phenotype'], seeds['disease']
    kept, effects, uses, neighbours = [], set(), set(), set()
    scanned = 0
    for number, row in kg_rows(kg_path):
        scanned += 1
        relation = row['relation']
        x, y = (row['x_source'], row['x_id']), (row['y_source'], row['y_id'])
        if x in drugs:
            if relation in DRUG_RELATIONS or (relation == 'drug_drug' and y in drugs):
                kept.append((number, row))
                if relation == 'drug_effect':
                    effects.add(y)
                elif relation in USE_RELATIONS:
                    uses.add(y)
        elif relation == 'phenotype_phenotype' and x in phenotypes:
            kept.append((number, row))
            neighbours.add(y)
        elif relation == 'disease_disease' and x in diseases:
            kept.append((number, row))
    feature_diseases, feature_phenotypes = diseases | uses, effects | phenotypes | neighbours
    for number, row in kg_rows(kg_path):
        if (row['relation'] == 'disease_phenotype_positive'
                and (row['x_source'], row['x_id']) in feature_diseases
                and (row['y_source'], row['y_id']) in feature_phenotypes):
            kept.append((number, row))
    return kept, scanned


def graph_rows(kept):
    """Node and edge rows with the graph loader's node keys (source + type + ID)."""
    nodes, edges = {}, {}
    for number, row in kept:
        ends = []
        for side in ('x', 'y'):
            source, kind, identifier, name = (row[f'{side}_{field}'].strip()
                                              for field in ('source', 'type', 'id', 'name'))
            if not all((source, kind, identifier, name)):
                raise ValueError(f'kg.csv row {number} has an incomplete endpoint')
            key = key_for('entity', source, kind, identifier)
            nodes.setdefault(key, {'key': key, 'id': identifier, 'name': name, 'type': kind,
                                   'source': source, 'node_index': row[f'{side}_index'] or None,
                                   'label': node_label(kind)})
            ends.append(key)
        relation = row['relation']
        key = key_for('primekg_edge', number, ends[0], relation, ends[1])
        edges[key] = {'key': key, 'kg_row': number, 'x_key': ends[0], 'y_key': ends[1],
                      'relation': relation, 'display_relation': row['display_relation'] or relation,
                      'type': relationship_type(relation)}
    return list(nodes.values()), list(edges.values())


def expansion_summary(nodes, edges, seeds, scanned, kg_file, kg_sha256):
    by_key = {node['key']: node for node in nodes}
    per_drug = defaultdict(Counter)
    for edge in edges:
        start = by_key[edge['x_key']]
        if start['type'] == 'drug':
            per_drug[f"{start['name']} ({start['source']}:{start['id']})"][edge['relation']] += 1
    touched = {(node['source'], node['id']) for node in nodes}
    return {
        'kg_file': kg_file, 'kg_sha256': kg_sha256, 'kg_rows_scanned': scanned,
        'seeds': {kind: len(keys) for kind, keys in seeds.items()},
        'nodes': len(nodes), 'nodes_by_type': dict(Counter(node['type'] for node in nodes)),
        'edges': len(edges), 'edges_by_relation': dict(Counter(edge['relation'] for edge in edges)),
        'edges_by_patient_drug': {drug: dict(counts) for drug, counts in sorted(per_drug.items())},
        'seeds_without_edges': sorted(f'{source}:{identifier}' for keys in seeds.values()
                                      for source, identifier in keys
                                      if (source, identifier) not in touched)}


def _run(tx, query, params):
    tx.run(query, params).consume()


def set_expansion(session, dataset, props):
    session.run(SET_EXPANSION, {'dataset': dataset, 'props': props}).consume()


def load_expansion(session, nodes, edges, summary, *, dataset='polypharmacy', batch_size=500):
    """Write the selected PrimeKG nodes and edges, and drop expansion edges no longer selected."""
    if batch_size < 1 or not dataset.strip():
        raise ValueError('Require a positive batch size and a nonempty dataset')
    if not read_rows(session, DATASET_NODES, {'dataset': dataset})[0]['nodes']:
        raise ValueError(f'No graph in Neo4j dataset {dataset!r}. '
                         'Run python -m DataMapping.neo4j_loader first.')
    set_expansion(session, dataset, {'status': 'loading', 'started_utc': now_utc()})
    by_label, by_type = defaultdict(list), defaultdict(list)
    for node in nodes:
        by_label[node['label']].append(node)
    for edge in edges:
        by_type[edge['type']].append(edge)
    for label, rows in sorted(by_label.items()):
        query = NODE_WRITE % {'label': label}  # validated by DataMapping's node_label
        for batch in batches(rows, batch_size):
            session.execute_write(_run, query, {'dataset': dataset, 'rows': batch})
    for kind, rows in sorted(by_type.items()):
        query = EDGE_WRITE % {'type': kind}  # validated by DataMapping's relationship_type
        for batch in batches(rows, batch_size):
            session.execute_write(_run, query, {'dataset': dataset, 'rows': batch,
                                                'kg_file': summary['kg_file']})
    keys, removed = [edge['key'] for edge in edges], 0
    while True:
        deleted = session.run(DELETE_STALE_EDGES, {'dataset': dataset, 'keys': keys}).single()['deleted']
        removed += deleted
        if not deleted:
            break
    stored = read_rows(session, COUNT_EXPANSION, {'dataset': dataset})[0]['edges']
    if stored != len(edges):
        raise GraphRetrievalError(f'Expected {len(edges)} expansion edges in Neo4j, found {stored}; '
                                  'the expansion stays marked as loading.')
    set_expansion(session, dataset, {
        'status': 'complete', 'kg_file': summary['kg_file'], 'kg_sha256': summary['kg_sha256'],
        'kg_rows_scanned': summary['kg_rows_scanned'], 'nodes': len(nodes), 'edges': len(edges),
        'edges_by_relation_json': json.dumps(summary['edges_by_relation'], sort_keys=True),
        'seeds_json': json.dumps(summary['seeds'], sort_keys=True), 'loaded_utc': now_utc()})
    return {'dataset': dataset, 'nodes': len(nodes), 'edges': stored,
            'edges_by_relation': summary['edges_by_relation'], 'removed_stale_edges': removed}


def sample_file_name(mapping_dir):
    """Name of the edge file DataMapping imported, for provenance of the sample edges."""
    try:
        manifest = json.loads((Path(mapping_dir) / 'manifest.json').read_text(encoding='utf-8'))
        return PureWindowsPath(manifest['inputs']['relationships']['path']).name
    except (OSError, ValueError, KeyError, TypeError):
        return 'DataMapping sample'


def patient_entities(patient):
    """Every medication, symptom and condition with its accepted PrimeKG mapping, if any."""
    entities = []
    for field, category, name_field in PATIENT_FIELDS:
        for item in patient.get(field, []):
            mapping = item.get('primekg_mapping')
            if not isinstance(mapping, dict):
                raise ValueError(f"{patient.get('patient_id')}: {category} {item.get(name_field)!r} has no "
                                 'primekg_mapping. Use the mapped copies in DataMapping/output/mapped_patients.')
            entity = {'category': category, 'name': item[name_field], 'status': mapping.get('status')}
            if entity['status'] == 'mapped':
                entity.update(source=mapping['primekg_source'], id=mapping['primekg_id'],
                              type=mapping['primekg_type'], primekg_name=mapping.get('primekg_name'))
            if category == 'medication':
                entity['start_date'] = item.get('start_date')
            entities.append(entity)
    return entities


def _node(row, prefix):
    return {'name': row[f'{prefix}_name'], 'source': row[f'{prefix}_source'], 'id': row[f'{prefix}_id']}


def _describe(terms):
    return ' and '.join(f'{term["category"]} "{term["name"]}"' for term in terms) or 'entity'


class GraphRetriever:
    """Runs the query templates for one patient at a time against one Neo4j dataset."""

    def __init__(self, session, *, dataset='polypharmacy', sample_file='DataMapping sample'):
        self.session, self.dataset, self.sample_file = session, dataset, sample_file
        rows = read_rows(session, EXPANSION_INFO, {'dataset': dataset})
        self.graph = rows[0] if rows else None
        if not self.graph or self.graph['status'] != 'complete':
            logger.warning('No finished PrimeKG expansion in dataset %r; only the DataMapping sample '
                           'edges can match. Run the expand command first.', dataset)
            self.graph = {'status': self.graph['status'] if self.graph else 'not_loaded'}

    def retrieve(self, patient):
        entities = patient_entities(patient)
        mapped = [entity for entity in entities if entity['status'] == 'mapped']
        self._lookup = defaultdict(list)
        for entity in mapped:
            self._lookup[(entity['source'], entity['id'])].append(entity)

        def keys(categories, types=None):
            return [list(key) for key in sorted({(e['source'], e['id']) for e in mapped
                                                 if e['category'] in categories
                                                 and (types is None or e['type'] in types)})]

        params = {'dataset': self.dataset, 'drug_keys': keys({'medication'}),
                  'symptom_keys': keys({'symptom'}), 'condition_keys': keys({'condition'}),
                  'phenotype_keys': keys({'symptom', 'condition'}, {'effect/phenotype'})}
        facts = [getattr(self, '_' + template)(row)
                 for template, query in TEMPLATE_QUERIES.items()
                 for row in read_rows(self.session, query, params)]
        # A hop adds nothing when an exact edge already links the same entities.
        exact = {fact['_anchor'] for fact in facts if fact['match'] == 'exact' and fact['_anchor']}
        facts = [fact for fact in facts
                 if fact['match'] != 'hierarchy_1hop' or fact['_anchor'] not in exact]
        for fact in facts:
            del fact['_anchor']
        facts.sort(key=lambda fact: (TEMPLATES.index(fact['template']), fact['match'] != 'exact',
                                     fact['statement']))
        evidence = [{'id': f'G{number}', **fact} for number, fact in enumerate(facts, 1)]
        return {'patient_id': patient.get('patient_id'), 'arm': 'graph_only', 'backend': 'neo4j',
                'dataset': self.dataset, 'graph': self.graph,
                'coverage': self._coverage(entities, params),
                'template_counts': dict(Counter(fact['template'] for fact in facts)),
                'evidence': evidence, 'note': NOTE}

    def _coverage(self, entities, params):
        all_keys = sorted({tuple(key) for name in ('drug_keys', 'symptom_keys', 'condition_keys')
                           for key in params[name]})
        present = {tuple(row['key']): row['in_graph'] for row in read_rows(
            self.session, ENTITY_PRESENCE, {'dataset': self.dataset, 'keys': [list(k) for k in all_keys]})}
        counts = defaultdict(dict)
        for row in read_rows(self.session, DRUG_EDGE_COUNTS,
                             {'dataset': self.dataset, 'drug_keys': params['drug_keys']}):
            counts[tuple(row['key'])][row['rel_type']] = row['targets']
        coverage = {'medications': [], 'symptoms': [], 'conditions': []}
        for entity in entities:
            item = {'name': entity['name'], 'mapping_status': entity['status']}
            if entity['status'] == 'mapped':
                key = (entity['source'], entity['id'])
                item.update(primekg={'source': key[0], 'id': key[1], 'name': entity['primekg_name']},
                            in_graph=present.get(key, False))
                if entity['category'] == 'medication':
                    item['graph_targets_by_relation'] = dict(sorted(counts.get(key, {}).items()))
            else:
                item['in_graph'] = None  # unmapped: no graph lookup, kept visible for text search
            coverage[entity['category'] + 's'].append(item)
        return coverage

    def _terms(self, node):
        return [{'category': entity['category'], 'name': entity['name']}
                for entity in self._lookup.get((node['source'], node['id']), [])]

    def _start(self, node):
        dates = [entity.get('start_date') for entity in self._lookup.get((node['source'], node['id']), [])
                 if entity['category'] == 'medication' and entity.get('start_date')]
        return min(dates) if dates else None

    def _provenance(self, *edge_lists):
        seen = {}
        for edges in edge_lists:
            for edge in edges:
                item = {'kg_file': edge.get('kg_file') or self.sample_file, 'kg_row': edge.get('kg_row')}
                seen[(item['kg_file'], item['kg_row'])] = item
        return [seen[key] for key in sorted(seen, key=lambda k: (k[0], -1 if k[1] is None else k[1]))]

    @staticmethod
    def _fact(template, match, statement, drugs, patient_terms, graph_nodes, path, provenance,
              anchor=None, **extra):
        # anchor: (template, start entity, relation, matched patient entity), used to drop a
        # hierarchy hop that repeats an exact edge; removed before output.
        return {'template': template, 'match': match, 'statement': statement, 'drugs': drugs,
                'patient_terms': patient_terms, 'graph_nodes': graph_nodes, 'path': path,
                'provenance': provenance, '_anchor': anchor, **extra}

    @staticmethod
    def _anchor(template, start, relation, matched):
        return (template, start['source'], start['id'], relation, matched['source'], matched['id'])

    def _drug_interaction(self, row):
        a, b = _node(row, 'a'), _node(row, 'b')
        relation = ', '.join(sorted(r for r in row['relations'] if r)) or 'interaction'
        return self._fact(
            'drug_interaction', 'exact',
            f"PrimeKG lists a drug-drug interaction ({relation}) between {a['name']} and {b['name']}.",
            [a, b], self._terms(a) + self._terms(b), [], [[a['name'], relation, b['name']]],
            self._provenance(row['edges']))

    def _drug_condition(self, row):
        drug, target, condition = _node(row, 'd'), _node(row, 't'), _node(row, 'c')
        words, patient = USE_WORDS[row['rel_type']], self._terms(condition)
        if row['match'] == 'exact':
            statement = (f"PrimeKG lists {drug['name']} as {words} {target['name']}, which matches "
                         f"the patient's {_describe(patient)}.")
            nodes, path = [target], [[drug['name'], words, target['name']]]
        else:
            statement = (f"PrimeKG lists {drug['name']} as {words} {target['name']}; {target['name']} "
                         f"is one hierarchy step from {condition['name']}, which the patient's "
                         f"{_describe(patient)} maps to.")
            nodes = [target, condition]
            path = [[drug['name'], words, target['name']],
                    [target['name'], 'parent-child', condition['name']]]
        return self._fact('drug_condition', row['match'], statement, [drug], patient, nodes, path,
                          self._provenance(row['edges'], row['hop_edges']),
                          anchor=self._anchor('drug_condition', drug, row['rel_type'], condition),
                          relation=row['rel_type'].lower())

    def _side_effect(self, row):
        drug, effect, symptom = _node(row, 'd'), _node(row, 't'), _node(row, 's')
        patient = self._terms(symptom)
        if row['match'] == 'exact':
            statement = (f"PrimeKG lists {effect['name']} as a side effect of {drug['name']}, which "
                         f"matches the patient's {_describe(patient)}.")
            nodes, path = [effect], [[drug['name'], 'side effect', effect['name']]]
        else:
            statement = (f"PrimeKG lists {effect['name']} as a side effect of {drug['name']}; "
                         f"{effect['name']} is one hierarchy step from {symptom['name']}, which the "
                         f"patient's {_describe(patient)} maps to.")
            nodes = [effect, symptom]
            path = [[drug['name'], 'side effect', effect['name']],
                    [effect['name'], 'parent-child', symptom['name']]]
        return self._fact('side_effect', row['match'], statement, [drug], patient, nodes, path,
                          self._provenance(row['edges'], row['hop_edges']),
                          anchor=self._anchor('side_effect', drug, 'DRUG_EFFECT', symptom))

    def _prescribing_cascade(self, row):
        first, second, disease = _node(row, 'a'), _node(row, 'b'), _node(row, 'dis')
        effects = sorted(row['phenotypes'], key=lambda item: (item['name'], item['id']))
        names, words = ', '.join(item['name'] for item in effects), USE_WORDS[row['use_type']]
        started = {first['name']: self._start(first), second['name']: self._start(second)}
        dates = [started[first['name']], started[second['name']]]
        later = (dates[1] > dates[0] if all(d and re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) for d in dates)
                 else None)
        statement = (f"Prescribing-cascade pattern: PrimeKG lists {names} as side effect"
                     f"{'s' if len(effects) > 1 else ''} of {first['name']}; {disease['name']} has "
                     f"{'them' if len(effects) > 1 else 'it'} as a feature, and {second['name']} is "
                     f"{words} {disease['name']}.")
        if all(dates):
            statement += f" Started: {first['name']} {dates[0]}, {second['name']} {dates[1]}."
        path = [[first['name'], 'side effect', names], [disease['name'], 'has feature', names],
                [second['name'], words, disease['name']]]
        return self._fact('prescribing_cascade', 'pattern', statement, [first, second],
                          self._terms(first) + self._terms(second), [disease] + effects, path,
                          self._provenance(row['effect_edges'], row['feature_edges'], row['use_edges']),
                          start_dates=started, second_started_after_first=later)

    def _condition_explains(self, row):
        condition, feature, symptom = _node(row, 'c'), _node(row, 't'), _node(row, 's')
        condition_terms, symptom_terms = self._terms(condition), self._terms(symptom)
        lead = (f"PrimeKG lists {feature['name']} as a feature of {condition['name']} "
                f"(the patient's {_describe(condition_terms)})")
        if row['match'] == 'exact':
            statement = lead + f", a possible alternative explanation for the patient's {_describe(symptom_terms)}."
            nodes, path = [condition, feature], [[condition['name'], 'has feature', feature['name']]]
        else:
            statement = (lead + f"; {feature['name']} is one hierarchy step from {symptom['name']}, "
                         f"which the patient's {_describe(symptom_terms)} maps to.")
            nodes = [condition, feature, symptom]
            path = [[condition['name'], 'has feature', feature['name']],
                    [feature['name'], 'parent-child', symptom['name']]]
        return self._fact('condition_explains', row['match'], statement, [],
                          condition_terms + symptom_terms, nodes, path,
                          self._provenance(row['edges'], row['hop_edges']),
                          anchor=self._anchor('condition_explains', condition, 'HAS_FEATURE', symptom))

    def _shared_protein(self, row):
        first, second, protein = _node(row, 'a'), _node(row, 'b'), _node(row, 'g')
        roles = [', '.join(sorted(r for r in row[name] if r)) or 'protein' for name in ('a_roles', 'b_roles')]
        statement = (f"PrimeKG lists {protein['name']} for both {first['name']} ({roles[0]}) and "
                     f"{second['name']} ({roles[1]}).")
        path = [[first['name'], roles[0], protein['name']], [second['name'], roles[1], protein['name']]]
        return self._fact('shared_protein', 'exact', statement, [first, second],
                          self._terms(first) + self._terms(second), [protein], path,
                          self._provenance(row['edges']))


@contextmanager
def open_session(keys=None, *, verbose=False):
    """A Neo4j session using DataMapping's credential lookup (neo4jkey/, .env, environment)."""
    from neo4j import GraphDatabase
    from DataMapping.graph.loader import find_keys_file, load_connection
    settings = load_connection(find_keys_file(keys))
    # Without -v, ask the server not to send notifications such as "label does not exist
    # yet", which are expected before the first expand and only clutter the output.
    options = {} if verbose else {'notifications_min_severity': 'OFF'}
    with GraphDatabase.driver(settings['NEO4J_URI'],
                              auth=(settings['NEO4J_USERNAME'], settings['NEO4J_PASSWORD']),
                              **options) as driver:
        driver.verify_connectivity()
        with driver.session(database=settings.get('NEO4J_DATABASE') or None) as session:
            yield session


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    expand = commands.add_parser('expand', help='Import the PrimeKG edges around the patients into Neo4j')
    env_kg = os.environ.get('PRIMEKG_CSV')
    expand.add_argument('--kg', type=Path, default=Path(env_kg).expanduser() if env_kg else DEFAULT_KG,
                        help='Full PrimeKG kg.csv (default: PRIMEKG_CSV or DatasetMapping_Sayan/primeKGDataset/kg.csv)')
    expand.add_argument('--mapping-dir', type=Path, default=DEFAULT_MAPPING_DIR,
                        help='DataMapping output with patient_entities.csv')
    expand.add_argument('--batch-size', type=int, default=500)
    expand.add_argument('--dry-run', action='store_true',
                        help='Scan kg.csv and print what would be imported; do not connect')
    patient = commands.add_parser('patient', help='Retrieve graph evidence for mapped patient files')
    patient.add_argument('--input', type=Path, default=DEFAULT_PATIENTS,
                         help='Mapped patient JSON file or directory')
    patient.add_argument('--mapping-dir', type=Path, default=DEFAULT_MAPPING_DIR,
                         help='DataMapping output (for the sample edge file name)')
    patient.add_argument('--output', type=Path, help='Save results to JSON (otherwise print)')
    for command in (expand, patient):
        command.add_argument('--dataset', default='polypharmacy', help='Loader namespace in Neo4j')
        command.add_argument('--keys', type=Path,
                             help='Neo4j keys file (default: newest .txt in DataMapping/neo4jkey)')
        command.add_argument('-v', '--verbose', action='store_true',
                             help='Show debug logs and Neo4j server notifications')
    args = parser.parse_args(argv)
    if not args.dataset.strip():
        parser.error('Require a nonempty dataset')
    if args.command == 'expand' and args.batch_size < 1:
        parser.error('Require a positive batch size')
    return args


def _printable(exc):
    """Query errors are safe to show with --verbose; connection and auth errors are not."""
    try:
        from neo4j.exceptions import AuthError, ClientError
    except ImportError:
        return False
    return isinstance(exc, ClientError) and not isinstance(exc, AuthError)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    # Never enable driver debug logs while credentials are in use.
    logging.getLogger('neo4j').setLevel(logging.WARNING)
    try:
        if args.command == 'expand':
            if not args.kg.is_file():
                raise ValueError(f'PrimeKG kg.csv not found at {args.kg}. Pass --kg or set PRIMEKG_CSV.')
            seeds = patient_seeds(args.mapping_dir)
            logger.info('Scanning %s twice for edges around %d drugs, %d phenotypes and %d diseases.',
                        args.kg.name, len(seeds['drug']), len(seeds['effect/phenotype']),
                        len(seeds['disease']))
            kept, scanned = select_edges(args.kg, seeds)
            nodes, edges = graph_rows(kept)
            summary = expansion_summary(nodes, edges, seeds, scanned, args.kg.name, file_sha256(args.kg))
            if args.dry_run:
                print(json.dumps({'dataset': args.dataset, 'dry_run': True, **summary}, indent=2))
                return 0
            with open_session(args.keys, verbose=args.verbose) as session:
                result = load_expansion(session, nodes, edges, summary, dataset=args.dataset,
                                        batch_size=args.batch_size)
            print(json.dumps(result, indent=2))
            return 0
        files = [args.input] if args.input.is_file() else sorted(args.input.glob('patient_*.json'))
        if not files:
            raise ValueError(f'No patient JSON files in {args.input}')
        if args.output and args.output.resolve() in {path.resolve() for path in files}:
            raise ValueError('Output must not overwrite a patient input')
        with open_session(args.keys, verbose=args.verbose) as session:
            retriever = GraphRetriever(session, dataset=args.dataset,
                                       sample_file=sample_file_name(args.mapping_dir))
            result = {'patients': [retriever.retrieve(json.loads(path.read_text(encoding='utf-8')))
                                   for path in files]}
        for output in result['patients']:
            logger.info('%s: %d graph facts %s', output['patient_id'], len(output['evidence']),
                        output['template_counts'])
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                   encoding='utf-8')
            print('Saved ' + str(args.output))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ImportError as exc:
        logger.error('Missing dependency (%s). Install DataMapping/requirements.txt.', exc.name or exc)
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('%s', exc)
        return 2
    except GraphRetrievalError as exc:
        logger.error('%s', exc)
        return 1
    except Exception as exc:
        # Driver messages can include connection details; print the type and status code only.
        code = getattr(exc, 'code', None)
        logger.error('Neo4j request failed (%s%s). Check connectivity, credentials and the '
                     'server version.', type(exc).__name__, f': {code}' if code else '')
        if args.verbose and _printable(exc):
            logger.error('%s', exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
