"""Map PrimeKG drug labels and patient entities into shared retrieval inputs."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'DataMapping'

from dotenv import load_dotenv

from .mapping.entities import EntityMapper, NODE_FIELDS, load_aliases, load_overrides
from .mapping.outputs import entity_key, export_labels, write_csv, write_json, write_report
from .sources.http import CachedClient
from .sources.labels import lookup
from .sources.primekg import SELECT_MODES, load_rows

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('-i', '--input', type=Path, default=os.getenv('PRIMEKG_CSV') or None)
    parser.add_argument('-o', '--output', type=Path, default=HERE / 'output')
    parser.add_argument('--report-only', action='store_true',
                        help='Regenerate the Markdown report from saved output, without API calls')
    parser.add_argument('-n', '--rows', type=int)
    parser.add_argument('--all-rows', action='store_true', help='No row cap after selection filters')
    parser.add_argument('--start', type=int, default=0)
    parser.add_argument('--end', type=int)
    parser.add_argument('--select', choices=SELECT_MODES, default='unique-drug')
    parser.add_argument('--relations', nargs='+')
    parser.add_argument('--nodes', type=Path, help='Full PrimeKG nodes CSV or full edge CSV for entity IDs')
    parser.add_argument('--patients', type=Path, default=ROOT / 'Patients' / 'data',
                        help='Patient JSON file or directory')
    parser.add_argument('--aliases', type=Path, default=HERE / 'aliases.json')
    parser.add_argument('--overrides', type=Path, help='Reviewed entity decisions; see example CSV')
    parser.add_argument('--max-candidates', type=int, default=10)
    parser.add_argument('--excerpt-chars', '--max-chars', type=int, default=1500,
                        help='CSV excerpt limit; 0 keeps full text. JSON always keeps full sections.')
    parser.add_argument('--delay', type=float, default=1.0)
    parser.add_argument('--cache-hours', type=float, default=168)
    parser.add_argument('--cache-dir', type=Path)
    parser.add_argument('--refresh', action='store_true')
    parser.add_argument('--offline', action='store_true', help='Use cached responses only')
    parser.add_argument('--saved-labels', type=Path,
                        help='Reuse a previous mapping_full.json snapshot without re-querying those drugs')
    parser.add_argument('--skip-labels', action='store_true', help='Only map entities and relationships')
    parser.add_argument('-v', '--verbose', action='store_true')
    args = parser.parse_args(argv)
    if args.input is None and not args.report_only:
        parser.error('Supply --input kg.csv or set PRIMEKG_CSV in DataMapping/.env')
    if args.rows is not None and args.all_rows:
        parser.error('--rows and --all-rows are mutually exclusive')
    if args.rows is not None and args.rows < 1:
        parser.error('--rows must be positive')
    if args.rows is None and args.end is None and not args.all_rows:
        args.rows = 20
    if args.start < 0 or (args.end is not None and args.end < args.start):
        parser.error('Require 0 <= start <= end')
    if not 1 <= args.max_candidates <= 100:
        parser.error('--max-candidates must be 1..100')
    if args.excerpt_chars < 0 or args.delay < 0.3 or args.cache_hours < 0:
        parser.error('Require excerpt-chars >= 0, delay >= 0.3, cache-hours >= 0')
    if args.offline and args.refresh:
        parser.error('--offline and --refresh are mutually exclusive')
    return args


def fingerprint(path):
    path = Path(path).resolve()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return {'path': str(path), 'sha256': digest.hexdigest(), 'bytes': path.stat().st_size}


def run(args):
    frame = load_rows(args.input, n=args.rows, select=args.select,
                      relations=args.relations, start=args.start, end=args.end)
    if frame.empty:
        raise ValueError('No PrimeKG rows matched the requested selection')
    if 'kg_row' in frame.columns:
        raise ValueError('Input already contains kg_row; use original PrimeKG edge data')
    relationships = [{'kg_row': str(index), **row.to_dict()} for index, row in frame.iterrows()]
    files = ([args.patients] if args.patients.is_file()
             else sorted(args.patients.glob('patient_*.json')))
    if not files:
        raise ValueError('No patient files found: ' + str(args.patients))
    patients = [json.loads(p.read_text(encoding='utf-8')) for p in files]
    patient_ids = [p['patient_id'] for p in patients]
    if len(set(patient_ids)) != len(patient_ids):
        raise ValueError('Duplicate patient_id values')
    node_paths = [args.nodes or args.input]
    mapper = EntityMapper(node_paths, load_aliases(args.aliases), load_overrides(args.overrides))
    mapped_patients, entity_records = [], []
    for patient in patients:
        mapped, records = mapper.map_patient(patient)
        mapped_patients.append(mapped)
        entity_records.extend(records)
    # Fingerprint inputs before writing: offline rebuilds may read the previous outputs.
    inputs = {'relationships': fingerprint(args.input),
              'node_catalog': fingerprint(node_paths[0]),
              'patients': [fingerprint(p) for p in files], 'aliases': fingerprint(args.aliases)}
    if args.saved_labels:
        inputs['saved_labels'] = fingerprint(args.saved_labels)
    if args.overrides:
        inputs['overrides'] = fingerprint(args.overrides)
    saved = {}
    if args.saved_labels:
        for drug in json.loads(args.saved_labels.read_text(encoding='utf-8')):
            saved[(drug['source'], drug['entity_id'], drug['name'])] = drug
    entities = {}
    for row in relationships:
        for side in ('x', 'y'):
            if row[f'{side}_type'] == 'drug':
                entities[entity_key(row, side)] = None
    # Patient drugs also get labels even if row selection did not include their edges.
    for patient in mapped_patients:
        for medication in patient.get('medications', []):
            mapping = medication['primekg_mapping']
            if mapping['status'] == 'mapped':
                key = (mapping['primekg_source'], mapping['primekg_id'], mapping['primekg_name'])
                entities[key] = None
    args.output.mkdir(parents=True, exist_ok=True)
    full = []
    interrupted = False
    blocked_apis = {}
    with CachedClient(args.cache_dir or args.output / 'cache',
                      api_key=os.getenv('OPENFDA_API_KEY'), delay=args.delay,
                      cache_hours=args.cache_hours, refresh=args.refresh, offline=args.offline) as client:
        for index, (source, identifier, name) in enumerate(entities, 1):
            uid = 'drug_' + hashlib.sha256(json.dumps([source, identifier, name]).encode()).hexdigest()[:16]
            drug = {'lookup_id': uid, 'source': source, 'entity_id': identifier, 'name': name, 'apis': {}}
            logging.info('[%d/%d] %s', index, len(entities), name)
            imported = saved.get((source, identifier, name))
            try:
                for api in ('openfda', 'dailymed'):
                    if args.skip_labels:
                        result = {'status': 'skipped', 'candidates': [], 'requests': []}
                    elif imported and api in imported['apis']:
                        result = json.loads(json.dumps(imported['apis'][api]))
                        result['imported_from'] = str(args.saved_labels.resolve())
                        result['returned'] = len(result['candidates'])
                    elif api in blocked_apis:
                        result = {'status': 'error', 'error': 'Skipped after fatal API failure: '
                                  + blocked_apis[api], 'candidates': [], 'requests': []}
                    else:
                        result = lookup(client, name, args.max_candidates, api)
                        if result.get('fatal'):
                            blocked_apis[api] = result.get('error', 'Label detail requests failed')
                    drug['apis'][api] = result
            except KeyboardInterrupt:
                interrupted = True
                for api in ('openfda', 'dailymed'):
                    drug['apis'].setdefault(api, {'status': 'interrupted', 'candidates': [], 'requests': []})
            full.append(drug)
            if interrupted:
                # Explicitly include unfinished drugs so relationships retain lookup statuses.
                for rest in list(entities)[index:]:
                    rest_uid = 'drug_' + hashlib.sha256(json.dumps(list(rest)).encode()).hexdigest()[:16]
                    full.append({'lookup_id': rest_uid, 'source': rest[0], 'entity_id': rest[1],
                                 'name': rest[2], 'apis': {api: {'status': 'interrupted',
                                 'candidates': [], 'requests': []} for api in ('openfda', 'dailymed')}})
                break
        counts = export_labels(args.output, relationships, full, args.excerpt_chars)
        requests_made = client.request_count
    mapped_dir = args.output / 'mapped_patients'
    mapped_dir.mkdir(exist_ok=True)
    mapped_names = []
    for index, patient in enumerate(mapped_patients, 1):
        name = f'patient_{index:03d}.json'
        write_json(mapped_dir / name, patient)
        mapped_names.append(name)
    entity_fields = ['patient_id', 'category', 'item_index', 'query', 'status', 'method',
                     'primekg_id', 'primekg_source', 'primekg_type', 'primekg_name',
                     'primekg_index', 'candidates', 'alias', 'reason']
    entity_rows = [{key: json.dumps(record[key], ensure_ascii=False)
                    if isinstance(record.get(key), (dict, list)) else record.get(key, '')
                    for key in entity_fields} for record in entity_records]
    write_csv(args.output / 'patient_entities.csv', entity_rows, entity_fields)
    write_csv(args.output / 'nodes.csv', list(mapper.nodes.values()), NODE_FIELDS)
    failures = sum(result['status'] in ('error', 'partial_error_review', 'interrupted')
                   for drug in full for result in drug['apis'].values())
    counts.update(patients=len(patients), patient_entities=len(entity_records),
                  mapped_entities=sum(r['status'] == 'mapped' for r in entity_records),
                  entities_needing_review=sum(r['status'] != 'mapped' for r in entity_records),
                  api_failures=failures, network_requests=requests_made)
    manifest = {'schema_version': 1, 'generated_utc': datetime.now(timezone.utc).isoformat(),
                'status': 'interrupted' if interrupted else ('partial' if failures else 'complete'),
                'counts': counts, 'inputs': inputs,
                'settings': {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
                'mapped_patient_files': mapped_names,
                'notes': ['Label candidates require product review; ranked labels are suggestions.',
                          'Unmapped, ambiguous and broader matches are not accepted entity IDs.',
                          'Node mapping scans the node catalog independently of edge-row selection.']}
    write_json(args.output / 'manifest.json', manifest)
    write_report(args.output, manifest, entity_records)
    logging.info('Saved %s', args.output.resolve())
    return 130 if interrupted else (1 if failures else 0)


def main(argv=None):
    load_dotenv(HERE / '.env')
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    logging.getLogger('urllib3').setLevel(logging.WARNING)
    try:
        if args.report_only:
            manifest = json.loads((args.output / 'manifest.json').read_text(encoding='utf-8'))
            with (args.output / 'patient_entities.csv').open(encoding='utf-8-sig', newline='') as stream:
                records = list(csv.DictReader(stream))
            write_report(args.output, manifest, records)
            return 0
        return run(args)
    except (OSError, ValueError, KeyError) as exc:
        logging.error('%s', exc)
        return 2


if __name__ == '__main__':
    sys.exit(main())
