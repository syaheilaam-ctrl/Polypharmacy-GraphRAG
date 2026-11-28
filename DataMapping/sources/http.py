"""Sayan-style requests session with pacing, raw-response cache and provenance."""
from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
import xml.etree.ElementTree as ET

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry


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
