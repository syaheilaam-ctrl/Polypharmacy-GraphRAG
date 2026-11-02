#!/usr/bin/env python3
"""Map PrimeKG drug nodes to label candidates. Python 3.10+, standard library only."""
import argparse
import base64
import csv
import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

DM = 'https://dailymed.nlm.nih.gov/dailymed/services/v2'
FDA = 'https://api.fda.gov/drug/label.json'
NS = {'h': 'urn:hl7-org:v3'}


def norm(s):
    return ' '.join(re.findall(r'\w+', s.casefold()))


class Client:
    def __init__(self, folder, delay, ttl, refresh):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.delay, self.ttl, self.refresh = delay, ttl, refresh
        self.last = 0
        self.trace = []

    def get(self, url, params=None, xml=False):
        url += ('?' + urllib.parse.urlencode(params)) if params else ''
        key = hashlib.sha256(url.encode()).hexdigest()
        path = self.folder / (key + '.json')
        cached = False
        if path.exists() and not self.refresh and time.time() - path.stat().st_mtime < self.ttl:
            record = json.loads(path.read_text(encoding='utf-8'))
            cached = True
        else:
            for attempt in range(5):
                time.sleep(max(0, self.delay - (time.monotonic() - self.last)))
                self.last = time.monotonic()
                try:
                    req = urllib.request.Request(url, headers={'Accept': '*/*' if xml else 'application/json', 'User-Agent': 'CS6120-PrimeKG-mapper/1.0'})
                    if url.startswith(FDA) and os.getenv('OPENFDA_API_KEY'):
                        token = base64.b64encode((os.environ['OPENFDA_API_KEY'] + ':').encode()).decode()
                        req.add_header('Authorization', 'Basic ' + token)
                    with urllib.request.urlopen(req, timeout=45) as response:
                        status, body = response.status, response.read().decode('utf-8')
                    break
                except urllib.error.HTTPError as e:
                    if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                        retry = e.headers.get('Retry-After', '')
                        time.sleep(min(120, float(retry)) if retry.isdigit() else 2 ** (attempt + 1))
                        continue
                    status, body = e.code, e.read().decode('utf-8', errors='replace')
                    break
                except (urllib.error.URLError, TimeoutError, OSError):
                    if attempt == 4:
                        raise
                    time.sleep(2 ** (attempt + 1))
            record = {'url': url, 'retrieved_utc': datetime.now(timezone.utc).isoformat(), 'http_status': status, 'body': body}
            if status in (200, 404):
                tmp = path.with_suffix('.tmp')
                tmp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
                tmp.replace(path)
        self.trace.append({'url': url, 'retrieved_utc': record['retrieved_utc'], 'cache_hit': cached, 'evidence_file': str(path.resolve()) if path.exists() else '', 'http_status': record['http_status']})
        if record['http_status'] == 404:
            if not xml and 'api.fda.gov' in url:
                error = json.loads(record['body']).get('error', {})
                if error.get('code') != 'NOT_FOUND':
                    raise RuntimeError('Unexpected FDA 404: ' + str(error))
            return None
        if record['http_status'] != 200:
            raise RuntimeError('HTTP ' + str(record['http_status']) + ': ' + record['body'][:200])
        return ET.fromstring(record['body']) if xml else json.loads(record['body'])


def dailymed(client, name, cap):
    found, total = [], 0
    page = 1
    while len(found) < cap:
        data = client.get(DM + '/spls.json', {'drug_name': name, 'name_type': 'both', 'pagesize': min(100, cap-len(found)), 'page': page})
        if not data:
            break
        total = int(data['metadata']['total_elements'])
        found.extend(data.get('data', []))
        if not data.get('data') or len(found) >= total:
            break
        page += 1
    candidates = []
    for item in found:
        c = {'source': 'DailyMed', 'setid': item.get('setid', ''), 'title': item.get('title', ''), 'published_date': item.get('published_date', ''), 'match': 'name_search_candidate_unverified', 'rxcui': [], 'sections': {}}
        candidates.append(c)
        try:
            root = client.get(DM + '/spls/' + urllib.parse.quote(c['setid'], safe='') + '.xml', xml=True)
            if root is None:
                c['detail_error'] = 'Label not found'
                continue
            names = [e.text or '' for e in root.findall('.//h:manufacturedProduct/h:name', NS) + root.findall('.//h:genericMedicine/h:name', NS)]
            c['product_names'] = names
            if any(norm(n) == norm(name) for n in names):
                c['match'] = 'exact_normalized_product_name'
            codes = {'34066-1': 'boxed_warning', '43685-7': 'warnings_and_cautions', '34071-1': 'warnings', '34084-4': 'adverse_reactions', '34073-7': 'drug_interactions', '34070-3': 'contraindications'}
            for sec in root.findall('.//h:section', NS):
                code = sec.find('h:code', NS)
                field = codes.get(code.get('code')) if code is not None else None
                txt = sec.find('h:text', NS)
                if field and txt is not None:
                    c['sections'].setdefault(field, []).append(' '.join(' '.join(txt.itertext()).split()))
            # Only explicitly RxNorm-coded concepts; never interpret unrelated codes as RxCUIs.
            c['rxcui'] = sorted({e.get('code') for e in root.iter() if e.get('codeSystem') == '2.16.840.1.113883.6.88' and e.get('code')})
        except Exception as e:
            c['detail_error'] = str(e)
    return candidates, total


def openfda(client, name, cap):
    # Phrase search is retrieval, not proof of identity; compare returned full names below.
    phrase = name.replace('\\', '\\\\').replace('"', '\\"')
    query = f'openfda.generic_name:"{phrase}" OR openfda.brand_name:"{phrase}"'
    data = client.get(FDA, {'search': query, 'limit': cap, 'skip': 0})
    if not data:
        return [], 0
    candidates = []
    for r in data.get('results', []):
        f = r.get('openfda', {})
        names = f.get('generic_name', []) + f.get('brand_name', [])
        candidates.append({'source': 'openFDA', 'setid': r.get('set_id', ''), 'record_id': r.get('id', ''), 'effective_time': r.get('effective_time', ''), 'product_names': names, 'manufacturer': f.get('manufacturer_name', []), 'route': f.get('route', []), 'rxcui': f.get('rxcui', []), 'match': 'exact_normalized_product_name' if any(norm(n) == norm(name) for n in names) else 'phrase_candidate_unverified', 'sections': {k: r[k] for k in ('boxed_warning', 'warnings', 'warnings_and_cautions', 'adverse_reactions', 'drug_interactions', 'contraindications') if k in r}})
    return candidates, int(data['meta']['results']['total'])


def write_csv(path, fields, rows):
    # Original fields remain verbatim; generated excerpts are bounded separately.
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_markdown_report(output, rows, full):
    """Render saved results without making API calls or selecting products."""
    def safe(value):
        return html.escape(str(value), quote=True).replace('|', '&#124;').replace('`', '&#96;').replace('\r', ' ').replace('\n', ' ')

    def table(headers, values):
        values = list(values)
        return '\n'.join(['| ' + ' | '.join(headers) + ' |',
                          '| ' + ' | '.join(['---'] * len(headers)) + ' |'] +
                         ['| ' + ' | '.join(safe(v) for v in row) + ' |' for row in values])

    apis = ('dailymed', 'openfda')
    candidates = [(d, api, c) for d in full for api in apis
                  for c in d['apis'].get(api, {}).get('candidates', [])]
    lines = ['# PrimeKG drug-label mapping results', '',
             '> Candidate labels require manual review; no exact formulation has been selected.', '',
             '## Run overview', '',
             f'- Report generated (UTC): {datetime.now(timezone.utc).isoformat()}',
             f'- Relationship rows: **{len(rows)}**',
             f'- Unique drug entities: **{len(full)}**',
             f'- Returned candidate records: **{len(candidates)}** across both APIs. Shared SetIDs may occur in both sources.', '',
             '## How the files connect', '', '```mermaid', 'flowchart LR',
             '    A[Input relationships] --> B[Unique drug entities]',
             '    B --> C[DailyMed labels]', '    B --> D[openFDA labels]',
             '    C --> E[Candidate labels and provenance]', '    D --> E',
             '    E --> F[Manual product review]',
             '    B --> G[Lookup IDs joined back to rows]', '```', '',
             'Shared drugs reuse lookup results, which repeat across relationship rows. Disease and protein nodes are not searched.', '',
             '## API coverage', '']
    coverage = []
    for api in apis:
        records = [d['apis'].get(api, {}) for d in full]
        coverage.append([api, sum(bool(a.get('candidates')) for a in records),
                         sum(a.get('status') == 'no_results' for a in records),
                         sum('error' in a.get('status', '') for a in records),
                         sum(bool(a.get('search_truncated')) for a in records)])
    lines += [table(['API', 'Drugs with candidates', 'No results', 'Errors / partial errors', 'Capped searches'], coverage), '',
              'No results refers only to the submitted query. Capped searches returned fewer candidates than the API reported.', '',
              '## Candidate counts by drug', '']
    counts, matches, diagnostics, examples = [], [], [], []
    for d in full:
        counts.append([d['name'], d['entity_id']] +
                      [f"{len(d['apis'].get(a, {}).get('candidates', []))} / {d['apis'].get(a, {}).get('total_reported', 'unknown')}" for a in apis])
        for api in apis:
            a = d['apis'].get(api, {})
            cs = a.get('candidates', [])
            exact = sum(c.get('match') == 'exact_normalized_product_name' for c in cs)
            rx = {str(x) for c in cs for x in c.get('rxcui', [])}
            matches.append([d['name'], api, exact, len(cs) - exact, len(rx), a.get('status', 'unknown')])
            if a.get('error'):
                diagnostics.append([d['name'], api, a['error']])
            for c in cs:
                if c.get('detail_error'):
                    diagnostics.append([d['name'], api, c['detail_error']])
            if cs:
                c = cs[0]
                examples.append([d['name'], api, c.get('setid', ''), c.get('match', '')])
    lines += [table(['Drug', 'PrimeKG ID', 'DailyMed returned / reported', 'openFDA returned / reported'], counts), '',
              '## Matching and identifier evidence', '',
              table(['Drug', 'API', 'Exact normalized names', 'Unverified candidates', 'Distinct supplied RxCUIs', 'Status'], matches), '',
              'Exact normalized names ignore case, punctuation and spacing. They do not establish identical strength, salt, route, manufacturer or formulation. RxCUIs may identify products rather than ingredients. Counts cover returned candidates only.', '',
              '## Original relationships', '',
              table(['Row', 'Source node', 'Relationship', 'Target node'],
                    [[r.get('mapping_row_number', i), r.get('x_name', ''), r.get('relation', ''), r.get('y_name', '')] for i, r in enumerate(rows, 1)]), '']
    if rows:
        lines += ['```mermaid', 'flowchart LR']
        nodes = {}
        for r in rows:
            for side in ('x', 'y'):
                key = tuple(r.get(side + '_' + k, '') for k in ('source', 'type', 'id', 'name'))
                if key not in nodes:
                    nid = 'n' + str(len(nodes))
                    nodes[key] = nid
                    lines.append(f'    {nid}["{safe(r.get(side + "_name", ""))} ({safe(r.get(side + "_type", ""))})"]')
        for r in rows:
            ids = [nodes[tuple(r.get(s + '_' + k, '') for k in ('source', 'type', 'id', 'name'))] for s in ('x', 'y')]
            lines.append(f'    {ids[0]} -->|"{safe(r.get("relation", ""))}"| {ids[1]}')
        lines += ['```', '']
    lines += ['These edges reproduce the input. Label retrieval does not validate an indication, contraindication or specific drug-pair interaction.', '',
              '## Label-section availability', '',
              'Counts show candidate records with extracted text, not counts of clinical risks.', '',
              table(['Section', 'DailyMed candidates with text', 'openFDA candidates with text'],
                    [[s] + [sum(bool(c.get('sections', {}).get(s)) for _, source, c in candidates if source == api) for api in apis]
                     for s in ('boxed_warning', 'warnings', 'warnings_and_cautions', 'adverse_reactions', 'drug_interactions', 'contraindications')]), '',
              'Missing text does not imply absence of risk. CSV excerpts have truncation flags; full extracted sections remain in JSON.', '',
              '## Example candidate provenance', '',
              'One returned candidate per drug/API is shown for navigation, without ranking or selecting a product.', '',
              table(['Drug', 'API', 'Returned SetID', 'Name evidence'], examples), '',
              'Retrieval dates, request URLs, cache usage and raw-response paths are recorded by lookup ID in [mapping_full.json](mapping_full.json).', '',
              '## Errors and partial failures', '',
              table(['Drug', 'API', 'Error'], diagnostics) if diagnostics else 'No API errors or label-detail failures were recorded.', '',
              '## Review and next steps', '',
              '1. Confirm that the input contains all intended relationship rows.',
              '2. Review candidate ingredient, formulation, strength, route and manufacturer.',
              '3. Review no-result names for spelling, synonyms or salt names.',
              '4. Expand capped searches if broader coverage is needed.',
              '5. Join reviewed candidates by lookup ID and assess relationship evidence separately.', '',
              '## Output files', '',
              '- [relationships_mapped.csv](relationships_mapped.csv): original rows and endpoint summaries.',
              '- [drugs.csv](drugs.csv): unique drug lookup summaries.',
              '- [label_candidates.csv](label_candidates.csv): candidate IDs and label excerpts.',
              '- [mapping_full.json](mapping_full.json): complete extracted results and provenance.',
              '- `cache/`: original API responses.', '',
              'Use a Markdown preview with Mermaid support to display diagrams. Tables remain readable without it.', '']
    path = output / 'Mapping_Results_Visualization.md'
    path.write_text('\n'.join(lines), encoding='utf-8')
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path, nargs='?', help='Input relationships CSV (required unless --report-only)')
    p.add_argument('--report-only', action='store_true', help='Generate Markdown from existing output files without API calls')
    p.add_argument('--output', type=Path, default=Path('mapping_output'))
    p.add_argument('--max-candidates', type=int, default=10)
    p.add_argument('--excerpt-chars', type=int, default=1500)
    p.add_argument('--delay', type=float, default=1.0)
    p.add_argument('--cache-hours', type=float, default=168)
    p.add_argument('--refresh', action='store_true')
    args = p.parse_args()
    if args.report_only:
        with (args.output / 'relationships_mapped.csv').open(newline='', encoding='utf-8-sig') as f:
            saved_rows = list(csv.DictReader(f))
        saved_full = json.loads((args.output / 'mapping_full.json').read_text(encoding='utf-8'))
        print('Report: ' + str(write_markdown_report(args.output, saved_rows, saved_full).resolve()))
        return
    if args.input is None:
        p.error('Input CSV is required unless --report-only is used')
    if not 1 <= args.max_candidates <= 100 or not 1 <= args.excerpt_chars <= 10000 or args.delay < .3 or args.cache_hours < 0:
        p.error('Use candidates 1..100, excerpt chars 1..10000, delay >= .3, cache hours >= 0')
    with args.input.open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        required = {f'{s}_{k}' for s in ('x', 'y') for k in ('type', 'id', 'name')}
        if not required.issubset(fields) or len(set(fields)) != len(fields):
            p.error('CSV needs unique headers and x/y_type, x/y_id, x/y_name')
        rows = list(reader)
        if any(None in r or any(v is None for v in r.values()) for r in rows):
            p.error('Malformed CSV row: check quoting and column counts')
    args.output.mkdir(parents=True, exist_ok=True)
    client = Client(args.output / 'cache', args.delay, args.cache_hours*3600, args.refresh)
    entities, lookup = {}, {}
    def key(row, side):
        return (row.get(side+'_source', ''), row[side+'_id'], row[side+'_name'])
    for row in rows:
        for side in ('x', 'y'):
            if row[side+'_type'].strip().casefold() == 'drug':
                entities[key(row, side)] = None
    drug_rows, candidate_rows, full = [], [], []
    for i, entity in enumerate(entities, 1):
        source, eid, name = entity
        uid = f'drug_{i:04d}'
        print(f'[{i}/{len(entities)}] {name}', flush=True)
        result = {'lookup_id': uid, 'source': source, 'entity_id': eid, 'name': name, 'apis': {}}
        for api, fn in [('dailymed', dailymed), ('openfda', openfda)]:
            start = len(client.trace)
            try:
                if not name.strip():
                    raise ValueError('Missing drug name')
                candidates, total = fn(client, name.strip(), args.max_candidates)
                partial = any(c.get('detail_error') for c in candidates)
                status = 'no_results' if not total else ('partial_error_review' if partial else 'candidates_review_required')
                data = {'status': status, 'total_reported': total, 'returned': len(candidates), 'search_truncated': total > len(candidates), 'candidates': candidates}
            except Exception as e:
                data = {'status': 'error', 'error': str(e), 'candidates': []}
            data['requests'] = client.trace[start:]
            result['apis'][api] = data
            for j, c in enumerate(data['candidates'], 1):
                cr = {'lookup_id': uid, 'api': api, 'candidate_number': j, 'setid': c['setid'], 'match': c['match'], 'rxcui': json.dumps(c['rxcui']), 'title_or_names': c.get('title') or json.dumps(c.get('product_names', [])), 'detail_error': c.get('detail_error', '')}
                for section in ('boxed_warning', 'warnings', 'warnings_and_cautions', 'adverse_reactions', 'drug_interactions', 'contraindications'):
                    text = ' '.join(c['sections'].get(section, []))
                    cr[section] = text[:args.excerpt_chars]
                    cr[section+'_truncated'] = len(text) > args.excerpt_chars
                candidate_rows.append(cr)
        lookup[entity] = result
        full.append(result)
        dr = {'lookup_id': uid, 'entity_source': source, 'entity_id': eid, 'drug_name': name}
        for api, d in result['apis'].items():
            for k in ('status', 'total_reported', 'returned', 'search_truncated', 'error'):
                dr[api+'_'+k] = d.get(k, '')
            dr[api+'_setids'] = json.dumps(sorted({c['setid'] for c in d['candidates'] if c['setid']}))
        drug_rows.append(dr)
    extra = ['mapping_row_number'] + [s+'_'+k for s in ('x', 'y') for k in ('lookup_id', 'dailymed_status', 'openfda_status', 'dailymed_setids', 'openfda_setids')]
    if set(fields) & set(extra):
        p.error('Input headers collide with generated mapping columns')
    out = []
    by_uid = {d['lookup_id']: d for d in drug_rows}
    for i, row in enumerate(rows, 1):
        r = dict(row, mapping_row_number=i)
        for s in ('x', 'y'):
            d = lookup.get(key(row, s)) if row[s+'_type'].strip().casefold() == 'drug' else None
            summary = by_uid[d['lookup_id']] if d else {}
            for k in ('lookup_id', 'dailymed_status', 'openfda_status', 'dailymed_setids', 'openfda_setids'):
                r[s+'_'+k] = summary.get(k, 'not_drug' if k.endswith('status') else '')
        out.append(r)
    write_csv(args.output/'relationships_mapped.csv', fields+extra, out)
    write_csv(args.output/'drugs.csv', list(drug_rows[0]) if drug_rows else ['lookup_id'], drug_rows)
    write_csv(args.output/'label_candidates.csv', list(candidate_rows[0]) if candidate_rows else ['lookup_id', 'api'], candidate_rows)
    (args.output/'mapping_full.json').write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding='utf-8')
    report = write_markdown_report(args.output, out, full)
    print(f'Done: {len(rows)} relationships; {len(entities)} unique drug entities. Output: {args.output.resolve()}')
    print(f'Report: {report.resolve()}')


if __name__ == '__main__':
    main()
