"""Download and pin a public embedding model once; retrieval runs locally."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
DEFAULT_REVISION = '1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
DEFAULT_DIR = Path(__file__).resolve().parent / 'models' / 'all-MiniLM-L6-v2'


def main():
    from huggingface_hub import HfApi, snapshot_download
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default=DEFAULT_MODEL)
    parser.add_argument('--revision', help='Defaults to the tested MiniLM commit (main for other models)')
    parser.add_argument('--output', type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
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


if __name__ == '__main__':
    main()
