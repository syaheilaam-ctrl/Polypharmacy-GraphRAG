# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Loads TextRetrieval label chunks into Neo4j with a vector index and searches them.
# Output: Neo4j chunk nodes and a vector index; returns ranked passages for combined retrieval.
"""Store TextRetrieval label chunks in Neo4j with a vector index, and search them.

Chunks hang off the LabelSection nodes created by DataMapping's graph loader:

    (:Drug)-[:HAS_LABEL]->(:DrugLabel)-[:HAS_SECTION]->(:LabelSection)
        -[:HAS_CHUNK {start_char, end_char}]->(:Chunk:DemoChunk or :Chunk:ApprovedChunk)

Embeddings are not recomputed. This reads a TextRetrieval build (chunks.jsonl and
embeddings.npy, checked against its manifest), so FAISS and Neo4j hold the same
vectors. Demo and approved builds get different labels, each with its own vector
index, so one corpus never shows up in the other's results. Chunks carry the same
PGRMapping dataset tag as the graph, so `DataMapping.neo4j_loader --wipe` removes
them too; load them again afterwards.

Run from the repository root after `python -m DataMapping.neo4j_loader` and
`python -m TextRetrieval.main build --demo` (or `--reviews ...`):

    python -m GraphRetrieval.chunk_vector_index load --dry-run
    python -m GraphRetrieval.chunk_vector_index load
    python -m GraphRetrieval.chunk_vector_index search --query "Persistent dry cough" --drug-id DB00492
    python -m GraphRetrieval.chunk_vector_index patient --input Patients/data --output TextRetrieval/output/neo4j_all_patients.json

Search strategies (--strategy):
  exact  Cosine similarity over every chunk that passes the drug and section
         filters, computed inside Neo4j. Filters apply before top-k, the same as
         TextRetrieval's exact FAISS search. Default whenever a drug filter is
         given, which includes every patient query.
  index  Approximate nearest neighbours from the vector index, then the filters,
         fetching more candidates until top-k survive. Default with no drug
         filter. Uses the Cypher SEARCH clause on Neo4j 2026.01+ and
         db.index.vector.queryNodes on older servers.

`score` is raw cosine similarity, the scale TextRetrieval and --min-score use.
Neo4j's own 0-1 similarity is reported as `neo4j_score`. Similarity measures text
relevance, not risk or clinical certainty.

Loading needs DataMapping/requirements.txt and numpy. Searching also needs
TextRetrieval/requirements.txt and the downloaded embedding model.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import sys
import time

if __package__ in (None, ''):
    # Direct execution: make the repository root importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from TextRetrieval.corpus import read_jsonl
from TextRetrieval.download_model import DEFAULT_DIR as DEFAULT_MODEL_DIR

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INDEX_DIR = ROOT / 'TextRetrieval' / 'output'
DEFAULT_GRAPH_DIR = ROOT / 'DataMapping' / 'output'
MANIFEST_SCHEMA = 1
STRATEGIES = ('auto', 'exact', 'index')
ANN_SYNTAXES = ('auto', 'search', 'procedure')
NOTE = 'Similarity measures text relevance, not risk or clinical certainty.'
CHUNK_TEXT_FIELDS = ('chunk_id', 'text', 'embedding_text', 'drug_source', 'drug_id',
                     'drug_name', 'section')
logger = logging.getLogger(__name__)

# One label and one vector index per corpus mode, so demo (unreviewed) and approved
# chunks are never ranked together. Only names from this table are put into Cypher.
MODES = {
    'demo_unreviewed': {'label': 'DemoChunk', 'index': 'pgr_demo_chunk_embedding',
                        'filter_index': 'pgr_demo_chunk_filter'},
    'approved': {'label': 'ApprovedChunk', 'index': 'pgr_approved_chunk_embedding',
                 'filter_index': 'pgr_approved_chunk_filter'},
}

KEY_CONSTRAINT = ('CREATE CONSTRAINT pgr_mapping_key IF NOT EXISTS '
                  'FOR (n:PGRMapping) REQUIRE n.key IS UNIQUE')
SECTION_INDEX = ('CREATE INDEX pgr_section_identity IF NOT EXISTS '
                 'FOR (s:LabelSection) ON (s.api, s.set_id, s.section, s.text_sha256)')
FILTER_INDEX = 'CREATE INDEX %(name)s IF NOT EXISTS FOR (c:%(label)s) ON (c.dataset, c.drug_key)'
VECTOR_INDEX = '''
CREATE VECTOR INDEX %(name)s IF NOT EXISTS
FOR (c:%(label)s) ON c.embedding
OPTIONS {indexConfig: {`vector.dimensions`: %(dimensions)d, `vector.similarity_function`: 'cosine'}}
'''
SHOW_INDEXES = 'SHOW INDEXES YIELD name, type, state, labelsOrTypes, properties, options'

SECTION_IDENTITIES = '''
MATCH (s:LabelSection:PGRMapping {dataset: $dataset})
RETURN DISTINCT s.api AS api, s.set_id AS set_id, s.section AS section,
       s.text_sha256 AS text_sha256
'''
BUILD_NODES = '''
MATCH (b:ChunkBuild:PGRMapping {dataset: $dataset})
RETURN b.mode AS mode, b.status AS status, b.build_signature AS build_signature,
       b.model_files_sha256 AS model_files_sha256, b.chunk_label AS chunk_label,
       b.index_name AS index_name, b.chunk_count AS chunk_count,
       b.embedding_dimensions AS embedding_dimensions
'''
SET_BUILD = '''
MERGE (b:PGRMapping {key: $dataset + ':chunk_build:' + $mode})
SET b:ChunkBuild, b.dataset = $dataset, b.mode = $mode, b += $props
'''
WRITE_CHUNKS = '''
UNWIND $rows AS row
MERGE (c:PGRMapping {key: $key_prefix + row.chunk_id})
SET c:Chunk:%(label)s, c.dataset = $dataset, c.mode = $mode, c.build_signature = $signature,
    c.chunk_id = row.chunk_id, c.text = row.text, c.embedding_text = row.embedding_text,
    c.token_count = row.token_count, c.drug_source = row.drug_source,
    c.drug_id = row.drug_id, c.drug_key = row.drug_key, c.drug_name = row.drug_name,
    c.section = row.section, c.review_required = row.review_required,
    c.provenance_json = row.provenance_json, c.embedding = row.embedding
'''
# Old links go first, so a chunk that moved or lost a source keeps no stale link.
LINK_CHUNKS = '''
UNWIND $rows AS row
MATCH (c:PGRMapping {key: $key_prefix + row.chunk_id})
OPTIONAL MATCH (:LabelSection)-[old:HAS_CHUNK]->(c)
DELETE old
WITH DISTINCT c, row
UNWIND row.links AS link
MATCH (s:LabelSection:PGRMapping {dataset: $dataset, api: link.api, set_id: link.set_id,
                                  section: row.section, text_sha256: link.text_sha256})
MERGE (s)-[r:HAS_CHUNK {start_char: link.start_char, end_char: link.end_char}]->(c)
SET r.dataset = $dataset, r.normalized_text_sha256 = link.normalized_text_sha256
'''
DELETE_STALE = '''
MATCH (c:%(label)s {dataset: $dataset})
WHERE c.build_signature <> $signature
WITH c LIMIT 1000
DETACH DELETE c
RETURN count(*) AS deleted
'''
CHECK_BUILD = '''
MATCH (c:%(label)s {dataset: $dataset, build_signature: $signature})
RETURN count(c) AS chunks,
       sum(CASE WHEN size(c.embedding) = $dimensions THEN 0 ELSE 1 END) AS wrong_dimensions,
       sum(CASE WHEN EXISTS { (:LabelSection)-[:HAS_CHUNK]->(c) } THEN 0 ELSE 1 END) AS unlinked,
       sum(COUNT { (:LabelSection)-[:HAS_CHUNK]->(c) }) AS links
'''
READ_EMBEDDINGS = '''
UNWIND $keys AS key
MATCH (c:PGRMapping {key: key})
RETURN key, c.embedding AS embedding
'''

DRUG_CATALOG = '''
MATCH (c:%(label)s {dataset: $dataset, build_signature: $signature})
RETURN DISTINCT c.drug_source AS drug_source, c.drug_id AS drug_id, c.drug_name AS drug_name
'''
INDEXED_COUNT = 'MATCH (c:%(label)s) RETURN count(c) AS total'
EXACT_SEARCH = '''
MATCH (c:%(label)s {dataset: $dataset, build_signature: $signature})
%(where)s
WITH c, vector.similarity.cosine(c.embedding, $qvec) AS neo4j_score
ORDER BY neo4j_score DESC, c.chunk_id
WITH collect({key: c.key, chunk_id: c.chunk_id, neo4j_score: neo4j_score}) AS ranked
RETURN size(ranked) AS eligible, ranked[0..$top_k] AS top
'''
ANN_SEARCH = '''
CYPHER 25
MATCH (c:%(label)s)
SEARCH c IN (VECTOR INDEX %(index)s FOR $qvec LIMIT $fetch_k) SCORE AS neo4j_score
RETURN c.key AS key, c.chunk_id AS chunk_id, c.dataset AS dataset,
       c.build_signature AS build_signature, c.drug_key AS drug_key,
       c.section AS section, neo4j_score
'''
ANN_PROCEDURE = '''
CALL db.index.vector.queryNodes($index_name, $fetch_k, $qvec) YIELD node AS c, score AS neo4j_score
RETURN c.key AS key, c.chunk_id AS chunk_id, c.dataset AS dataset,
       c.build_signature AS build_signature, c.drug_key AS drug_key,
       c.section AS section, neo4j_score
'''
CHUNK_DETAILS = '''
UNWIND $keys AS key
MATCH (c:PGRMapping {key: key})
RETURN key, c.chunk_id AS chunk_id, c.drug_source AS drug_source, c.drug_id AS drug_id,
       c.drug_name AS drug_name, c.section AS section, c.text AS text,
       c.token_count AS token_count, c.embedding AS embedding,
       c.provenance_json AS provenance_json,
       [(l:DrugLabel)-[:HAS_SECTION]->(:LabelSection)-[h:HAS_CHUNK]->(c) |
        {api: l.api, set_id: l.set_id, label_id: l.label_id, version: l.version,
         effective_time: l.effective_time, dailymed_url: l.dailymed_url,
         review_required: l.review_required, start_char: h.start_char,
         end_char: h.end_char}] AS graph_origins
'''


class ChunkIndexError(RuntimeError):
    """The database is not in the state this loader expects."""


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def drug_key(source, identifier):
    """Namespace and ID as one filterable value; never filter on a bare ID."""
    return f'{source}:{identifier}'


def safe_name(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name):
        raise ValueError(f'Unexpected index name: {name!r}')
    return name


def read_rows(session, query, params=None):
    return session.run(query, params or {}).data()


def read_build(index_dir):
    """Read a TextRetrieval build and run the integrity checks its Retriever runs,
    without importing FAISS (loading does not need it)."""
    folder = Path(index_dir)
    path = folder / 'manifest.json'
    if not path.is_file():
        raise ValueError(f'No TextRetrieval index in {folder}. '
                         'Run python -m TextRetrieval.main build first.')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    try:
        if manifest['schema_version'] != MANIFEST_SCHEMA:
            raise ValueError('Unsupported TextRetrieval manifest schema; update this loader first.')
        artifacts = manifest['artifacts']
        if not {'chunks.jsonl', 'embeddings.npy'} <= set(artifacts):
            raise ValueError('The TextRetrieval manifest does not list chunks.jsonl and embeddings.npy.')
        for name, expected in artifacts.items():
            artifact = folder / name
            if not artifact.is_file() or file_sha256(artifact) != expected:
                raise ValueError(f'Index artifact missing or changed: {name}. '
                                 'Rebuild the TextRetrieval index.')
        mode = manifest['settings']['mode']
        dimensions = int(manifest['counts']['embedding_dimensions'])
        expected_chunks = int(manifest['counts']['chunks'])
        signature = manifest['build_signature']
        model_files = manifest['model']['files_sha256']
    except KeyError as exc:
        raise ValueError(f'TextRetrieval manifest is missing {exc}.') from exc
    if mode not in MODES:
        raise ValueError(f'Unknown TextRetrieval index mode: {mode}')
    chunks = list(read_jsonl(folder / 'chunks.jsonl'))
    vectors = np.load(folder / 'embeddings.npy', allow_pickle=False)
    if not chunks or len(chunks) != expected_chunks:
        raise ValueError('chunks.jsonl does not match the manifest chunk count.')
    if vectors.dtype != np.float32 or vectors.shape != (len(chunks), dimensions):
        raise ValueError('embeddings.npy does not match chunks.jsonl and the manifest.')
    if not np.isfinite(vectors).all() or not np.allclose(np.linalg.norm(vectors, axis=1), 1.0,
                                                         atol=1e-3):
        raise ValueError('Embeddings must be finite unit vectors.')
    identifiers = [chunk.get('chunk_id') for chunk in chunks]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('chunks.jsonl contains duplicate chunk IDs.')
    return {'manifest': manifest, 'manifest_sha256': file_sha256(path), 'chunks': chunks,
            'vectors': vectors, 'mode': mode, 'signature': signature,
            'dimensions': dimensions, 'model_files_sha256': model_files}


def _complete_link(link):
    return (all(isinstance(link[k], str) and link[k]
                for k in ('api', 'set_id', 'text_sha256', 'normalized_text_sha256'))
            and all(isinstance(link[k], int) for k in ('start_char', 'end_char')))


def chunk_links(chunk):
    """Every place a passage occurs: a LabelSection identity plus offsets, per origin.

    Offsets index the whitespace-normalized section text that TextRetrieval chunked.
    """
    for field in CHUNK_TEXT_FIELDS:
        if not isinstance(chunk.get(field), str) or not chunk[field].strip():
            raise ValueError(f'A chunk is missing {field}.')
    name = chunk['chunk_id'][:12]
    if not isinstance(chunk.get('token_count'), int) or not isinstance(chunk.get('provenance'), list):
        raise ValueError(f'Chunk {name} has no token count or provenance.')
    links = {}
    for location in chunk['provenance']:
        for origin in location.get('origins', []):
            link = {'api': origin.get('api'), 'set_id': origin.get('setid'),
                    'text_sha256': origin.get('text_sha256'),
                    'start_char': location.get('start_char'), 'end_char': location.get('end_char'),
                    'normalized_text_sha256': location.get('section_text_sha256')}
            if not _complete_link(link):
                raise ValueError(f'Chunk {name} has an incomplete source origin.')
            links[tuple(link.values())] = link
    if not links:
        raise ValueError(f'Chunk {name} has no source origin.')
    return list(links.values())


def build_rows(build):
    """Chunk-node rows (with embeddings) and HAS_CHUNK link rows, in chunks.jsonl order."""
    chunk_rows, link_rows = [], []
    for chunk, vector in zip(build['chunks'], build['vectors']):
        links = chunk_links(chunk)
        origins = [origin for location in chunk['provenance'] for origin in location['origins']]
        chunk_rows.append({
            'chunk_id': chunk['chunk_id'], 'text': chunk['text'],
            'embedding_text': chunk['embedding_text'], 'token_count': chunk['token_count'],
            'drug_source': chunk['drug_source'], 'drug_id': chunk['drug_id'],
            'drug_key': drug_key(chunk['drug_source'], chunk['drug_id']),
            'drug_name': chunk['drug_name'], 'section': chunk['section'],
            'review_required': any(bool(origin.get('review_required')) for origin in origins),
            'provenance_json': json.dumps(chunk['provenance'], ensure_ascii=False, sort_keys=True),
            # A plain LIST<FLOAT>: every Neo4j vector index (5.13+ and 2026.x) accepts it,
            # vector.similarity.cosine reads it, and it reads back into Python as floats.
            'embedding': vector.tolist()})
        link_rows.append({'chunk_id': chunk['chunk_id'], 'section': chunk['section'],
                          'links': links})
    return chunk_rows, link_rows


def section_identity(link, section):
    return (link['api'], link['set_id'], section, link['text_sha256'])


def required_sections(link_rows):
    return {section_identity(link, row['section']) for row in link_rows for link in row['links']}


def offline_section_identities(graph_dir):
    """LabelSection identities that DataMapping.neo4j_loader writes from graph_dir."""
    from DataMapping.graph.build import build_graph_rows
    graph = build_graph_rows(graph_dir)
    return Counter((label['api'], label['set_id'], section['section'], section['text_sha256'])
                   for label in graph['labels'] for section in label['sections'])


def dry_run_report(build, chunk_rows, link_rows, graph_dir, dataset):
    available = offline_section_identities(graph_dir)
    needed = required_sections(link_rows)
    missing = sorted(needed - set(available))
    spec = MODES[build['mode']]
    source = build['manifest'].get('model', {}).get('source') or {}
    return {
        'dataset': dataset, 'dry_run': True, 'mode': build['mode'],
        'chunk_label': spec['label'], 'vector_index': spec['index'],
        'build_signature': build['signature'],
        'model': {'id': source.get('model_id'), 'revision': source.get('revision')},
        'embedding_dimensions': build['dimensions'], 'chunks': len(chunk_rows),
        'chunks_by_drug': dict(Counter(f"{row['drug_name']} ({row['drug_key']})"
                                       for row in chunk_rows)),
        'chunk_occurrences': sum(len(row['links']) for row in link_rows),
        'expected_has_chunk_relationships': sum(
            available.get(section_identity(link, row['section']), 0)
            for row in link_rows for link in row['links']),
        'label_sections_linked': len(needed) - len(missing),
        'missing_label_sections': len(missing),
        'missing_examples': [dict(zip(('api', 'set_id', 'section', 'text_sha256'), item))
                             for item in missing[:3]],
        'embedding_storage_mb': round(len(chunk_rows) * build['dimensions'] * 8 / 1e6, 2)}


def vector_indexes(session):
    return [row for row in read_rows(session, SHOW_INDEXES) if row['type'] == 'VECTOR']


def ensure_vector_index(session, label, name, dimensions, recreate=False):
    """Create the cosine vector index on :label(embedding), or check the existing one."""
    def current():
        return next((row for row in vector_indexes(session)
                     if row['labelsOrTypes'] == [label] and row['properties'] == ['embedding']), None)

    existing = current()
    if existing:
        config = (existing.get('options') or {}).get('indexConfig') or {}
        matches = (int(config.get('vector.dimensions') or 0) == dimensions
                   and str(config.get('vector.similarity_function', '')).lower() == 'cosine')
        if matches and not recreate:
            return existing['name']
        if not recreate:
            raise ValueError(f"Vector index {existing['name']} on :{label} has different settings "
                             f'(this build needs {dimensions} dimensions, cosine). '
                             'Load again with --recreate-index.')
        session.run(f"DROP INDEX {safe_name(existing['name'])} IF EXISTS").consume()
    session.run(VECTOR_INDEX % {'name': safe_name(name), 'label': label,
                                'dimensions': dimensions}).consume()
    created = current()
    if created is None:
        raise ChunkIndexError(f'No vector index on :{label}(embedding) after creating {name}; '
                              'another index may already use that name.')
    return created['name']


def wait_for_index(session, name, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        index = next((row for row in vector_indexes(session) if row['name'] == name), None)
        if index is None:
            raise ChunkIndexError(f'Vector index {name} disappeared.')
        if index['state'] == 'ONLINE':
            return index
        if index['state'] == 'FAILED':
            raise ChunkIndexError(f'Vector index {name} failed to populate.')
        if time.monotonic() >= deadline:
            raise ChunkIndexError(f'Timed out waiting for vector index {name}.')
        time.sleep(1)


def delete_stale(session, label, dataset, signature):
    removed = 0
    while True:
        deleted = session.run(DELETE_STALE % {'label': label},
                              {'dataset': dataset, 'signature': signature}).single()['deleted']
        removed += deleted
        if not deleted:
            return removed


def verify_round_trip(session, chunk_rows, vectors, key_prefix):
    """Read a few embeddings back and compare them with embeddings.npy."""
    picks = sorted({0, len(chunk_rows) // 2, len(chunk_rows) - 1})
    keys = [key_prefix + chunk_rows[i]['chunk_id'] for i in picks]
    stored = {row['key']: np.asarray(row['embedding'], dtype=np.float32)
              for row in read_rows(session, READ_EMBEDDINGS, {'keys': keys})}
    for i, key in zip(picks, keys):
        value = stored.get(key)
        if value is None or value.shape != vectors[i].shape or not np.allclose(value, vectors[i],
                                                                               atol=1e-6):
            raise ChunkIndexError('Embeddings read back from Neo4j differ from embeddings.npy.')


def _write_batch(tx, write_query, chunk_batch, link_batch, params):
    # Node writes and their section links share one transaction per batch.
    tx.run(write_query, {**params, 'rows': chunk_batch}).consume()
    tx.run(LINK_CHUNKS, {**params, 'rows': link_batch}).consume()


def set_build(session, dataset, mode, props):
    session.run(SET_BUILD, {'dataset': dataset, 'mode': mode, 'props': props}).consume()


def build_properties(build, index_name, label, count):
    manifest = build['manifest']
    source = manifest.get('model', {}).get('source') or {}
    return {'status': 'complete', 'build_signature': build['signature'], 'chunk_label': label,
            'index_name': index_name, 'chunk_count': count,
            'embedding_dimensions': build['dimensions'], 'similarity_function': 'cosine',
            'model_id': source.get('model_id', ''), 'model_revision': source.get('revision', ''),
            'model_files_sha256': build['model_files_sha256'],
            'settings_json': json.dumps(manifest.get('settings', {}), sort_keys=True),
            'manifest_sha256': build['manifest_sha256'],
            'manifest_generated_utc': manifest.get('generated_utc', ''), 'loaded_utc': now_utc()}


def load_build(session, build, *, dataset='polypharmacy', batch_size=200, recreate_index=False,
               force=False, timeout=300):
    """Write one TextRetrieval build as chunk nodes and make its vector index ready.

    Chunks of an older build in the same dataset and mode are removed once the new
    ones are written. The ChunkBuild node is marked complete only after the checks
    pass, and search refuses anything else.
    """
    if batch_size < 1 or timeout < 1 or not dataset.strip():
        raise ValueError('Require a positive batch size and timeout, and a nonempty dataset')
    mode, signature, dimensions = build['mode'], build['signature'], build['dimensions']
    spec = MODES[mode]
    label = spec['label']
    chunk_rows, link_rows = build_rows(build)
    params = {'dataset': dataset, 'mode': mode, 'signature': signature,
              'key_prefix': f'{dataset}:chunk:{mode}:'}

    # Every chunk must attach to a LabelSection that DataMapping.neo4j_loader imported.
    available = {(row['api'], row['set_id'], row['section'], row['text_sha256'])
                 for row in read_rows(session, SECTION_IDENTITIES, {'dataset': dataset})}
    missing = required_sections(link_rows) - available
    if missing:
        raise ValueError(f'{len(missing)} label sections behind these chunks are not in Neo4j '
                         f'dataset {dataset!r}. Import the DataMapping output that TextRetrieval '
                         'indexed (python -m DataMapping.neo4j_loader), then load again.')

    session.run(KEY_CONSTRAINT).consume()
    session.run(SECTION_INDEX).consume()
    session.run(FILTER_INDEX % {'name': spec['filter_index'], 'label': label}).consume()
    index_name = ensure_vector_index(session, label, spec['index'], dimensions, recreate_index)

    check_query = CHECK_BUILD % {'label': label}
    check_params = {**params, 'dimensions': dimensions}
    previous = next((row for row in read_rows(session, BUILD_NODES, {'dataset': dataset})
                     if row['mode'] == mode), None)
    reused = False
    if (not force and previous and previous['status'] == 'complete'
            and previous['build_signature'] == signature):
        check = read_rows(session, check_query, check_params)[0]
        reused = (check['chunks'] == len(chunk_rows) and not check['unlinked']
                  and not check['wrong_dimensions'])
    removed = 0
    if reused:
        logger.info('This build is already loaded; skipping writes (use --force to rewrite).')
    else:
        set_build(session, dataset, mode, {'status': 'loading', 'build_signature': signature,
                                           'started_utc': now_utc()})
        write_query = WRITE_CHUNKS % {'label': label}
        logger.info('Writing %d chunks to :%s in batches of %d.', len(chunk_rows), label, batch_size)
        for start in range(0, len(chunk_rows), batch_size):
            session.execute_write(_write_batch, write_query, chunk_rows[start:start + batch_size],
                                  link_rows[start:start + batch_size], params)
        removed = delete_stale(session, label, dataset, signature)
        check = read_rows(session, check_query, check_params)[0]
        if check['chunks'] != len(chunk_rows) or check['unlinked'] or check['wrong_dimensions']:
            raise ChunkIndexError(f'Load check failed ({json.dumps(check)}); '
                                  'the build stays marked as loading.')
        verify_round_trip(session, chunk_rows, build['vectors'], params['key_prefix'])
    index = wait_for_index(session, index_name, timeout)
    if not reused:
        set_build(session, dataset, mode, build_properties(build, index_name, label, len(chunk_rows)))
    return {'dataset': dataset, 'mode': mode, 'chunk_label': label, 'vector_index': index_name,
            'index_state': index['state'], 'build_signature': signature,
            'chunks': check['chunks'], 'has_chunk_relationships': check['links'],
            'removed_stale_chunks': removed, 'reused_existing_load': reused}


def server_version(session):
    """(major, minor) of the Neo4j kernel, e.g. (2026, 10) or (5, 26); (0, 0) if unknown."""
    for row in read_rows(session, 'CALL dbms.components() YIELD name, versions RETURN name, versions'):
        if row['name'] == 'Neo4j Kernel' and row['versions']:
            match = re.match(r'(\d+)\.(\d+)', str(row['versions'][0]))
            if match:
                return int(match.group(1)), int(match.group(2))
    return (0, 0)


def select_build(rows, mode=None):
    if mode is not None:
        rows = [row for row in rows if row['mode'] == mode]
    if not rows:
        raise ValueError('No chunk build is loaded for this dataset'
                         + (f' in mode {mode}' if mode else '') + '. Run the load command first.')
    if len(rows) > 1:
        raise ValueError('Demo and approved chunks are both loaded; choose one with --mode.')
    if rows[0]['status'] != 'complete':
        raise ValueError('The last chunk load did not finish; run the load command again.')
    return rows[0]


class Neo4jChunkRetriever:
    """Search chunk nodes in Neo4j through the interface of TextRetrieval's Retriever.

    It exposes the `manifest`, `chunks` and `search()` that
    TextRetrieval.patients.retrieve_patient uses, so patient retrieval runs on
    Neo4j unchanged.
    """

    def __init__(self, session, model_dir=DEFAULT_MODEL_DIR, *, dataset='polypharmacy', mode=None,
                 strategy='auto', ann_syntax='auto', encoder=None):
        if strategy not in STRATEGIES or ann_syntax not in ANN_SYNTAXES:
            raise ValueError('Unknown search strategy or ANN syntax')
        from TextRetrieval.engine import load_encoder, model_fingerprint
        self.session, self.dataset = session, dataset
        self.strategy, self.ann_syntax = strategy, ann_syntax
        self.build = select_build(read_rows(session, BUILD_NODES, {'dataset': dataset}), mode)
        self.label = MODES[self.build['mode']]['label']
        if self.build['chunk_label'] != self.label:
            raise ChunkIndexError('The loaded chunk build uses an unexpected label; load it again.')
        if model_fingerprint(model_dir)['files_sha256'] != self.build['model_files_sha256']:
            raise ValueError('Search model differs from the model that embedded the loaded chunks. '
                             'Use the original model, or rebuild and reload the index.')
        self.manifest = {'settings': {'mode': self.build['mode']},
                         'build_signature': self.build['build_signature']}
        # Drug catalog in the shape retrieve_patient reads: source, ID and name.
        self.chunks = read_rows(session, DRUG_CATALOG % {'label': self.label},
                                {'dataset': dataset, 'signature': self.build['build_signature']})
        self.encoder = encoder if encoder is not None else load_encoder(model_dir)

    def search(self, query, *, top_k=5, drugs=None, sections=None, min_score=None, strategy=None):
        if not query.strip() or top_k < 1 or (min_score is not None and not -1 <= min_score <= 1):
            raise ValueError('Require a nonempty query, positive top_k, and min_score in [-1, 1]')
        strategy = strategy or self.strategy
        if strategy not in STRATEGIES:
            raise ValueError(f'Unknown search strategy: {strategy}')
        drug_keys = None if drugs is None else sorted({drug_key(*drug) for drug in drugs})
        sections = None if sections is None else sorted(set(sections))
        if strategy == 'auto':
            strategy = 'exact' if drug_keys is not None else 'index'
        response = {'query': query, 'mode': self.build['mode'],
                    'index_signature': self.build['build_signature'], 'backend': 'neo4j',
                    'strategy': strategy, 'results': [], 'note': NOTE}
        if drug_keys == [] or sections == []:
            response.update(eligible_chunks=0, status='no_eligible_evidence')
            return response
        vector = self._encode(query)
        if strategy == 'exact':
            eligible, ranked = self._exact(vector, drug_keys, sections, top_k)
            response['eligible_chunks'] = eligible
        else:
            examined, ranked = self._approximate(vector, drug_keys, sections, top_k)
            response['candidates_examined'] = examined
        if not ranked:
            response['status'] = 'no_eligible_evidence'
            return response
        details = {row['key']: row for row in read_rows(
            self.session, CHUNK_DETAILS, {'keys': [item['key'] for item in ranked]})}
        query_vector = np.asarray(vector, dtype=np.float32)
        for item in ranked:
            row = details[item['key']]
            stored = np.asarray(row['embedding'], dtype=np.float32)
            # Raw cosine: the scale of TextRetrieval scores and of --min-score.
            score = float(stored @ query_vector
                          / (np.linalg.norm(stored) * np.linalg.norm(query_vector)))
            if min_score is not None and score < min_score:
                continue
            response['results'].append({
                'rank': len(response['results']) + 1, 'score': score,
                'neo4j_score': float(item['neo4j_score']), 'chunk_id': row['chunk_id'],
                'drug_source': row['drug_source'], 'drug_id': row['drug_id'],
                'drug_name': row['drug_name'], 'section': row['section'], 'text': row['text'],
                'token_count': row['token_count'],
                'provenance': json.loads(row['provenance_json']),
                'graph_origins': row['graph_origins']})
        response['status'] = 'ok' if response['results'] else 'below_score_threshold'
        return response

    def _encode(self, query):
        from TextRetrieval.engine import encode
        # Refuse silent truncation, as TextRetrieval does.
        if len(self.encoder.tokenizer.encode(query, add_special_tokens=True)) > self.encoder.max_seq_length:
            raise ValueError('Query exceeds the embedding model token limit; use a focused query')
        vector = encode(self.encoder, [query])[0]
        if vector.shape[0] != self.build['embedding_dimensions']:
            raise ValueError('Query embedding dimension does not match the loaded chunks')
        return vector.tolist()

    def _exact(self, vector, drug_keys, sections, top_k):
        conditions = [clause for clause, used in (('c.drug_key IN $drug_keys', drug_keys is not None),
                                                  ('c.section IN $sections', sections is not None))
                      if used]
        query = EXACT_SEARCH % {'label': self.label,
                                'where': 'WHERE ' + ' AND '.join(conditions) if conditions else ''}
        row = read_rows(self.session, query, {
            'dataset': self.dataset, 'signature': self.build['build_signature'],
            'drug_keys': drug_keys, 'sections': sections, 'qvec': vector, 'top_k': top_k})[0]
        return row['eligible'], row['top']

    def _approximate(self, vector, drug_keys, sections, top_k):
        total = read_rows(self.session, INDEXED_COUNT % {'label': self.label})[0]['total']
        if not total:
            return 0, []
        if self._syntax() == 'search':
            query = ANN_SEARCH % {'label': self.label, 'index': safe_name(self.build['index_name'])}
        else:
            query = ANN_PROCEDURE
        allowed_drugs = None if drug_keys is None else set(drug_keys)
        allowed_sections = None if sections is None else set(sections)
        # The index ranks every chunk with this label and the filters apply afterwards,
        # so fetch more candidates until top_k survive or the whole index has been read.
        fetch_k = min(total, max(top_k * 10, 50))
        while True:
            rows = read_rows(self.session, query, {'qvec': vector, 'fetch_k': fetch_k,
                                                   'index_name': self.build['index_name']})
            hits = [row for row in rows
                    if row['dataset'] == self.dataset
                    and row['build_signature'] == self.build['build_signature']
                    and (allowed_drugs is None or row['drug_key'] in allowed_drugs)
                    and (allowed_sections is None or row['section'] in allowed_sections)]
            if len(hits) >= top_k or fetch_k >= total:
                break
            fetch_k = min(total, fetch_k * 4)
        hits.sort(key=lambda row: (-row['neo4j_score'], row['chunk_id']))
        return fetch_k, hits[:top_k]

    def _syntax(self):
        if self.ann_syntax == 'auto':
            self.ann_syntax = 'search' if server_version(self.session) >= (2026, 1) else 'procedure'
        return self.ann_syntax


@contextmanager
def open_session(keys=None):
    """A Neo4j session using DataMapping's credential lookup (neo4jkey/, .env, environment)."""
    from neo4j import GraphDatabase
    from DataMapping.graph.loader import find_keys_file, load_connection
    settings = load_connection(find_keys_file(keys))
    with GraphDatabase.driver(settings['NEO4J_URI'],
                              auth=(settings['NEO4J_USERNAME'], settings['NEO4J_PASSWORD'])) as driver:
        driver.verify_connectivity()
        with driver.session(database=settings.get('NEO4J_DATABASE') or None) as session:
            yield session


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    load = commands.add_parser('load', help='Write chunk nodes and embeddings; create the vector index')
    load.add_argument('--index-dir', type=Path, default=DEFAULT_INDEX_DIR,
                      help='TextRetrieval build folder')
    load.add_argument('--graph-input-dir', type=Path, default=DEFAULT_GRAPH_DIR,
                      help='DataMapping output that --dry-run uses to check section links offline')
    load.add_argument('--batch-size', type=int, default=200)
    load.add_argument('--timeout', type=int, default=300, help='Seconds to wait for the vector index')
    load.add_argument('--dry-run', action='store_true',
                      help='Check files and section links; do not read credentials or connect')
    load.add_argument('--recreate-index', action='store_true',
                      help='Drop and rebuild a vector index whose settings differ from this build')
    load.add_argument('--force', action='store_true',
                      help='Rewrite chunks even when this build is already loaded')
    search = commands.add_parser('search', help='Search loaded chunks with a focused query')
    search.add_argument('--query', required=True)
    search.add_argument('--drug-id', action='append', help='DrugBank ID; repeat to allow several drugs')
    search.add_argument('--section', action='append', help='Label section filter; repeatable')
    patient = commands.add_parser('patient', help='Retrieve evidence for patient JSON files')
    patient.add_argument('--input', type=Path, required=True, help='Patient JSON file or directory')
    for command in (search, patient):
        command.add_argument('--mode', choices=sorted(MODES), help='Which loaded corpus to search')
        command.add_argument('--model-dir', type=Path, default=DEFAULT_MODEL_DIR)
        command.add_argument('--top-k', type=int, default=5)
        command.add_argument('--min-score', type=float, help='Raw cosine cutoff in [-1, 1]')
        command.add_argument('--strategy', choices=STRATEGIES, default='auto')
        command.add_argument('--ann-syntax', choices=ANN_SYNTAXES, default='auto')
        command.add_argument('--output', type=Path, help='Save results to JSON (otherwise print)')
    for command in (load, search, patient):
        command.add_argument('--dataset', default='polypharmacy', help='Loader namespace in Neo4j')
        command.add_argument('--keys', type=Path,
                             help='Neo4j keys file (default: newest .txt in DataMapping/neo4jkey)')
        command.add_argument('-v', '--verbose', action='store_true')
    args = parser.parse_args(argv)
    if not args.dataset.strip():
        parser.error('Require a nonempty dataset')
    if args.command == 'load' and (args.batch_size < 1 or args.timeout < 1):
        parser.error('Require a positive batch size and timeout')
    if args.command != 'load' and (args.top_k < 1 or (
            args.min_score is not None and not -1 <= args.min_score <= 1)):
        parser.error('Require top-k > 0 and min-score in [-1, 1]')
    return args


def _printable(exc):
    """Query errors are safe to show with --verbose; connection and auth errors are not."""
    try:
        from neo4j.exceptions import AuthError, ClientError
    except ImportError:
        return False
    return isinstance(exc, ClientError) and not isinstance(exc, AuthError)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    # Never enable driver debug logs while credentials are in use.
    logging.getLogger('neo4j').setLevel(logging.WARNING)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    try:
        if args.command == 'load':
            build = read_build(args.index_dir)
            if args.dry_run:
                chunk_rows, link_rows = build_rows(build)
                report = dry_run_report(build, chunk_rows, link_rows, args.graph_input_dir,
                                        args.dataset)
                print(json.dumps(report, indent=2))
                return 2 if report['missing_label_sections'] else 0
            with open_session(args.keys) as session:
                summary = load_build(session, build, dataset=args.dataset,
                                     batch_size=args.batch_size, recreate_index=args.recreate_index,
                                     force=args.force, timeout=args.timeout)
            print(json.dumps(summary, indent=2))
            return 0
        with open_session(args.keys) as session:
            retriever = Neo4jChunkRetriever(session, args.model_dir, dataset=args.dataset,
                                            mode=args.mode, strategy=args.strategy,
                                            ann_syntax=args.ann_syntax)
            if args.command == 'search':
                drugs = ({('DrugBank', identifier) for identifier in args.drug_id}
                         if args.drug_id else None)
                result = retriever.search(args.query, top_k=args.top_k, drugs=drugs,
                                          sections=set(args.section) if args.section else None,
                                          min_score=args.min_score)
            else:
                from TextRetrieval.patients import retrieve_patient
                files = ([args.input] if args.input.is_file()
                         else sorted(args.input.glob('patient_*.json')))
                if not files:
                    raise ValueError('No patient JSON files found')
                if args.output and args.output.resolve() in {path.resolve() for path in files}:
                    raise ValueError('Output must not overwrite a patient input')
                result = {'patients': [
                    retrieve_patient(retriever, json.loads(path.read_text(encoding='utf-8')),
                                     top_k=args.top_k, min_score=args.min_score)
                    for path in files]}
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n',
                                   encoding='utf-8')
            print('Saved ' + str(args.output))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ImportError as exc:
        logger.error('Missing dependency (%s). Install DataMapping/requirements.txt and '
                     'TextRetrieval/requirements.txt.', exc.name or exc)
        return 2
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.error('%s', exc)
        return 2
    except ChunkIndexError as exc:
        logger.error('%s', exc)
        return 1
    except Exception as exc:
        # Driver messages can include connection details; print the type and status code only.
        code = getattr(exc, 'code', None)
        logger.error('Neo4j request failed (%s%s). Check connectivity, credentials and the '
                     'server version.', type(exc).__name__, f': {code}' if code else '')
        if args.verbose and _printable(exc):
            logger.error('%s', exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
