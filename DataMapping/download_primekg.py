# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: First-time setup: downloads and checksum-verifies the full PrimeKG kg.csv used to expand the graph.
# Output: DatasetMapping_Sayan/primeKGDataset/kg.csv and kg.csv.source.json.
"""Download and checksum-verify PrimeKG's full kg.csv from Harvard Dataverse."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DOI = 'doi:10.7910/DVN/IXA7BM'
METADATA_URL = ('https://dataverse.harvard.edu/api/datasets/:persistentId/?'
                + urlencode({'persistentId': DOI}))


def open_url(url, timeout):
    return urlopen(Request(url, headers={'User-Agent': 'Polypharmacy-GraphRAG/1.0'}), timeout=timeout)


def checksum(path, algorithm):
    digest = hashlib.new(algorithm)
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def download(output):
    with open_url(METADATA_URL, timeout=60) as response:
        metadata = json.load(response)
    files = metadata['data']['latestVersion']['files']
    matches = [f['dataFile'] for f in files if f['dataFile']['filename'] == 'kg.csv']
    if len(matches) != 1:
        raise ValueError('Expected one kg.csv in the published PrimeKG dataset')
    info = matches[0]
    algorithm = info['checksum']['type'].lower().replace('-', '')
    expected = info['checksum']['value'].lower()
    url = f"https://dataverse.harvard.edu/api/access/datafile/{info['id']}"
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        if checksum(output, algorithm) != expected:
            raise ValueError('Existing kg.csv differs from published checksum; preserve it and choose another --output')
        print('Existing kg.csv checksum verified:', output, flush=True)
        return
    partial = output.with_suffix('.csv.part')
    if partial.exists():
        raise ValueError('A partial download exists; inspect/remove it or choose another --output')
    digest = hashlib.new(algorithm)
    total = 0
    reported = 0
    print(f"Downloading {info.get('filesize', 'unknown')} bytes from Harvard Dataverse", flush=True)
    try:
        with open_url(url, timeout=120) as response, partial.open('xb') as stream:
            while block := response.read(8 * 1024 * 1024):
                stream.write(block)
                digest.update(block)
                total += len(block)
                if total - reported >= 64 * 1024 * 1024:
                    print(f'{total / (1024 ** 2):.0f} MiB downloaded', flush=True)
                    reported = total
        if digest.hexdigest() != expected:
            raise ValueError('Downloaded kg.csv checksum does not match Dataverse metadata')
        with partial.open(encoding='utf-8-sig', newline='') as stream:
            fields = next(csv.reader(stream))
        required = {'relation', 'x_id', 'x_type', 'x_name', 'x_source',
                    'y_id', 'y_type', 'y_name', 'y_source'}
        if not required.issubset(fields):
            raise ValueError('Downloaded file does not have the expected PrimeKG columns')
        partial.replace(output)
    finally:
        if partial.exists():
            partial.unlink()
    output.with_suffix('.csv.source.json').write_text(json.dumps({
        'dataset_doi': DOI, 'file_id': info['id'], 'url': url,
        'checksum_type': algorithm, 'checksum': expected, 'bytes': total,
    }, indent=2) + '\n', encoding='utf-8')
    print('Downloaded and checksum verified:', output, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=ROOT/'DatasetMapping_Sayan/primeKGDataset/kg.csv')
    args = parser.parse_args(argv)
    download(args.output)


if __name__ == '__main__':
    main()
