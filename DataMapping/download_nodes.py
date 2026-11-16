"""Download the pinned original PrimeKG node catalog (no label API calls)."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

URL = 'https://dataverse.harvard.edu/api/access/datafile/6180617?format=original'
# SHA256 of the original CSV downloaded from this Dataverse file on Nov 16, 2026.
EXPECTED_SHA256 = '301644c421b436fb6d5f548954a5d77749d87ff8ecbf27d42f41c07a075a2ad3'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=Path(__file__).resolve().parent / 'data' / 'nodes.csv')
    args = parser.parse_args()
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
    main()
