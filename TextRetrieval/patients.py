"""Patient queries use observed input, never graph paths or risk-answer notes."""
import re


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
