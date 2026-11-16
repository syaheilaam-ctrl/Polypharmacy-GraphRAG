"""Resolve patient entities against real PrimeKG nodes; never invent IDs."""
from __future__ import annotations

import csv
import difflib
import json
from collections import defaultdict
from pathlib import Path

from .fda_api.drug_labels import normalize_name

NODE_FIELDS = ('node_index', 'node_id', 'node_type', 'node_name', 'node_source')
TYPES = {'conditions': {'disease'},
         'symptoms': {'effect/phenotype', 'phenotype', 'effect', 'symptom'},
         'medications': {'drug'}}


def read_nodes(path: Path):
    """Stream either nodes.csv or both endpoints of an edge CSV, as text."""
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        fields = set(reader.fieldnames or [])
        if {'node_id', 'node_name', 'node_source'} <= fields:
            type_field = 'node_type' if 'node_type' in fields else 'type'
            if type_field not in fields:
                raise ValueError('Node catalog needs node_type (or type)')
            for row in reader:
                yield {key: row.get(type_field if key == 'node_type' else key, '')
                       for key in NODE_FIELDS}
        elif {f'{s}_{k}' for s in ('x', 'y') for k in ('id', 'name', 'source', 'type')} <= fields:
            for row in reader:
                for side in ('x', 'y'):
                    yield {f'node_{k}': row.get(f'{side}_{k}', '')
                           for k in ('index', 'id', 'type', 'name', 'source')}
        else:
            raise ValueError('Expected PrimeKG nodes.csv or an edge CSV with x/y IDs and sources')


def node_key(node):
    return node['node_source'], node['node_type'], node['node_id']


class EntityMapper:
    def __init__(self, paths, aliases=None, overrides=None):
        self.nodes = {}
        self.by_name = defaultdict(dict)
        self.by_id = defaultdict(dict)
        for path in paths:
            for node in read_nodes(path):
                if node['node_type'] not in set.union(*TYPES.values()):
                    continue
                if not node['node_id'] or not node['node_source']:
                    continue
                key = node_key(node)
                self.nodes.setdefault(key, node)
                self.by_name[normalize_name(node['node_name'])][key] = node
                self.by_id[(node['node_source'], node['node_id'])][key] = node
        self.aliases = aliases or {}
        self.overrides = overrides or {}

    def resolve(self, item, category):
        name = item.get('drug_name', '') if category == 'medications' else item['name']
        query = normalize_name(name)
        alias = self.aliases.get(category, {}).get(query, {})
        allowed = TYPES[category]
        # Some diagnosed conditions have only a phenotype node (e.g. CKD stage 3).
        # Permit this only through an explicit alias decision and retain node type.
        if category == 'conditions' and alias.get('target_type') in TYPES['symptoms']:
            allowed = {alias['target_type']}
        base = {'query': name, 'status': 'unmapped', 'method': '', 'candidates': [],
                'primekg_id': None, 'primekg_source': None, 'primekg_type': None}
        override = self.overrides.get((category, query))
        if category == 'conditions' and override and override.get('node_type') in TYPES['symptoms']:
            allowed = {override['node_type']}
        source = item.get('primekg_source')
        identifier = item.get('primekg_id')
        if category == 'medications':
            source, identifier = 'DrugBank', item.get('drugbank_id')
        if override:
            source, identifier = override['source'], override['id']
        if identifier:
            candidates = [n for n in self.by_id.get((source, str(identifier)), {}).values()
                          if n['node_type'] in allowed]
            base['candidates'] = candidates
            if len(candidates) == 1:
                # A supplied ID is checked for both existence and name agreement.
                accepted_names = {query}
                if alias.get('kind') == 'synonym':
                    accepted_names.add(normalize_name(alias.get('target', '')))
                if override or normalize_name(candidates[0]['node_name']) in accepted_names:
                    return self._mapped(base, candidates[0], 'reviewed_override' if override
                                        else 'validated_input_id')
                return base | {'status': 'id_name_conflict', 'method': 'input_id'}
            return base | {'status': 'invalid_input_id', 'method': 'input_id'}
        exact = [n for n in self.by_name.get(query, {}).values() if n['node_type'] in allowed]
        if exact:
            base['candidates'] = exact
            return self._mapped(base, exact[0], 'exact_name') if len(exact) == 1 else (
                base | {'status': 'ambiguous', 'method': 'exact_name'})
        alias = self.aliases.get(category, {}).get(query)
        if alias:
            candidates = [n for n in self.by_name.get(normalize_name(alias['target']), {}).values()
                          if n['node_type'] in allowed]
            base.update(candidates=candidates, method='alias', alias=alias)
            if not candidates:
                return base | {'status': 'not_in_catalog',
                               'reason': 'Configured target name is absent from this node catalog.'}
            if len(candidates) == 1 and alias.get('kind') == 'synonym':
                return self._mapped(base, candidates[0], 'synonym')
            if candidates:
                return base | {'status': 'review_required'}
        # Fuzzy suggestions help review only. They never populate primekg_id.
        names = [n for n, nodes in self.by_name.items()
                 if any(v['node_type'] in allowed for v in nodes.values())]
        suggested = difflib.get_close_matches(query, names, n=5, cutoff=0.65)
        base['candidates'] = [n for key in suggested for n in self.by_name[key].values()
                              if n['node_type'] in allowed]
        if base['candidates']:
            base.update(status='review_required', method='fuzzy_suggestion')
        return base

    @staticmethod
    def _mapped(base, node, method):
        return base | {'status': 'mapped', 'method': method,
                       'primekg_id': node['node_id'], 'primekg_source': node['node_source'],
                       'primekg_type': node['node_type'], 'primekg_name': node['node_name'],
                       'primekg_index': node['node_index']}

    def map_patient(self, patient):
        result = json.loads(json.dumps(patient))
        records = []
        for category in TYPES:
            for index, item in enumerate(result.get(category, [])):
                mapping = self.resolve(item, category)
                # Do not let stale or unvalidated source IDs look resolved downstream.
                for key in ('primekg_id', 'primekg_source', 'primekg_type'):
                    item[key] = mapping[key]
                item['primekg_mapping'] = mapping
                records.append({'patient_id': patient['patient_id'], 'category': category,
                                'item_index': index, **mapping})
        return result, records


def load_aliases(path):
    data = json.loads(Path(path).read_text(encoding='utf-8')) if path else {}
    return {category: {normalize_name(k): v for k, v in values.items()}
            for category, values in data.items()}


def load_overrides(path):
    if not path:
        return {}
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    result = {}
    for row in rows:
        if row['category'] not in TYPES or not row['source'] or not row['id'] or not row['reason']:
            raise ValueError('Overrides require category, query, source, id and review reason')
        key = row['category'], normalize_name(row['query'])
        if key in result:
            raise ValueError('Duplicate entity override: ' + str(key))
        result[key] = row
    return result
