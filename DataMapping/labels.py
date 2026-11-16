"""DailyMed SPL extraction and openFDA candidates using Sayan's match helpers."""
from urllib.parse import quote

from .fda_api.drug_labels import (
    TEXT_FIELDS, OPENFDA_FIELDS, build_search_query, clean_search_term,
    normalize_name, match_rank, flatten_label,
)

DM = 'https://dailymed.nlm.nih.gov/dailymed/services/v2'
FDA = 'https://api.fda.gov/drug/label.json'
NS = {'h': 'urn:hl7-org:v3'}
SECTION_CODES = {
    '34066-1': 'boxed_warning', '43685-7': 'warnings_and_cautions',
    '34071-1': 'warnings', '34072-9': 'precautions',
    '34084-4': 'adverse_reactions', '34073-7': 'drug_interactions',
    '34070-3': 'contraindications', '34067-9': 'indications_and_usage',
    '34068-7': 'dosage_and_administration', '43684-0': 'use_in_specific_populations',
    '34074-5': 'pregnancy', '34088-2': 'overdosage',
    '43679-0': 'mechanism_of_action',
}


def openfda(client, name, cap):
    term = clean_search_term(name)
    if not term:
        raise ValueError('Drug name is empty')
    query = build_search_query(term)
    payload = client.get(FDA, {'search': query, 'limit': cap})
    records = (payload or {}).get('results', [])
    candidates = []
    for label in records:
        fields = label.get('openfda') or {}
        rank, match = match_rank(label, term)
        candidates.append({
            'source': 'openFDA', 'setid': label.get('set_id', ''),
            'record_id': label.get('id', ''), 'version': label.get('version', ''),
            'effective_time': label.get('effective_time', ''),
            'product_names': fields.get('generic_name', []) + fields.get('brand_name', []),
            'manufacturer': fields.get('manufacturer_name', []),
            'route': fields.get('route', []), 'rxcui': fields.get('rxcui', []),
            'metadata': {k: fields.get(k, []) for k in OPENFDA_FIELDS},
            'match': match, 'match_rank': rank, 'review_required': True,
            'sections': {k: label[k] for k in TEXT_FIELDS if label.get(k)},
            'fda_columns': flatten_label(label),
        })
    total = ((payload or {}).get('meta', {}).get('results', {}).get('total', len(records)))
    return candidates, int(total)


def parse_spl(root, item, name):
    candidate = {
        'source': 'DailyMed', 'setid': item.get('setid', ''),
        'title': item.get('title', ''), 'published_date': item.get('published_date', ''),
        'product_names': [], 'route': [], 'manufacturer': [], 'rxcui': [],
        'match': 'name_search_candidate_unverified', 'match_rank': 1,
        'review_required': True, 'sections': {},
    }
    if root is None:
        candidate['detail_error'] = 'Label XML not found'
        return candidate
    paths = ('.//h:manufacturedProduct/h:name', './/h:genericMedicine/h:name')
    candidate['product_names'] = sorted({e.text.strip() for p in paths
                                         for e in root.findall(p, NS) if e.text})
    if any(normalize_name(n) == normalize_name(name) for n in candidate['product_names']):
        candidate.update(match='exact_normalized_product_name', match_rank=5)
    for field, path, attr in (
        ('record_id', 'h:id', 'root'), ('version', 'h:versionNumber', 'value'),
        ('effective_time', 'h:effectiveTime', 'value'),
    ):
        element = root.find(path, NS)
        candidate[field] = element.get(attr, '') if element is not None else ''
    candidate['route'] = sorted({e.get('displayName') or e.get('code', '')
                                 for e in root.findall('.//h:routeCode', NS)})
    candidate['manufacturer'] = sorted({e.text.strip() for e in root.findall(
        './/h:representedOrganization/h:name', NS) if e.text})
    candidate['rxcui'] = sorted({e.get('code') for e in root.iter()
                                if e.get('codeSystem') == '2.16.840.1.113883.6.88'
                                and e.get('code')})
    for section in root.findall('.//h:section', NS):
        code = section.find('h:code', NS)
        text = section.find('h:text', NS)
        field = SECTION_CODES.get(code.get('code')) if code is not None else None
        if field and text is not None:
            content = ' '.join(' '.join(text.itertext()).split())
            if content:
                candidate['sections'].setdefault(field, []).append(content)
    return candidate


def dailymed(client, name, cap):
    found, total, page = [], 0, 1
    while len(found) < cap:
        payload = client.get(DM + '/spls.json', {
            'drug_name': name, 'name_type': 'both',
            'pagesize': min(100, cap - len(found)), 'page': page,
        })
        if not payload:
            break
        total = int(payload['metadata']['total_elements'])
        batch = payload.get('data', [])
        found.extend(batch[:cap - len(found)])
        if not batch or len(found) >= total:
            break
        page += 1
    candidates = []
    halted = False
    for item in found:
        start = len(client.trace)
        if halted:
            candidate = parse_spl(None, item, name)
            candidate['detail_error'] = 'Skipped after fatal DailyMed failure'
            candidates.append(candidate)
            continue
        try:
            root = client.get(DM + '/spls/' + quote(item['setid'], safe='') + '.xml', xml=True)
            candidate = parse_spl(root, item, name)
        except (RuntimeError, ValueError, KeyError) as exc:
            candidate = parse_spl(None, item, name)
            candidate['detail_error'] = str(exc)
            candidate['fatal'] = getattr(exc, 'fatal', False)
            halted = candidate['fatal']
        candidate['requests'] = client.trace[start:]
        candidates.append(candidate)
    return candidates, total


def lookup(client, name, cap, api):
    start = len(client.trace)
    try:
        candidates, total = {'openfda': openfda, 'dailymed': dailymed}[api](client, name, cap)
        partial = any(c.get('detail_error') for c in candidates)
        status = ('partial_error_review' if partial else 'candidates_review_required')
        return {'status': status if candidates else 'no_results', 'total_reported': total,
                'returned': len(candidates), 'search_truncated': total > len(candidates),
                'fatal': any(c.get('fatal', False) for c in candidates),
                'search_query': build_search_query(clean_search_term(name)) if api == 'openfda' else name,
                'candidates': candidates, 'requests': client.trace[start:]}
    except (RuntimeError, ValueError, KeyError) as exc:
        return {'status': 'error', 'error': str(exc), 'candidates': [],
                'fatal': getattr(exc, 'fatal', False),
                'requests': client.trace[start:]}
