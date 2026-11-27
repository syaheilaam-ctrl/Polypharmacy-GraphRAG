"""Build and query a local text-only drug-label evidence index."""
import argparse
import json
import logging
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'TextRetrieval'

from .download_model import DEFAULT_DIR
from .engine import Retriever, build_index, write_json
from .patients import retrieve_patient

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser('build', help='Chunk labels and build a persisted vector index')
    build.add_argument('--input', type=Path, default=ROOT / 'DataMapping/output/label_sections.jsonl')
    build.add_argument('--output', type=Path, default=HERE / 'output')
    selection = build.add_mutually_exclusive_group(required=True)
    selection.add_argument('--demo', action='store_true', help='Explicitly permit unreviewed labels for development')
    selection.add_argument('--reviews', type=Path, help='Index only keep decisions in this review CSV')
    build.add_argument('--max-tokens', type=int, default=180)
    build.add_argument('--overlap', type=int, default=30)
    build.add_argument('--batch-size', type=int, default=32)
    search = commands.add_parser('search', help='Search by a focused text query')
    search.add_argument('--query', required=True)
    search.add_argument('--drug-id', action='append', help='DrugBank ID; repeat to allow multiple drugs')
    search.add_argument('--section', action='append', help='Optional label section filter')
    patient = commands.add_parser('patient', help='Retrieve evidence for one or multiple patient files')
    patient.add_argument('--input', type=Path, required=True, help='Patient JSON file or directory')
    for command in (search, patient):
        command.add_argument('--index', type=Path, default=HERE / 'output')
        command.add_argument('--top-k', type=int, default=5)
        command.add_argument('--min-score', type=float)
        command.add_argument('--output', type=Path, help='Save results to JSON (otherwise print to terminal)')
    for command in (build, search, patient):
        command.add_argument('--model-dir', type=Path, default=DEFAULT_DIR)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    try:
        if args.command == 'build':
            result = build_index(args.input, args.output, args.model_dir, demo=args.demo,
                                 review_path=args.reviews, max_tokens=args.max_tokens,
                                 overlap=args.overlap, batch_size=args.batch_size)
            print(json.dumps({'mode': result['settings']['mode'], 'counts': result['counts'],
                              'index': str(args.output)}, indent=2))
            return 0
        if args.top_k < 1 or (args.min_score is not None and not -1 <= args.min_score <= 1):
            raise ValueError('Require top-k > 0 and min-score in [-1, 1]')
        retriever = Retriever(args.index, args.model_dir)
        if args.command == 'search':
            result = retriever.search(args.query, top_k=args.top_k,
                drugs={('DrugBank', identifier) for identifier in args.drug_id} if args.drug_id else None,
                sections=set(args.section) if args.section else None, min_score=args.min_score)
        else:
            files = [args.input] if args.input.is_file() else sorted(args.input.glob('patient_*.json'))
            if not files:
                raise ValueError('No patient JSON files found')
            result = {'patients': [retrieve_patient(retriever, json.loads(p.read_text(encoding='utf-8')),
                                   top_k=args.top_k, min_score=args.min_score) for p in files]}
        if args.output:
            # Never overwrite index artifacts or source inputs with query results.
            targets = {args.index / name for name in ('manifest.json', 'chunks.jsonl', 'index.faiss', 'embeddings.npy')}
            targets.add(Path(retriever.manifest['source']))
            if args.output.resolve() in {p.resolve() for p in targets}:
                raise ValueError('Query output must not overwrite an index artifact')
            if args.command == 'patient' and args.output.resolve() in {p.resolve() for p in files}:
                raise ValueError('Query output must not overwrite a patient input')
            args.output.parent.mkdir(parents=True, exist_ok=True)
            write_json(args.output, result)
            print('Saved ' + str(args.output))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        logging.error('%s', exc)
        return 2


if __name__ == '__main__':
    sys.exit(main())
