"""Real-model development checks, not clinical evaluation or a held-out benchmark."""
import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

from .download_model import DEFAULT_DIR
from .engine import Retriever, write_json
from .patients import retrieve_patient

ROOT = Path(__file__).resolve().parent.parent
CASES = [
    {'query': 'Persistent dry cough', 'drug_id': 'DB00492', 'contains': 'cough'},
    {'query': 'Bleeding risk', 'drug_id': 'DB06605', 'contains': 'bleed'},
    {'query': 'Skin redness and application site reactions from a patch',
     'drug_id': 'DB05271', 'contains': 'application site'},
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, default=ROOT / 'TextRetrieval/output')
    parser.add_argument('--model-dir', type=Path, default=DEFAULT_DIR)
    parser.add_argument('--output', type=Path, default=ROOT / 'TextRetrieval/validation_report.json')
    args = parser.parse_args()
    retriever = Retriever(args.index, args.model_dir)
    report = {'checked_utc': datetime.now(timezone.utc).isoformat(),
              'purpose': 'Development wiring and evidence-discovery checks; not clinical accuracy.',
              'mode': retriever.manifest['settings']['mode'],
              'model': retriever.manifest['model']['source'],
              'build_signature': retriever.manifest['build_signature'],
              'counts': retriever.manifest['counts'], 'checks': []}
    for case in CASES:
        result = retriever.search(case['query'], drugs={('DrugBank', case['drug_id'])}, top_k=5)
        hits = [r for r in result['results'] if case['contains'] in r['text'].lower()]
        best = hits[0] if hits else None
        start = max(0, best['text'].lower().find(case['contains']) - 100) if best else 0
        sources = {}
        if best:
            for location in best['provenance']:
                for origin in location['origins']:
                    sources[(origin['api'], origin['setid'], origin['label_url'])] = {
                        'setid': origin['setid'], 'api': origin['api'], 'url': origin['label_url']}
        report['checks'].append({**case, 'passed': bool(hits),
            'matching_rank': best['rank'] if best else None,
            'score': best['score'] if best else None,
            'chunk_id': best['chunk_id'] if best else None,
            'section': best['section'] if best else None,
            'excerpt': best['text'][start:start + 350] if best else None,
            'sources': list(sources.values())})
    patient_reports = []
    for path in sorted((ROOT / 'Patients/data').glob('patient_*.json')):
        patient = json.loads(path.read_text(encoding='utf-8'))
        result = retrieve_patient(retriever, patient, top_k=5)
        patient_reports.append({'patient_id': patient['patient_id'],
                                'queries': len(result['queries']),
                                'medication_coverage': result['medication_coverage']})
    report['patients'] = patient_reports
    report['passed'] = all(check['passed'] for check in report['checks'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, report)
    print(json.dumps(report, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
