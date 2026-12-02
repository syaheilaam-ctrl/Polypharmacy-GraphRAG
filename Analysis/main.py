# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline: Saved retrieval packages and entity mappings to cited extractive reports.
# Output: analysis.json, patient_reports.txt, entity_linking.csv, and review templates.
"""Offline analysis; no model, database, or additional dependencies required."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = ('text_only', 'graph_only', 'combined')
LIMITATION = ('Extractive evidence candidates, not diagnoses or causal risk verdicts. '
              'Label candidates are unreviewed; graph and label evidence may share sources.')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def read_rows(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_rows(path, rows, fields):
    with Path(path).open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def analyze(combined, mappings, contexts=None):
    reports, review = [], []
    patients = combined['patients']
    ids = [p['patient_id'] for p in patients]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError('Retrieval patient IDs must be nonempty and unique')
    for patient in patients:
        pid, evidence = patient['patient_id'], patient['evidence']
        linked = [r for r in mappings if r['patient_id'] == pid]
        if not linked:
            raise ValueError(f'No entity mappings for {pid}')
        context = (contexts or {}).get(pid, {})
        if contexts is not None:
            if not context:
                raise ValueError(f'Missing original patient context for {pid}')
            for row in linked:
                item = context[row['category']][int(row['item_index'])]
                name = item.get('drug_name') if row['category'] == 'medications' else item['name']
                if name != row['query']:
                    raise ValueError(f'Stale entity mapping for {pid}: {row["query"]}')
        for arm in ARMS:
            package = patient['packages'][arm]
            handles = package['items']
            if len(handles) != len(set(handles)):
                raise ValueError(f'Duplicate evidence handle in {pid}/{arm}')
            if package['tokens'] > patient['budget_tokens']:
                raise ValueError(f'Token budget exceeded in {pid}/{arm}')
            claims = []
            for handle in handles:
                item = evidence[handle]  # Unknown references are errors, never silently dropped.
                kind = item['kind']
                if kind not in {'graph_fact', 'label_passage'}:
                    raise ValueError(f'Unsupported evidence kind: {kind}')
                if arm == 'text_only' and kind != 'label_passage':
                    raise ValueError('Graph evidence leaked into text-only arm')
                if arm == 'graph_only' and kind != 'graph_fact':
                    raise ValueError('Text evidence leaked into graph-only arm')
                text = item['text']
                if not text.strip():
                    raise ValueError(f'Empty evidence text: {pid}/{handle}')
                provenance = item.get('provenance') if kind == 'graph_fact' else item.get('labels')
                claims.append({'citation': handle, 'kind': kind, 'text': text,
                               'provenance': provenance or [],
                               'drug': item.get('drug'), 'drugs': item.get('drugs', []),
                               'template': item.get('template'), 'section': item.get('section'),
                               'match': item.get('match'), 'chunk_id': item.get('chunk_id'),
                               'review_required': kind == 'label_passage' and any(
                                   label.get('review_required', True) for label in item.get('labels', []))})
                review.append({'patient_id': pid, 'arm': arm, 'citation': handle,
                               'relevant': '', 'supports_patient_risk': '', 'reviewer': '', 'reason': ''})
            reports.append({'patient_id': pid, 'arm': arm, 'method': 'extractive_baseline',
                            'mode': patient['mode'], 'tokens': package['tokens'],
                            'budget_tokens': patient['budget_tokens'], 'omitted': package['omitted'],
                            'claims': claims, 'mapping_gaps': [r for r in linked if r['status'] != 'mapped'],
                            'patient_context': context,
                            'coverage': patient['coverage'], 'limitations': LIMITATION})
    return reports, review


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--retrieval', type=Path, default=ROOT / 'GraphRetrieval/output/combined_all_patients.json')
    parser.add_argument('--entities', type=Path, default=ROOT / 'DataMapping/output/patient_entities.csv')
    parser.add_argument('--patients', type=Path, default=ROOT / 'Patients/data')
    parser.add_argument('--output', type=Path, default=ROOT / 'Analysis/output')
    args = parser.parse_args(argv)
    mappings = read_rows(args.entities)
    patient_paths = sorted(args.patients.glob('patient_*.json'))
    contexts = {}
    for path in patient_paths:
        patient = read_json(path)
        if patient['patient_id'] in contexts:
            raise ValueError('Duplicate original patient ID')
        # Exclude free-text notes that suggest the expected explanation.
        contexts[patient['patient_id']] = {k: v for k, v in patient.items() if k not in {'notes', 'name'}}
    reports, review = analyze(read_json(args.retrieval), mappings, contexts)
    args.output.mkdir(parents=True, exist_ok=True)
    sources = {str(p.relative_to(ROOT) if p.is_relative_to(ROOT) else p): digest(p)
               for p in [args.retrieval.resolve(), args.entities.resolve()] + [p.resolve() for p in patient_paths]}
    audit = {'occurrences': len(mappings), 'mapped': sum(r['status'] == 'mapped' for r in mappings),
             'statuses': dict(Counter(r['status'] for r in mappings)),
             'methods': dict(Counter(r['method'] for r in mappings)),
             'note': 'Coverage is not accuracy. Source, type, and ID together identify the target.'}
    write_json(args.output / 'analysis.json', {'schema_version': 1, 'sources_sha256': sources,
                                             'entity_linking': audit, 'reports': reports})
    write_rows(args.output / 'entity_linking.csv', mappings, list(mappings[0]))
    # Templates are disposable outputs. Keep completed reviews in Evaluation/input/.
    write_rows(args.output / 'evidence_review_template.csv', review, list(review[0]))
    text = ['POLYPHARMACY EVIDENCE ANALYSIS', LIMITATION, '',
            f"Entity mapping coverage: {audit['mapped']}/{audit['occurrences']} occurrences (not accuracy)."]
    for report in reports:
        text += ['', f"{report['patient_id']} / {report['arm']} / {report['tokens']} tokens",
                 'Observed context: ' + json.dumps(report['patient_context'], ensure_ascii=False),
                 'Mapping gaps: ' + ', '.join(r['query'] for r in report['mapping_gaps'])]
        for claim in report['claims']:
            text += [f"[{claim['citation']}] {claim['text']}",
                     'Source: ' + json.dumps(claim['provenance'], ensure_ascii=False)]
    (args.output / 'patient_reports.txt').write_text('\n'.join(text) + '\n', encoding='utf-8')
    topic = [
        'LINKING TEXT TO MEDICAL IDS: PROJECT NOTES',
        'PrimeKG joins biomedical resources as typed nodes and relationships. Node IDs belong to source ontologies; node_index is a graph-local index.',
        'Our keys retain source, type, and ID. DrugBank drug nodes, MONDO disease nodes, HPO phenotypes, and MONDO_grouped nodes cannot be treated as one numeric ID space.',
        'Entity linking chooses a catalog concept for a mention; it does not diagnose a patient or approve a drug-label product.',
        f"Observed mapping coverage: {audit['mapped']}/{audit['occurrences']} occurrences; this is not accuracy.",
        '', 'Examples from the actual mapping:']
    for row in mappings:
        if row['category'] != 'medications':
            topic.append(f"{row['patient_id']} | {row['query']} -> "
                         f"{row['primekg_source']}:{row['primekg_id']} ({row['primekg_type']}) | "
                         f"{row['status']}/{row['method']} | {row.get('alias', '')}")
    topic += ['',
        'Discussion: lay/clinical synonyms; stage-specific disease versus phenotype typing; grouped disease IDs; missing concepts; ingredient versus formulation; loss of site, persistence, dose, route, and timing during normalization.',
        'Original structured context is preserved in analysis.json; answer-bearing free-text notes are excluded. Broader concepts and fuzzy suggestions require review rather than automatic acceptance.',
        'Dizziness on standing is left unresolved; inferring orthostatic hypotension would convert a symptom into a diagnosis. Lepirudin illustrates valid entity identity without indexed label coverage.',
        'Evaluation compares exact surface names with saved ID/alias/type-aware mapping using an author-created development reference. Repeated mentions and alias overlap prevent generalization claims.',
        'Primary source: https://doi.org/10.1038/s41597-023-01960-3',
        'Official implementation: https://github.com/mims-harvard/PrimeKG']
    (args.output / 'entity_linking_notes.txt').write_text('\n'.join(topic) + '\n', encoding='utf-8')
    print(f"Analysis: {len(reports)} reports; mapped {audit['mapped']}/{audit['occurrences']} entities.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
