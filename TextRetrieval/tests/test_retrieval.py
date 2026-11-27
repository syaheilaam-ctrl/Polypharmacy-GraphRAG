"""Deterministic regression tests; no model download or external APIs required."""
import csv
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from TextRetrieval.corpus import prepare_sections, chunk_sections, load_reviews
from TextRetrieval.engine import build_index, Retriever, write_json
from TextRetrieval.patients import retrieve_patient


class Tokenizer:
    def num_special_tokens_to_add(self, pair=False):
        return 2

    def encode(self, text, add_special_tokens=True):
        return [1] * (len(re.findall(r'\S+', text)) + (2 if add_special_tokens else 0))

    def __call__(self, text, **kwargs):
        return {'offset_mapping': [m.span() for m in re.finditer(r'\S+', text)]}


class Encoder:
    tokenizer = Tokenizer()
    max_seq_length = 64

    def encode(self, texts, **kwargs):
        return np.array([[text.lower().count('cough'), text.lower().count('bleeding'), 0.1]
                         for text in texts], dtype='float32')


def section(drug='A', text='Cough may occur.', api='openfda', setid='s1'):
    return {'drug_id': drug, 'drug_source': 'DrugBank', 'drug_name': 'Drug ' + drug,
            'section': 'warnings', 'text': text, 'api': api, 'setid': setid,
            'section_id': f'{drug}:{api}:{setid}:warnings', 'review_required': True,
            'label_url': 'https://example.org/' + setid}


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpus = self.root / 'labels.jsonl'
        self.output = self.root / 'index'
        self.model = self.root / 'model'
        self.model.mkdir()
        (self.model / 'config.json').write_text('{}')

    def save(self, rows):
        self.corpus.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

    def build(self, **kwargs):
        with patch('TextRetrieval.engine.load_encoder', return_value=Encoder()):
            return build_index(self.corpus, self.output, self.model,
                               max_tokens=40, overlap=5, **kwargs)

    def retriever(self):
        return Retriever(self.output, self.model, encoder=Encoder())

    def test_review_is_required_by_default(self):
        self.save([section()])
        with self.assertRaises(ValueError):
            prepare_sections(self.corpus)
        with self.assertRaises(ValueError):
            self.build()

    def test_reviews_select_exact_drug_source_and_setid(self):
        self.save([section(), section(drug='B'), section(api='dailymed')])
        path = self.root / 'reviews.csv'
        fields = ['drug_id', 'api', 'setid', 'decision', 'reason', 'reviewer']
        with path.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerow(dict(zip(fields, ['A', 'openfda', 's1', 'keep', 'Matched product', 'Reviewer'])))
        reviews = load_reviews(path)
        rows, counts = prepare_sections(self.corpus, reviews=reviews)
        self.assertEqual(counts['excluded_sections'], 2)
        self.assertEqual(rows[0]['origins'][0]['review']['reviewer'], 'Reviewer')
        manifest = self.build(review_path=path)
        self.assertEqual(manifest['settings']['mode'], 'approved')

    def test_duplicate_sources_merge_without_losing_citations(self):
        self.save([section(), section(api='dailymed'), section(drug='B')])
        rows, counts = prepare_sections(self.corpus, demo=True)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]['origins']), 2)
        self.assertEqual(counts['selected_sections'], 3)

    def test_chunk_budget_overlap_coverage_and_stable_ids(self):
        text = ' '.join(f'word{n}' for n in range(130)) + '.'
        self.save([section(text=text)])
        rows, _ = prepare_sections(self.corpus, demo=True)
        chunks = chunk_sections(rows, Tokenizer(), max_tokens=40, overlap=5, model_limit=64)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(c['token_count'] <= 40 for c in chunks))
        spans = [c['provenance'][0] for c in chunks]
        self.assertEqual(spans[0]['start_char'], 0)
        self.assertEqual(spans[-1]['end_char'], len(text))
        self.assertTrue(all(b['start_char'] < a['end_char'] for a, b in zip(spans, spans[1:])))
        again = chunk_sections(rows, Tokenizer(), max_tokens=40, overlap=5, model_limit=64)
        self.assertEqual([c['chunk_id'] for c in chunks], [c['chunk_id'] for c in again])

    def test_bad_chunk_settings_fail(self):
        with self.assertRaises(ValueError):
            chunk_sections([], Tokenizer(), max_tokens=80, model_limit=64)
        with self.assertRaises(ValueError):
            chunk_sections([], Tokenizer(), max_tokens=40, overlap=40)

    def test_saved_search_cosine_ranking_and_filter_before_topk(self):
        self.save([section(), section(drug='B', text='Bleeding bleeding bleeding.')])
        self.build(demo=True)
        retrieval = self.retriever()
        result = retrieval.search('bleeding', top_k=1)
        self.assertEqual(result['results'][0]['drug_id'], 'B')
        filtered = retrieval.search('bleeding', top_k=1, drugs={('DrugBank', 'A')})
        self.assertEqual(filtered['results'][0]['drug_id'], 'A')
        self.assertTrue(-1 <= filtered['results'][0]['score'] <= 1.00001)
        self.assertEqual(filtered['mode'], 'demo_unreviewed')

    def test_missing_drug_and_section_do_not_return_other_evidence(self):
        self.save([section()])
        self.build(demo=True)
        retrieval = self.retriever()
        result = retrieval.search('cough', drugs={('MONDO', 'A')})
        self.assertEqual(result['status'], 'no_eligible_evidence')
        self.assertEqual(result['results'], [])
        self.assertEqual(retrieval.search('cough', sections={'absent'})['results'], [])

    def test_threshold_query_length_and_empty_query(self):
        self.save([section()])
        self.build(demo=True)
        retrieval = self.retriever()
        self.assertEqual(retrieval.search('bleeding', min_score=0.99)['status'], 'below_score_threshold')
        with self.assertRaises(ValueError):
            retrieval.search(' ')
        with self.assertRaises(ValueError):
            retrieval.search('word ' * 100)

    def test_corrupt_artifact_and_changed_model_are_rejected(self):
        self.save([section()])
        self.build(demo=True)
        config = self.model / 'config.json'
        config.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError, 'model differs'):
            self.retriever()
        config.write_text('{}')
        with (self.output / 'chunks.jsonl').open('a') as stream:
            stream.write('\n')
        with self.assertRaisesRegex(ValueError, 'artifact'):
            self.retriever()

    def test_unchanged_build_reuses_embeddings_and_source_change_rebuilds(self):
        self.save([section()])
        first = self.build(demo=True)
        with patch('TextRetrieval.engine.load_encoder', side_effect=AssertionError('Should reuse')):
            second = build_index(self.corpus, self.output, self.model, demo=True, max_tokens=40, overlap=5)
        self.assertEqual(first['build_signature'], second['build_signature'])
        self.save([section(text='Different cough evidence.')])
        third = self.build(demo=True)
        self.assertNotEqual(first['build_signature'], third['build_signature'])

    def test_patient_queries_do_not_use_notes_or_graph_or_other_drugs(self):
        self.save([section()])
        self.build(demo=True)
        patient = {'patient_id': 'P', 'notes': 'SECRET EXPECTED ANSWER',
                   'medications': [{'drug_name': 'Drug A', 'drugbank_id': 'A'},
                                   {'drug_name': 'Unknown', 'drugbank_id': 'missing'}],
                   'symptoms': [{'name': 'cough'}], 'conditions': [], 'labs': []}
        output = retrieve_patient(self.retriever(), patient, top_k=1)
        self.assertEqual(output['medication_coverage'][1]['status'], 'no_indexed_label_evidence')
        self.assertNotIn('SECRET', json.dumps(output))
        self.assertTrue(all(r['drug_id'] == 'A' for q in output['queries'] for r in q['results']))

    def test_no_approved_sections_does_not_replace_existing_index(self):
        self.save([section()])
        self.build(demo=True)
        previous = (self.output / 'manifest.json').read_text()
        path = self.root / 'empty.csv'
        path.write_text('drug_id,api,setid,decision,reason,reviewer\n')
        with self.assertRaisesRegex(ValueError, 'No eligible'):
            self.build(review_path=path)
        self.assertEqual((self.output / 'manifest.json').read_text(), previous)


if __name__ == '__main__':
    unittest.main()
