# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline: PrimeKG and label sources to mapped patient/evidence files.
# Output: CSV/JSON/JSONL, mapped patients, manifest, and mapping summary in output/.
"""Our data mapping pipeline: sources, entity matching, exports, and command."""
from __future__ import annotations

import argparse
import base64
import csv
import difflib
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import urlopen

import pandas as pd
import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util import Retry


# Label fields and drug-name matching
DAILYMED_URL = "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid="

# Name fields searched (OR-ed together) for each drug.
SEARCH_FIELDS = ("openfda.generic_name", "openfda.brand_name", "openfda.substance_name")


# Short metadata from the label's "openfda" block. Each becomes an fda_<name> column.
OPENFDA_FIELDS = (
    "brand_name",
    "generic_name",
    "substance_name",
    "manufacturer_name",
    "product_type",
    "route",
    "application_number",
    "rxcui",
    "unii",
    "pharm_class_epc",
    "pharm_class_moa",
)



TEXT_FIELDS = (
    "boxed_warning",
    "warnings_and_cautions",
    "warnings",
    "precautions",
    "contraindications",
    "indications_and_usage",
    "dosage_and_administration",
    "adverse_reactions",
    "drug_interactions",
    "use_in_specific_populations",
    "pregnancy",
    "overdosage",
    "mechanism_of_action",
    "purpose",
    "do_not_use",
    "ask_doctor",
    "stop_use",
)


RESULT_COLUMNS = (
    "fda_status",
    "fda_match_type",
    "fda_total_matches",
    "fda_search_query",
    "fda_error",
    "fda_label_id",
    "fda_set_id",
    "fda_version",
    "fda_effective_time",
    "fda_dailymed_url",
    *(f"fda_{name}" for name in OPENFDA_FIELDS),
    *(f"fda_{name}" for name in TEXT_FIELDS),
)


# Search helpers

_UNSAFE_CHARS = re.compile(r"[^\w\s\-.,']")  # anything that could break a quoted phrase
_NON_WORD = re.compile(r"[\W_]+")


def clean_search_term(name: str) -> str:
    """Make a name safe inside a quoted openFDA phrase (drops quotes, brackets, colons...)."""
    return " ".join(_UNSAFE_CHARS.sub(" ", name).split())


def build_search_query(term: str) -> str:
    """openfda.generic_name:"x" OR openfda.brand_name:"x" OR openfda.substance_name:"x" """
    return " OR ".join(f'{name}:"{term}"' for name in SEARCH_FIELDS)


def normalize_name(name: str) -> str:
    """Lower-case and turn punctuation into single spaces, for comparing names."""
    return " ".join(_NON_WORD.sub(" ", name.casefold()).split())


def match_rank(label: dict[str, Any], term: str) -> tuple[int, str]:
    """Score how well a label matches the searched name (higher is better)."""
    name = normalize_name(term)
    openfda = label.get("openfda") or {}
    generic = [normalize_name(v) for v in _as_list(openfda.get("generic_name"))]
    substance = [normalize_name(v) for v in _as_list(openfda.get("substance_name"))]
    brand = [normalize_name(v) for v in _as_list(openfda.get("brand_name"))]
    single_ingredient = len(substance) <= 1

    if name in generic:
        return 5, "exact_generic_name"
    if single_ingredient and name in substance:
        return 4, "exact_substance_name"
    if name in brand:
        return 3, "exact_brand_name"
    if single_ingredient and any(v.startswith(name + " ") for v in generic + substance):
        return 2, "salt_or_variant"  # e.g. "metformin hydrochloride" for "Metformin"
    return 1, "partial_or_combination"  # e.g. a combination product containing the drug


# --- Flattening a label into CSV columns


def flatten_label(label: dict[str, Any], max_text_chars: int | None = None) -> dict[str, str]:
    """Turn one label record into flat fda_* columns."""
    openfda = label.get("openfda") or {}
    set_id = str(label.get("set_id", ""))
    fields = {
        "fda_label_id": str(label.get("id", "")),
        "fda_set_id": set_id,
        "fda_version": str(label.get("version", "")),
        "fda_effective_time": _format_date(str(label.get("effective_time", ""))),
        "fda_dailymed_url": f"{DAILYMED_URL}{set_id}" if set_id else "",
    }
    for name in OPENFDA_FIELDS:
        fields[f"fda_{name}"] = _join_unique(openfda.get(name))
    for name in TEXT_FIELDS:
        fields[f"fda_{name}"] = _join_text(label.get(name), max_text_chars)
    return fields


def _as_list(value: Any) -> list[str]:
    """openFDA returns most fields as lists of strings; accept a bare value too."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _join_unique(value: Any) -> str:
    """["ORAL", "ORAL"] -> "ORAL"; ["A", "B"] -> "A; B" """
    return "; ".join(dict.fromkeys(v.strip() for v in _as_list(value) if v.strip()))


def _join_text(value: Any, max_chars: int | None) -> str:
    """Collapse the irregular whitespace in label text and keep paragraphs apart."""
    paragraphs = (" ".join(p.split()) for p in _as_list(value))
    text = "\n\n".join(p for p in paragraphs if p)
    if max_chars and len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def _format_date(yyyymmdd: str) -> str:
    """20240131 -> 2024-01-31 (anything else is returned unchanged)."""
    if len(yyyymmdd) == 8 and yyyymmdd.isdigit():
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"
    return yyyymmdd


# PrimeKG row selection
## Read selected rows from PrimeKG's kg.csv.



logger = logging.getLogger(__name__)

DRUG_TYPE = "drug"
REQUIRED_COLUMNS = ("relation", "x_type", "x_name", "x_id", "x_source",
                    "y_type", "y_name", "y_id", "y_source")

# The 30 relation types in the Dataverse release of kg.csv. Rows involving drugs
# use: indication, contraindication, off-label use, drug_protein, drug_drug, drug_effect.

KNOWN_RELATIONS = frozenset({
    "anatomy_anatomy", "anatomy_protein_absent", "anatomy_protein_present",
    "bioprocess_bioprocess", "bioprocess_protein", "cellcomp_cellcomp",
    "cellcomp_protein", "contraindication", "disease_disease",
    "disease_phenotype_negative", "disease_phenotype_positive", "disease_protein",
    "drug_drug", "drug_effect", "drug_protein", "exposure_bioprocess",
    "exposure_cellcomp", "exposure_disease", "exposure_exposure", "exposure_molfunc",
    "exposure_protein", "indication", "molfunc_molfunc", "molfunc_protein",
    "off-label use", "pathway_pathway", "pathway_protein", "phenotype_phenotype",
    "phenotype_protein", "protein_protein",
})

# How rows are chosen:
#   first        the first N rows of the file, whatever they contain
#   drug         the first N rows that involve a drug
#   unique-drug  like "drug", but each row must bring in a drug not seen yet
SELECT_MODES = ("first", "drug", "unique-drug")

# Read everything as text so IDs keep their exact form and nothing turns into NaN.
_READ_OPTIONS = {"dtype": str, "keep_default_na": False}
_CHUNK_ROWS = 200_000
_PROGRESS_EVERY_ROWS = 1_000_000


def load_rows(
    path: str | Path,
    n: int | None = 20,
    select: str = "unique-drug",
    relations: Collection[str] | None = None,
    start: int = 0,
    end: int | None = None,
    chunk_rows: int = _CHUNK_ROWS,
) -> pd.DataFrame:
    # Return up to `n` rows of kg.csv, chosen as described for SELECT_MODES.

    # Row numbers are 0-based positions in kg.csv (header not counted), the same
    # numbers as the `kg_row` output column and the index of the returned DataFrame.
    # Only rows from `start` to `end` (both included) are considered; `end=None`
    # means "to the end of the file". `n=None` means no limit on how many rows are
    # returned. If `relations` is given, only rows with one of those relation types
    # are considered.

    path = Path(path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"PrimeKG CSV not found: {path}")
    if n is not None and n < 1:
        raise ValueError("n must be at least 1")
    if start < 0:
        raise ValueError("start can't be negative")
    if end is not None and end < start:
        raise ValueError(f"end ({end}) can't be before start ({start})")
    if select not in SELECT_MODES:
        raise ValueError(f"select must be one of {SELECT_MODES}, not {select!r}")
    relations = set(relations or ())
    if unknown := relations - KNOWN_RELATIONS:
        logger.warning("Not a relation type in kg.csv: %s", ", ".join(sorted(unknown)))

    picked: list[pd.DataFrame] = []
    picked_count = 0
    scanned = 0
    seen_drugs: set[str] = set()
    columns: list[str] = []
    next_progress_log = _PROGRESS_EVERY_ROWS
    limit = "" if n is None else f"/{n}"

    read_until = None if end is None else end + 1


    with pd.read_csv(path, chunksize=chunk_rows, nrows=read_until, **_READ_OPTIONS) as reader:
        for chunk in reader:
            if not columns:
                _check_columns(chunk, path)
                columns = list(chunk.columns)
            scanned += len(chunk)

            in_range = chunk[chunk.index >= start]
            hits = _matching_rows(in_range, select, relations, seen_drugs)
            if n is not None:
                hits = hits.head(n - picked_count)
            if not hits.empty:
                picked.append(hits)
                picked_count += len(hits)
                if select == "unique-drug":
                    seen_drugs.update(primary_drug_names(hits))
            if n is not None and picked_count >= n:
                break
            if scanned >= next_progress_log:
                logger.info("Scanned %s rows, %d%s selected so far...", f"{scanned:,}", picked_count, limit)
                next_progress_log += _PROGRESS_EVERY_ROWS

    logger.info("Scanned %s rows of %s and selected %d.", f"{scanned:,}", path.name, picked_count)
    if not picked:
        return pd.DataFrame(columns=columns)
    return pd.concat(picked)


def _matching_rows(
    chunk: pd.DataFrame, select: str, relations: set[str], seen_drugs: set[str]
) -> pd.DataFrame:

    hits = chunk
    if relations:
        hits = hits[hits["relation"].isin(relations)]
    if select != "first":
        hits = hits[involves_drug(hits)]
    if select == "unique-drug":
        names = primary_drug_names(hits)
        hits = hits[~names.isin(seen_drugs) & ~names.duplicated()]
    return hits


def involves_drug(df: pd.DataFrame) -> pd.Series:
    """True for rows where either end of the edge is a drug."""
    return df["x_type"].eq(DRUG_TYPE) | df["y_type"].eq(DRUG_TYPE)


def primary_drug_names(df: pd.DataFrame) -> pd.Series:
    """Lower-cased name of the drug in each row (the x side when both ends are drugs)."""
    names = df["x_name"].where(df["x_type"].eq(DRUG_TYPE), df["y_name"])
    return names.str.strip().str.casefold()


def drug_sides(row: pd.Series) -> list[str]:
    """Which ends of an edge are drugs: [], ["x"], ["y"], or ["x", "y"] for drug_drug."""
    return [side for side in ("x", "y") if row[f"{side}_type"] == DRUG_TYPE]


def _check_columns(df: pd.DataFrame, path: Path) -> None:
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(
            f"{path.name} doesn't look like PrimeKG's kg.csv (missing: {', '.join(missing)})"
        )


# Cached source requests
class APIError(RuntimeError):
    def __init__(self, message, *, status_code=None, fatal=False):
        super().__init__(message)
        self.status_code = status_code
        self.fatal = fatal


class CachedClient:
    def __init__(self, folder: Path, *, api_key=None, delay=1.0,
                 cache_hours=168, refresh=False, offline=False):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.api_key = api_key
        self.delay = delay
        self.ttl = cache_hours * 3600
        self.refresh = refresh
        self.offline = offline
        self.last_request = 0.0
        self.request_count = 0
        self.trace = []
        self.session = requests.Session()
        retry = Retry(total=4, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset({'GET'}), respect_retry_after_header=True,
                      raise_on_status=False)
        self.session.mount('https://', HTTPAdapter(max_retries=retry))

    def get(self, url, params=None, *, xml=False):
        url += ('?' + urlencode(params)) if params else ''
        host = urlsplit(url).hostname
        if urlsplit(url).scheme != 'https' or host not in {
                'api.fda.gov', 'dailymed.nlm.nih.gov'}:
            raise ValueError('Only official HTTPS label endpoints are supported')
        path = self.folder / (hashlib.sha256(url.encode()).hexdigest() + '.json')
        record = None
        if path.exists() and not self.refresh:
            try:
                saved = json.loads(path.read_text(encoding='utf-8'))
                retrieved = datetime.fromisoformat(saved['retrieved_utc'])
                age = (datetime.now(timezone.utc) - retrieved).total_seconds()
                if saved['url'] == url and (self.offline or age < self.ttl):
                    record = saved
            except (ValueError, KeyError, TypeError):
                pass
        cached = record is not None
        if record is None:
            if self.offline:
                raise APIError('Offline cache miss: ' + url)
            time.sleep(max(0, self.delay - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            headers = {'Accept': '*/*' if xml else 'application/json',
                       'User-Agent': 'Polypharmacy-GraphRAG-DataMapping/1.0'}
            if host == 'api.fda.gov' and self.api_key:
                token = base64.b64encode((self.api_key + ':').encode()).decode()
                headers['Authorization'] = 'Basic ' + token
            self.request_count += 1
            try:
                response = self.session.get(url, headers=headers, timeout=(10, 60))
            except requests.RequestException as exc:
                raise APIError('Could not reach label service', fatal=True) from exc
            record = {'url': url, 'retrieved_utc': datetime.now(timezone.utc).isoformat(),
                      'http_status': response.status_code, 'body': response.text}
            if response.status_code in (200, 404):
                temp = path.with_suffix('.tmp')
                temp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
                temp.replace(path)
        self.trace.append({k: record[k] for k in ('url', 'retrieved_utc', 'http_status')} |
                          {'cache_hit': cached, 'evidence_file': str(path.resolve())
                           if path.exists() else ''})
        status = record['http_status']
        if status == 404:
            if host == 'api.fda.gov':
                payload = json.loads(record['body'])
                if payload.get('error', {}).get('code') != 'NOT_FOUND':
                    raise APIError('Unexpected openFDA 404', status_code=status)
            return None
        if status != 200:
            raise APIError(f'Label service returned HTTP {status}', status_code=status,
                           fatal=status in (401, 403, 429))
        try:
            return ET.fromstring(record['body']) if xml else json.loads(record['body'])
        except (ValueError, ET.ParseError) as exc:
            raise APIError('Invalid label-service response') from exc

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()


# DailyMed and openFDA label collection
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


# Patient entity mapping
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


# Shared output tables and full label sections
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
                # Our older saved snapshots do not include flattened columns.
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


# Mapping command
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'DataMapping'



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
    parser.add_argument('--aliases', type=Path, default=HERE / 'input' / 'aliases.json')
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
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'download-nodes':
        return download_nodes(argv[1:]) or 0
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


# Optional node-catalog download
URL = 'https://dataverse.harvard.edu/api/access/datafile/6180617?format=original'
# SHA256 of the original CSV downloaded from this Dataverse file on Nov 16, 2026.
EXPECTED_SHA256 = '301644c421b436fb6d5f548954a5d77749d87ff8ecbf27d42f41c07a075a2ad3'


def download_nodes(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=Path(__file__).resolve().parent / 'input' / 'nodes.csv')
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix('.download')
    digest = hashlib.sha256()
    try:
        with urlopen(URL, timeout=60) as response, temp.open('wb') as stream:
            for chunk in iter(lambda: response.read(1024 * 1024), b''):
                digest.update(chunk)
                stream.write(chunk)
        if digest.hexdigest() != EXPECTED_SHA256:
            raise ValueError('Node catalog checksum changed; review the source before using it')
        temp.replace(args.output)
    finally:
        if temp.exists():
            temp.unlink()
    metadata = {'url': URL, 'dataset_doi': '10.7910/DVN/IXA7BM', 'file_id': 6180617,
                'sha256': digest.hexdigest(), 'retrieved_utc': datetime.now(timezone.utc).isoformat()}
    args.output.with_suffix('.source.json').write_text(json.dumps(metadata, indent=2) + '\n',
                                                      encoding='utf-8')
    print('Saved ' + str(args.output))


if __name__ == '__main__':
    sys.exit(main())
