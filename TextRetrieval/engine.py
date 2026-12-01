"""Persisted exact cosine search with metadata and source integrity checks."""
from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
from datetime import datetime, timezone

import faiss
import numpy as np

from .corpus import read_jsonl, load_reviews, prepare_sections, chunk_sections, stable_id


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def model_fingerprint(folder):
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError('Embedding model is missing. Run python -m TextRetrieval.download_model first.')
    files = {str(p.relative_to(folder)).replace('\\', '/'): file_hash(p)
             for p in sorted(folder.rglob('*')) if p.is_file() and '.cache' not in p.parts
             and p.suffix in {'.json', '.txt', '.safetensors', '.model'}
             and p.name != 'retrieval_model_source.json'}
    if not files:
        raise ValueError('Model folder is empty')
    marker = folder / 'retrieval_model_source.json'
    return {'files_sha256': stable_id(files),
            'source': json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {},
            'path': str(folder.resolve())}


def load_encoder(folder):
    import torch
    # faiss and torch each bundle their own OpenMP library. On macOS, torch running
    # several threads in a process that has loaded faiss crashes with a segmentation
    # fault, so default to one thread there (the results are identical).
    default_threads = '1' if sys.platform == 'darwin' else '4'
    threads = int(os.environ.get('TEXT_RETRIEVAL_THREADS', default_threads))
    if threads < 1:
        raise ValueError('TEXT_RETRIEVAL_THREADS must be positive')
    # Small CPU queries are slower when every available core creates worker overhead.
    torch.set_num_threads(threads)
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(str(Path(folder).resolve()), device='cpu',
                               local_files_only=True, trust_remote_code=False)


def encode(encoder, texts, batch_size=32):
    vectors = np.asarray(encoder.encode(texts, batch_size=batch_size, normalize_embeddings=True,
                                       convert_to_numpy=True, show_progress_bar=False), dtype='float32')
    if vectors.ndim != 2 or vectors.shape[0] != len(texts) or not np.isfinite(vectors).all():
        raise ValueError('Invalid embedding matrix')
    if np.any(np.linalg.norm(vectors, axis=1) == 0):
        raise ValueError('Embedding model returned a zero vector')
    faiss.normalize_L2(vectors)
    return vectors


def validate_artifacts(folder, manifest):
    for name in ('chunks.jsonl', 'embeddings.npy', 'index.faiss'):
        path = Path(folder) / name
        if not path.is_file() or file_hash(path) != manifest['artifacts'][name]:
            raise ValueError(f'Index artifact missing or changed: {name}. Rebuild the index.')


def build_index(sections_path, output, model_dir, *, demo=False, review_path=None,
                max_tokens=180, overlap=30, batch_size=32):
    if demo == (review_path is not None):
        raise ValueError('Choose exactly one of demo mode or a review CSV')
    if batch_size < 1:
        raise ValueError('batch_size must be positive')
    output = Path(output)
    model = model_fingerprint(model_dir)
    settings = {'max_tokens': max_tokens, 'overlap': overlap, 'batch_size': batch_size,
                'mode': 'demo_unreviewed' if demo else 'approved',
                'sections_sha256': file_hash(sections_path),
                'reviews_sha256': file_hash(review_path) if review_path else None,
                'model_files_sha256': model['files_sha256'], 'chunker_version': 1}
    signature = stable_id(settings)
    previous = output / 'manifest.json'
    if previous.exists():
        manifest = json.loads(previous.read_text(encoding='utf-8'))
        if manifest.get('build_signature') == signature:
            validate_artifacts(output, manifest)
            logging.info('Index is already up to date; reused saved embeddings.')
            return manifest
    reviews = load_reviews(review_path) if review_path else None
    sections, counts = prepare_sections(sections_path, demo=demo, reviews=reviews)
    if not sections:
        raise ValueError('No eligible label sections. Review keep decisions or use --demo for development.')
    logging.info('Selected %d unique sections; loading local model.', len(sections))
    encoder = load_encoder(model_dir)
    chunks = chunk_sections(sections, encoder.tokenizer, max_tokens=max_tokens,
                            overlap=overlap, model_limit=encoder.max_seq_length)
    chunks.sort(key=lambda c: c['chunk_id'])
    if not chunks:
        raise ValueError('No text chunks produced')
    logging.info('Embedding %d chunks on CPU.', len(chunks))
    vectors = encode(encoder, [chunk['embedding_text'] for chunk in chunks], batch_size)
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors)
    counts.update(chunks=len(chunks), embedding_dimensions=vectors.shape[1])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='build_', dir=output) as temporary:
        stage = Path(temporary)
        with (stage / 'chunks.jsonl').open('w', encoding='utf-8') as stream:
            for chunk in chunks:
                stream.write(json.dumps(chunk, ensure_ascii=False) + '\n')
        np.save(stage / 'embeddings.npy', vectors, allow_pickle=False)
        # Byte serialization avoids native path-encoding problems on Windows.
        (stage / 'index.faiss').write_bytes(faiss.serialize_index(index).tobytes())
        manifest = {'schema_version': 1, 'generated_utc': datetime.now(timezone.utc).isoformat(),
                    'build_signature': signature, 'settings': settings, 'model': model,
                    'source': str(Path(sections_path).resolve()), 'counts': counts,
                    'metric': 'cosine_similarity', 'index_type': 'IndexFlatIP',
                    'libraries': {name: version(name) for name in
                                  ('sentence-transformers', 'faiss-cpu', 'numpy')},
                    'artifacts': {name: file_hash(stage / name) for name in
                                  ('chunks.jsonl', 'embeddings.npy', 'index.faiss')}}
        write_json(stage / 'manifest.json', manifest)
        # Publish the manifest last; interrupted mixed artifacts fail integrity checks.
        for name in ('chunks.jsonl', 'embeddings.npy', 'index.faiss', 'manifest.json'):
            (stage / name).replace(output / name)
    return manifest


class Retriever:
    def __init__(self, folder, model_dir, *, encoder=None):
        folder = Path(folder)
        self.manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
        validate_artifacts(folder, self.manifest)
        if model_fingerprint(model_dir)['files_sha256'] != self.manifest['model']['files_sha256']:
            raise ValueError('Search model differs from the indexed model. Use the original model or rebuild.')
        self.chunks = list(read_jsonl(folder / 'chunks.jsonl'))
        self.index = faiss.deserialize_index(np.frombuffer((folder / 'index.faiss').read_bytes(), dtype='uint8'))
        if self.index.ntotal != len(self.chunks) or self.index.d != self.manifest['counts']['embedding_dimensions']:
            raise ValueError('Index and chunk metadata are inconsistent')
        self.encoder = encoder if encoder is not None else load_encoder(model_dir)

    def search(self, query, *, top_k=5, drugs=None, sections=None, min_score=None):
        if not query.strip() or top_k < 1 or (min_score is not None and not -1 <= min_score <= 1):
            raise ValueError('Require a nonempty query, positive top_k, and min_score in [-1, 1]')
        # Filter by namespace + ID before choosing top-k, never by bare numeric ID.
        eligible = {i for i, c in enumerate(self.chunks)
                    if (drugs is None or (c['drug_source'], c['drug_id']) in drugs)
                    and (sections is None or c['section'] in sections)}
        response = {'query': query, 'mode': self.manifest['settings']['mode'],
                    'index_signature': self.manifest['build_signature'],
                    'eligible_chunks': len(eligible), 'results': [],
                    'note': 'Similarity measures text relevance, not risk or clinical certainty.'}
        if not eligible:
            response['status'] = 'no_eligible_evidence'
            return response
        # Refuse silent truncation of queries, too.
        if len(self.encoder.tokenizer.encode(query, add_special_tokens=True)) > self.encoder.max_seq_length:
            raise ValueError('Query exceeds the embedding model token limit; use a focused query')
        vector = encode(self.encoder, [query])
        if vector.shape[1] != self.index.d:
            raise ValueError('Query embedding dimension does not match the index')
        scores, positions = self.index.search(vector, self.index.ntotal)
        for score, position in zip(scores[0], positions[0]):
            if int(position) not in eligible or (min_score is not None and score < min_score):
                continue
            chunk = self.chunks[int(position)]
            response['results'].append({'rank': len(response['results']) + 1,
                                        'score': float(score), **chunk})
            if len(response['results']) == top_k:
                break
        response['status'] = 'ok' if response['results'] else 'below_score_threshold'
        return response
