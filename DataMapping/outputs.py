"""Stable patient-viewer tables and retrieval-ready full label sections."""
import csv
import hashlib
import html
import json
from pathlib import Path

from .fda_api.drug_labels import RESULT_COLUMNS, TEXT_FIELDS


def write_csv(path, rows, fields):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(fields)))
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def entity_key(row, side):
    return tuple(row[f'{side}_{key}'] for key in ('source', 'id', 'name'))


def export_labels(output, relationships, full, excerpt_chars=1500):
    drugs, candidates, sections, enriched = [], [], [], []
    by_entity = {(d['source'], d['entity_id'], d['name']): d for d in full}
    for drug in full:
        summary = {'lookup_id': drug['lookup_id'], 'entity_source': drug['source'],
                   'entity_id': drug['entity_id'], 'drug_name': drug['name']}
        for api in ('dailymed', 'openfda'):
            result = drug['apis'][api]
            labels = result.get('candidates', [])
            for key in ('status', 'total_reported', 'returned', 'search_truncated', 'error'):
                summary[f'{api}_{key}'] = result.get(key, '')
            summary[f'{api}_setids'] = json.dumps(sorted({c['setid'] for c in labels if c['setid']}))
            for index, label in enumerate(labels, 1):
                candidate_id = f"{drug['lookup_id']}:{api}:{index}"
                row = {'lookup_id': drug['lookup_id'], 'candidate_id': candidate_id,
                       'api': api, 'candidate_number': index, 'setid': label['setid'],
                       'match': label['match'], 'review_required': True,
                       'rxcui': json.dumps(label.get('rxcui', [])),
                       'product_names': json.dumps(label.get('product_names', [])),
                       'title': label.get('title', ''),
                       'route': json.dumps(label.get('route', [])),
                       'manufacturer': json.dumps(label.get('manufacturer', [])),
                       'detail_error': label.get('detail_error', '')}
                for section in TEXT_FIELDS:
                    values = label.get('sections', {}).get(section, [])
                    values = values if isinstance(values, list) else [values]
                    text = '\n\n'.join(values)
                    row[section] = text[:excerpt_chars] if excerpt_chars else text
                    row[section + '_truncated'] = bool(excerpt_chars and len(text) > excerpt_chars)
                    if text:
                        # Cross-source labels can share SetIDs; retain source/version and text hash.
                        digest = hashlib.sha256(text.encode()).hexdigest()
                        sections.append({
                            'section_id': candidate_id + ':' + section,
                            'lookup_id': drug['lookup_id'], 'drug_id': drug['entity_id'],
                            'drug_source': drug['source'], 'drug_name': drug['name'],
                            'api': api, 'setid': label['setid'],
                            'record_id': label.get('record_id', ''),
                            'version': label.get('version', ''),
                            'effective_time': label.get('effective_time', ''),
                            'section': section, 'text': text, 'text_sha256': digest,
                            'review_required': True,
                            'label_url': ('https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid='
                                          + label['setid']),
                            'requests': label.get('requests') or result.get('requests', []),
                        })
                candidates.append(row)
        drugs.append(summary)
    drug_fields = ['lookup_id', 'entity_source', 'entity_id', 'drug_name'] + [
        f'{api}_{key}' for api in ('dailymed', 'openfda') for key in
        ('status', 'total_reported', 'returned', 'search_truncated', 'error', 'setids')]
    candidate_fields = ['lookup_id', 'candidate_id', 'api', 'candidate_number', 'setid',
                        'match', 'review_required', 'rxcui', 'product_names', 'title',
                        'route', 'manufacturer', 'detail_error'] + [
                            k for section in TEXT_FIELDS for k in (section, section + '_truncated')]
    summaries = {d['lookup_id']: d for d in drugs}
    mapped = []
    extra = ['mapping_row_number'] + [f'{s}_{key}' for s in ('x', 'y') for key in
                                    ('lookup_id', 'dailymed_status', 'openfda_status',
                                     'dailymed_setids', 'openfda_setids')]
    original_fields = list(relationships[0])
    if set(original_fields) & set(extra):
        raise ValueError('Input contains generated mapping columns; supply original PrimeKG edges')
    for index, relationship in enumerate(relationships, 1):
        row = dict(relationship, mapping_row_number=index)
        for side in ('x', 'y'):
            drug = by_entity.get(entity_key(row, side)) if row[f'{side}_type'] == 'drug' else None
            summary = summaries[drug['lookup_id']] if drug else {}
            for key in ('lookup_id', 'dailymed_status', 'openfda_status',
                        'dailymed_setids', 'openfda_setids'):
                row[f'{side}_{key}'] = summary.get(key, 'not_drug' if key.endswith('status') else '')
            if drug:
                labels = drug['apis']['openfda'].get('candidates', [])
                preferred = max(labels, key=lambda c: (c.get('match_rank', 0),
                                                       str(c.get('effective_time', ''))), default={})
                flat = dict.fromkeys(RESULT_COLUMNS, '')
                flat.update(preferred.get('fda_columns', {}))
                # Older saved snapshots lack Sayan's pre-flattened columns.
                if preferred and not preferred.get('fda_columns'):
                    flat.update(fda_set_id=preferred.get('setid', ''),
                                fda_label_id=preferred.get('record_id', ''),
                                fda_effective_time=preferred.get('effective_time', ''),
                                fda_route='; '.join(preferred.get('route', [])),
                                fda_manufacturer_name='; '.join(preferred.get('manufacturer', [])),
                                fda_rxcui='; '.join(map(str, preferred.get('rxcui', []))))
                    for field, values in preferred.get('sections', {}).items():
                        flat['fda_' + field] = '\n\n'.join(values if isinstance(values, list) else [values])
                api_result = drug['apis']['openfda']
                status = api_result['status']
                fda_status = ('found' if labels else 'not_found' if status == 'no_results'
                              else status)
                flat.update(fda_status=fda_status,
                            fda_match_type=preferred.get('match', ''),
                            fda_search_query=api_result.get('search_query', ''),
                            fda_total_matches=drug['apis']['openfda'].get('total_reported', ''),
                            fda_error=drug['apis']['openfda'].get('error', ''))
                enriched.append({**relationship, 'drug_side': side, 'drug_name': drug['name'],
                                 'lookup_id': drug['lookup_id'], 'fda_review_required': True, **flat})
        if all(row[f'{s}_type'] != 'drug' for s in ('x', 'y')):
            enriched.append({**relationship, 'drug_side': '', 'drug_name': '', 'lookup_id': '',
                             'fda_review_required': False,
                             **(dict.fromkeys(RESULT_COLUMNS, '') | {'fda_status': 'skipped_no_drug'})})
        mapped.append(row)
    write_csv(output / 'drugs.csv', drugs, drug_fields)
    write_csv(output / 'relationships_mapped.csv', mapped, original_fields + extra)
    write_csv(output / 'label_candidates.csv', candidates, candidate_fields)
    write_csv(output / 'primekg_fda_labels.csv', enriched, original_fields + [
        'drug_side', 'drug_name', 'lookup_id', 'fda_review_required', *RESULT_COLUMNS])
    write_json(output / 'mapping_full.json', full)
    with (output / 'label_sections.jsonl').open('w', encoding='utf-8') as stream:
        for section in sections:
            stream.write(json.dumps(section, ensure_ascii=False) + '\n')
    return {'drugs': len(drugs), 'relationships': len(mapped),
            'label_candidates': len(candidates), 'label_sections': len(sections)}


def write_report(output, manifest, entities):
    counts = manifest['counts']
    statuses = {}
    for entity in entities:
        statuses[entity['status']] = statuses.get(entity['status'], 0) + 1
    lines = ['# Data mapping run', '', f"Generated: {manifest['generated_utc']}", '',
             'Candidate labels require review. Graph edges are source assertions, not validated risks.',
             '', '## Counts', '']
    lines += [f'- {key}: {value}' for key, value in counts.items()]
    lines += ['', '## Patient entity mapping', '']
    lines += [f'- {key}: {value}' for key, value in sorted(statuses.items())]
    lines += ['', '## Entities needing review', '',
              '| Patient | Category | Query | Status |', '|---|---|---|---|']
    for entity in entities:
        if entity['status'] != 'mapped':
            cells = [entity['patient_id'], entity['category'], entity['query'], entity['status']]
            lines.append('| ' + ' | '.join(html.escape(str(c)).replace('|', '&#124;')
                                            for c in cells) + ' |')
    lines += ['', 'See patient_entities.csv for candidate nodes and mapped_patients/ for normalized input.',
              'See manifest.json for source hashes, settings, and completion status.', '']
    (output / 'Mapping_Results_Visualization.md').write_text('\n'.join(lines), encoding='utf-8')
