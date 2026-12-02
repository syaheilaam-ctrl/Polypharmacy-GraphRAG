# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Converts saved mapping exports to graph rows before Neo4j import.
# Output: Returns node/edge batches and counts in memory; makes no database writes.
"""Convert unified mapping outputs to Neo4j batches without database access."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from ..main import TEXT_FIELDS


def key_for(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def node_label(node_type):
    """Validate the type names we put into Cypher queries."""
    label = ''.join(word.capitalize() for word in re.split(r'[^A-Za-z0-9]+', node_type) if word)
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', label):
        raise ValueError('Invalid PrimeKG node type')
    return label


def relationship_type(relation):
    label = re.sub(r'[^A-Za-z0-9]+', '_', relation).strip('_').upper()
    if not re.fullmatch(r'[A-Z][A-Z0-9_]*', label):
        raise ValueError('Invalid PrimeKG relationship type')
    return label


def csv_rows(path, required):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not set(required) <= set(reader.fieldnames or []):
            raise ValueError(f'{Path(path).name}: missing required columns')
        rows = list(reader)
        if any(None in row or any(v is None for v in row.values()) for row in rows):
            raise ValueError(f'{Path(path).name}: malformed CSV row')
        return rows


def values(value):
    if value is None:
        return []
    return list(dict.fromkeys(str(v).strip() for v in
                             (value if isinstance(value, list) else [value]) if str(v).strip()))


def strip_class_suffix(value):
    return re.sub(r'\s*\[[^\]]+\]\s*$', '', value).strip()


def build_graph_rows(folder):
    """Use the edge table once, plus all candidate label snapshots from both APIs.

    Node identity is (source, type, ID), not a bare ID or a sample-dependent index.
    Only accepted patient entities and label drugs supplement selected edge nodes;
    the entire node catalog is not imported as disconnected graph content.
    """
    folder = Path(folder)
    required = ['kg_row', 'relation'] + [f'{s}_{k}' for s in ('x', 'y')
                                       for k in ('source', 'type', 'id', 'name')]
    relationships = csv_rows(folder / 'relationships_mapped.csv', required)
    full = json.loads((folder / 'mapping_full.json').read_text(encoding='utf-8'))
    if not isinstance(full, list):
        raise ValueError('mapping_full.json must contain a list of drug entities')
    if not relationships:
        raise ValueError('No selected relationships to import')
    nodes, edges, labels, links, drugs = {}, {}, {}, {}, {}

    def add_node(source, kind, identifier, name, index=''):
        if not all(isinstance(v, str) and v.strip() for v in (source, kind, identifier, name)):
            raise ValueError('Graph entities require nonempty source, type, ID and name')
        key = key_for('entity', source, kind, identifier)
        record = nodes.setdefault(key, {'key': key, 'id': identifier, 'name': name,
            'type': kind, 'source': source, 'node_index': index or None, 'names': [],
            'neo4j_label': node_label(kind)})
        if index and record['node_index'] and str(index) != str(record['node_index']):
            raise ValueError(f'Conflicting node indices for {source}:{identifier}')
        if index:
            record['node_index'] = str(index)
        if name not in record['names']:
            record['names'].append(name)
        return key

    seen_rows = {}
    for row in relationships:
        if not row['kg_row'].isdigit() or not row['relation'].strip():
            raise ValueError('Each edge requires a nonnegative kg_row and relation')
        endpoints = [add_node(*(row[f'{s}_{k}'] for k in ('source', 'type', 'id', 'name')),
                              row.get(f'{s}_index', '')) for s in ('x', 'y')]
        identity = (endpoints[0], row['relation'], endpoints[1])
        if row['kg_row'] in seen_rows and seen_rows[row['kg_row']] != identity:
            raise ValueError('Conflicting edges use the same kg_row')
        seen_rows[row['kg_row']] = identity
        key = key_for('edge', row['kg_row'], *identity)
        edges[key] = {'key': key, 'kg_row': int(row['kg_row']), 'x_key': endpoints[0],
                      'y_key': endpoints[1], 'relation': row['relation'],
                      'display_relation': row.get('display_relation') or row['relation'],
                      'neo4j_type': relationship_type(row['relation'])}

    # Resolve canonical metadata for drugs appearing only in patient input.
    catalog = {}
    nodes_path = folder / 'nodes.csv'
    if nodes_path.exists():
        for row in csv_rows(nodes_path, ['node_source', 'node_type', 'node_id', 'node_name']):
            identity = (row['node_source'], row['node_type'], row['node_id'])
            existing = catalog.setdefault(identity, row)
            if existing != row:
                raise ValueError('Conflicting catalog records for one entity')
    patient_path = folder / 'patient_entities.csv'
    if patient_path.exists():
        for row in csv_rows(patient_path, ['status', 'primekg_source', 'primekg_type', 'primekg_id']):
            if row['status'] == 'mapped':
                identity = (row['primekg_source'], row['primekg_type'], row['primekg_id'])
                node = catalog.get(identity)
                if node is None:
                    raise ValueError('Accepted patient entity is missing from nodes.csv')
                add_node(*identity, node['node_name'], node.get('node_index', ''))

    seen_lookups = set()
    for drug in full:
        identity = (drug['source'], 'drug', drug['entity_id'])
        lookup = drug['lookup_id']
        if lookup in seen_lookups:
            raise ValueError('Duplicate drug lookup ID')
        seen_lookups.add(lookup)
        node = catalog.get(identity, {})
        drug_key = add_node(*identity, drug['name'], node.get('node_index', ''))
        status = drugs.setdefault(drug_key, {'key': drug_key, 'lookups': [], 'link_keys': [],
                                            'statuses': [], 'errors': []})
        status['lookups'].append(lookup)
        for api in ('dailymed', 'openfda'):
            result = drug['apis'].get(api)
            if result is None:
                raise ValueError(f'Drug lookup is missing {api} status')
            status['statuses'].append({'lookup_id': lookup, 'api': api, 'status': result['status']})
            if result.get('error'):
                status['errors'].append({'api': api, 'error': result['error']})
            for candidate in result.get('candidates', []):
                setid = candidate.get('setid')
                if not isinstance(setid, str) or not setid.strip():
                    raise ValueError('Label candidate has no SetID; cannot create a traceable label node')
                # Distinct API/version/text snapshots must never overwrite one another.
                content = {k: v for k, v in candidate.items() if k not in
                           {'requests', 'review_required', 'detail_error', 'fatal'}}
                label_key = key_for('label', api, setid, content)
                metadata = candidate.get('metadata', {})
                flat = candidate.get('fda_columns', {})

                def attr(name, fallback=None):
                    if name in metadata:
                        return values(metadata[name])
                    if fallback is not None:
                        return values(fallback)
                    return values(flat.get('fda_' + name, '').split(';'))

                record = {'key': label_key, 'api': api, 'set_id': setid,
                    'label_id': str(candidate.get('record_id', '')),
                    'version': str(candidate.get('version', '')),
                    'effective_time': str(candidate.get('effective_time', '')),
                    'published_date': str(candidate.get('published_date', '')),
                    'dailymed_url': 'https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=' + setid,
                    'product_names': values(candidate.get('product_names', [])),
                    'title': candidate.get('title', ''), 'review_required': True,
                    'detail_error': candidate.get('detail_error', ''),
                    'application_numbers': attr('application_number'),
                    'rxcuis': attr('rxcui', candidate.get('rxcui', [])), 'uniis': attr('unii'),
                    'brand_names': attr('brand_name'), 'generic_names': attr('generic_name'),
                    'product_types': attr('product_type'),
                    'manufacturers': attr('manufacturer_name', candidate.get('manufacturer', [])),
                    'routes': attr('route', candidate.get('route', [])),
                    'substances': attr('substance_name'),
                    'pharm_classes': [strip_class_suffix(v) for v in attr('pharm_class_epc')],
                    'mechanisms': [strip_class_suffix(v) for v in attr('pharm_class_moa')],
                    'sections': []}
                for name, paragraphs in candidate.get('sections', {}).items():
                    if name not in TEXT_FIELDS:
                        raise ValueError('Unexpected label section field: ' + name)
                    if isinstance(paragraphs, str):
                        paragraphs = [paragraphs]
                    if not isinstance(paragraphs, list) or any(not isinstance(p, str) for p in paragraphs):
                        raise ValueError('Label sections must contain text')
                    text = '\n\n'.join(paragraphs)
                    if text.strip():
                        record['sections'].append({'key': key_for('section', label_key, name),
                            'section': name, 'title': name.replace('_', ' ').capitalize(),
                            'text': text, 'text_sha256': hashlib.sha256(text.encode()).hexdigest()})
                labels[label_key] = record
                link_key = key_for('label_link', drug_key, label_key, lookup)
                links[link_key] = {'key': link_key, 'drug_key': drug_key, 'label_key': label_key,
                    'lookup_id': lookup, 'api': api, 'match_type': candidate.get('match', ''),
                    'total_matches': result.get('total_reported'),
                    'search_truncated': bool(result.get('search_truncated', False)),
                    'search_query': result.get('search_query', ''), 'review_required': True,
                    'requests_json': json.dumps(candidate.get('requests') or result.get('requests', []),
                                                ensure_ascii=False)}
                if link_key not in status['link_keys']:
                    status['link_keys'].append(link_key)
    nodes_by_label, edges_by_type = defaultdict(list), defaultdict(list)
    for node in nodes.values():
        nodes_by_label[node['neo4j_label']].append(node)
    for edge in edges.values():
        edges_by_type[edge['neo4j_type']].append(edge)
    for drug in drugs.values():
        drug['statuses_json'] = json.dumps(drug.pop('statuses'))
        drug['errors_json'] = json.dumps(drug.pop('errors'))
    return {'nodes_by_label': dict(nodes_by_label), 'edges_by_type': dict(edges_by_type),
            'drugs': list(drugs.values()), 'labels': list(labels.values()),
            'drug_label_links': list(links.values()), 'input_relationship_rows': len(relationships)}


def summarize(graph):
    counts = {'entities': sum(map(len, graph['nodes_by_label'].values())),
              'relationships': sum(map(len, graph['edges_by_type'].values())),
              'drug_entities': len(graph['drugs']), 'label_snapshots': len(graph['labels']),
              'drug_label_links': len(graph['drug_label_links']),
              'label_sections': sum(len(row['sections']) for row in graph['labels'])}
    for field in ('manufacturers', 'routes', 'substances', 'pharm_classes', 'mechanisms'):
        counts[field] = len({v for row in graph['labels'] for v in row[field]})
    counts['labels_by_api'] = {api: sum(row['api'] == api for row in graph['labels'])
                              for api in ('dailymed', 'openfda')}
    return counts
