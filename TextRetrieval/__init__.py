# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline: Model setup and patient queries for text and combined retrieval.
# Output: Downloaded model files; in-memory patient query results and coverage.
"""Our shared model settings and patient queries."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import sys

# Local embedding model
DEFAULT_MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
DEFAULT_REVISION = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
DEFAULT_DIR = Path(__file__).resolve().parent / 'models' / 'all-MiniLM-L6-v2'


def download_model(argv=None):
    from huggingface_hub import HfApi, snapshot_download
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--revision', help='Defaults to the tested MiniLM commit (main for other models)')
    parser.add_argument('--output', type=Path, default=DEFAULT_DIR)
    args = parser.parse_args(argv)
    marker = args.output / 'retrieval_model_source.json'
    if marker.exists():
        source = json.loads(marker.read_text(encoding='utf-8'))
        if source['model_id'] != args.model:
            parser.error('This folder holds a different model; use another --output folder')
        if args.revision and args.revision not in {source['revision'], 'main'}:
            parser.error('Use a new --output folder for a different model revision')
        # Never silently mix different weight revisions in one directory.
        revision = source['revision']
    else:
        requested = args.revision or (DEFAULT_REVISION if args.model == DEFAULT_MODEL else 'main')
        revision = HfApi().model_info(args.model, revision=requested).sha
    snapshot_download(repo_id=args.model, revision=revision, local_dir=args.output,
                      allow_patterns=['*.json', '*.txt', '*.safetensors', '*.model'],
                      ignore_patterns=['onnx/*', 'openvino/*'])
    source = {'model_id': args.model, 'revision': revision,
              'downloaded_utc': datetime.now(timezone.utc).isoformat()}
    marker.write_text(json.dumps(source, indent=2) + '\n', encoding='utf-8')
    print(f'Saved {args.model} @ {revision} to {args.output}')


# Focused patient queries
def normalize(value):
    return ' '.join(re.findall(r'\w+', value.casefold()))


def retrieve_patient(retriever, patient, *, top_k=5, min_score=None):
    output = {'patient_id': patient['patient_id'], 'mode': retriever.manifest['settings']['mode'],
              'index_signature': retriever.manifest['build_signature'], 'queries': [],
              'medication_coverage': [],
              'note': 'Retrieved passages are evidence candidates, not diagnosed medication risks.'}
    catalog = {(c['drug_source'], c['drug_id']) for c in retriever.chunks}
    name_keys = {}
    for chunk in retriever.chunks:
        name_keys.setdefault(normalize(chunk['drug_name']), set()).add((chunk['drug_source'], chunk['drug_id']))
    medications = patient.get('medications', [])
    for medication in medications:
        mapping = medication.get('primekg_mapping')
        key = None
        if mapping:
            if mapping['status'] == 'mapped':
                key = (mapping['primekg_source'], mapping['primekg_id'])
        elif medication.get('drugbank_id'):
            key = ('DrugBank', medication['drugbank_id'])
        else:
            candidates = name_keys.get(normalize(medication['drug_name']), set())
            if len(candidates) == 1:
                key = next(iter(candidates))
        covered = key in catalog if key else False
        output['medication_coverage'].append({'drug_name': medication['drug_name'],
            'drug_source': key[0] if key else None, 'drug_id': key[1] if key else None,
            'status': 'indexed' if covered else 'no_indexed_label_evidence'})
        if not covered:
            continue
        # One focus per query avoids a long patient summary overwhelming the model.
        focuses = [('symptom', s['name']) for s in patient.get('symptoms', [])]
        focuses += [('condition', c['name']) for c in patient.get('conditions', [])]
        focuses += [('lab', f"{lab['test']}: {lab['value']} {lab.get('unit', '')}")
                    for lab in patient.get('labs', [])]
        others = [m['drug_name'] for m in medications if m is not medication]
        focuses.append(('interactions', 'Drug interactions with ' + ', '.join(others)
                        if others else 'Drug interactions and warnings'))
        seen = set()
        for category, focus in focuses:
            query = (f"{focus}. Medication: {medication['drug_name']} {medication.get('route', '')}. "
                     'Drug label warnings, precautions and adverse reactions.')
            if query in seen:
                continue
            seen.add(query)
            result = retriever.search(query, top_k=top_k, drugs={key}, min_score=min_score)
            result.update(category=category, focus=focus, drug_name=medication['drug_name'],
                          drug_source=key[0], drug_id=key[1])
            output['queries'].append(result)
    return output

# GraphRetrieval still imports these module names. Both use the functions above.
sys.modules[__name__ + '.download_model'] = sys.modules[__name__]
sys.modules[__name__ + '.patients'] = sys.modules[__name__]
