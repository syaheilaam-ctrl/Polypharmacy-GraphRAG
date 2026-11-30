"""Regression tests for mapping contracts, failure handling, and patient linking."""
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from DataMapping.mapping.entities import EntityMapper, NODE_FIELDS
from DataMapping.sources.http import CachedClient, APIError
from DataMapping.sources.labels import dailymed, openfda, parse_spl, lookup
from DataMapping.main import main, parse_args
from DataMapping.mapping.outputs import write_csv
from DataMapping.sources.primekg import load_rows
from Patients.show_patients import load_mapping, mapped_patient, patient_relationships

FIELDS = ['relation', 'display_relation'] + [f'{s}_{k}' for s in ('x', 'y')
                                           for k in ('index', 'id', 'type', 'name', 'source')]


def edge(x=('DrugBank', 'drug', 'DB1', 'Alpha'),
         y=('MONDO', 'disease', '12', 'Condition'), relation='indication'):
    row = {'relation': relation, 'display_relation': relation}
    for side, endpoint in (('x', x), ('y', y)):
        row.update({f'{side}_{key}': value for key, value in zip(
            ('source', 'type', 'id', 'name'), endpoint)})
        row[f'{side}_index'] = '1' if side == 'x' else '2'
    return row


class EntityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'nodes.csv'
        self.nodes = [dict(zip(NODE_FIELDS, row)) for row in (
            ('1', '12', 'disease', 'Condition', 'MONDO'),
            ('2', '12', 'effect/phenotype', 'Epistaxis', 'HPO'),
            ('3', 'DB1', 'drug', 'Alpha', 'DrugBank'),
            ('4', '13', 'disease', 'Duplicated', 'MONDO'),
            ('5', '14', 'disease', 'Duplicated', 'MONDO'),
        )]
        write_csv(self.path, self.nodes, NODE_FIELDS)

    def test_exact_ambiguous_and_fuzzy(self):
        mapper = EntityMapper([self.path])
        self.assertEqual(mapper.resolve({'name': 'condition'}, 'conditions')['primekg_id'], '12')
        ambiguous = mapper.resolve({'name': 'Duplicated'}, 'conditions')
        self.assertEqual(ambiguous['status'], 'ambiguous')
        self.assertIsNone(ambiguous['primekg_id'])
        fuzzy = mapper.resolve({'name': 'Conditon'}, 'conditions')
        self.assertEqual(fuzzy['status'], 'review_required')
        self.assertIsNone(fuzzy['primekg_id'])

    def test_synonym_broader_and_missing_target(self):
        mapper = EntityMapper([self.path], {'symptoms': {
            'nosebleeds': {'target': 'Epistaxis', 'kind': 'synonym'},
            'local bleed': {'target': 'Epistaxis', 'kind': 'broader'},
            'dizzy': {'target': 'Dizziness', 'kind': 'synonym'},
        }})
        self.assertEqual(mapper.resolve({'name': 'Nosebleeds'}, 'symptoms')['primekg_source'], 'HPO')
        self.assertIsNone(mapper.resolve({'name': 'Local bleed'}, 'symptoms')['primekg_id'])
        self.assertIsNone(mapper.resolve({'name': 'Dizzy'}, 'symptoms')['primekg_id'])

    def test_input_ids_validate_namespace_and_name(self):
        mapper = EntityMapper([self.path])
        item = {'name': 'Condition', 'primekg_id': '12', 'primekg_source': 'MONDO'}
        self.assertEqual(mapper.resolve(item, 'conditions')['status'], 'mapped')
        self.assertEqual(mapper.resolve(item | {'primekg_source': 'HPO'}, 'conditions')['status'],
                         'invalid_input_id')
        self.assertEqual(mapper.resolve(item | {'name': 'Wrong'}, 'conditions')['status'],
                         'id_name_conflict')

    def test_qualified_condition_can_use_explicit_phenotype_alias(self):
        mapper = EntityMapper([self.path], {'conditions': {
            'specific condition': {'target': 'Epistaxis', 'kind': 'synonym',
                                   'target_type': 'effect/phenotype'}}})
        result = mapper.resolve({'name': 'Specific condition'}, 'conditions')
        self.assertEqual(result['primekg_type'], 'effect/phenotype')

    def test_patient_original_unchanged_invalid_id_cleared(self):
        patient = {'patient_id': 'P', 'conditions': [
            {'name': 'Condition', 'primekg_id': '99', 'primekg_source': 'MONDO'}]}
        mapped, records = EntityMapper([self.path]).map_patient(patient)
        self.assertEqual(patient['conditions'][0]['primekg_id'], '99')
        self.assertIsNone(mapped['conditions'][0]['primekg_id'])
        self.assertEqual(records[0]['status'], 'invalid_input_id')


class LabelTests(unittest.TestCase):
    def test_no_results_is_distinct_from_transport_failure(self):
        client = Mock(trace=[])
        client.get.return_value = None
        self.assertEqual(lookup(client, 'Alpha', 2, 'openfda')['status'], 'no_results')
        client.get.side_effect = APIError('Unavailable', fatal=True)
        result = lookup(client, 'Alpha', 2, 'openfda')
        self.assertEqual(result['status'], 'error')
        self.assertTrue(result['fatal'])

    def test_fatal_dailymed_error_stops_remaining_detail_requests(self):
        client = Mock(trace=[])
        client.get.side_effect = [
            {'metadata': {'total_elements': 2}, 'data': [{'setid': 'one'}, {'setid': 'two'}]},
            APIError('Quota reached', fatal=True)]
        result = lookup(client, 'Alpha', 2, 'dailymed')
        self.assertEqual(client.get.call_count, 2)
        self.assertEqual(len(result['candidates']), 2)
        self.assertTrue(result['fatal'])

    def test_spl_sections_and_explicit_rxcui(self):
        xml = '''<document xmlns="urn:hl7-org:v3"><id root="record"/>
        <versionNumber value="2"/><effectiveTime value="20260101"/>
        <manufacturedProduct><name>Alpha</name></manufacturedProduct>
        <code code="not-rx" codeSystem="other"/>
        <code code="123" codeSystem="2.16.840.1.113883.6.88"/>
        <section><code code="34073-7"/><text>Interaction <paragraph>evidence</paragraph></text></section>
        </document>'''
        result = parse_spl(ET.fromstring(xml), {'setid': 'set'}, 'alpha')
        self.assertEqual(result['rxcui'], ['123'])
        self.assertEqual(result['sections']['drug_interactions'], ['Interaction evidence'])
        self.assertTrue(result['review_required'])
        self.assertEqual(result['version'], '2')

    def test_dailymed_pagination_and_partial_xml(self):
        client = Mock(trace=[])
        client.get.side_effect = [
            {'metadata': {'total_elements': 3}, 'data': [{'setid': 'one'}]},
            {'metadata': {'total_elements': 3}, 'data': [{'setid': 'two'}]},
            ET.fromstring('<document xmlns="urn:hl7-org:v3"/>'), APIError('detail failed')]
        result = lookup(client, 'Alpha', 2, 'dailymed')
        self.assertEqual(result['status'], 'partial_error_review')
        self.assertEqual(len(result['candidates']), 2)
        self.assertTrue(result['search_truncated'])

    def test_openfda_preserves_all_candidates_and_full_sections(self):
        client = Mock()
        labels = [{'id': 'r', 'set_id': 's', 'openfda': {'generic_name': ['Alpha']},
                   'warnings': ['a' * 3000]}, {'set_id': 'combination', 'openfda': {}}]
        client.get.return_value = {'results': labels, 'meta': {'results': {'total': 10}}}
        candidates, total = openfda(client, 'Alpha', 2)
        self.assertEqual(total, 10)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(len(candidates[0]['sections']['warnings'][0]), 3000)
        self.assertGreater(candidates[0]['match_rank'], candidates[1]['match_rank'])
        self.assertIn('substance_name', client.get.call_args.args[1]['search'])

    def test_http_raw_cache_offline_and_auth_not_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            with CachedClient(Path(directory), api_key='secret', delay=0) as client:
                client.session.get = Mock(return_value=Mock(status_code=200, text='{"results": []}'))
                self.assertEqual(client.get('https://api.fda.gov/drug/label.json'), {'results': []})
                client.get('https://api.fda.gov/drug/label.json')
                self.assertEqual(client.session.get.call_count, 1)
                self.assertTrue(client.trace[-1]['cache_hit'])
                cache = next(Path(directory).glob('*.json')).read_text()
                self.assertNotIn('secret', cache)
            with CachedClient(Path(directory), offline=True) as offline:
                self.assertEqual(offline.get('https://api.fda.gov/drug/label.json'), {'results': []})
                with self.assertRaisesRegex(APIError, 'Offline cache miss'):
                    offline.get('https://api.fda.gov/drug/label.json', {'limit': 2})

    def test_404_is_not_automatically_no_results(self):
        with tempfile.TemporaryDirectory() as directory, CachedClient(Path(directory)) as client:
            client.session.get = Mock(return_value=Mock(status_code=404, text='{"error":{"code":"OTHER"}}'))
            with self.assertRaises(APIError):
                client.get('https://api.fda.gov/drug/label.json')


class PipelineTests(unittest.TestCase):
    def test_row_selection_preserves_ids_and_inclusive_range(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'kg.csv'
            write_csv(path, [edge(), edge(), edge()], FIELDS)
            rows = load_rows(path, n=None, start=1, end=2, select='first', chunk_rows=1)
            self.assertEqual(list(rows.index), [1, 2])
            self.assertEqual(rows.iloc[0]['y_id'], '12')

    def test_viewer_matches_reversed_edges_and_namespaces(self):
        patient = {'medications': [{'drugbank_id': 'DB1'}], 'conditions': [
            {'primekg_source': 'MONDO', 'primekg_id': '12'}]}
        reversed_edge = edge(('MONDO', 'disease', '12', 'Condition'),
                             ('DrugBank', 'drug', 'DB1', 'Alpha'))
        wrong_namespace = edge(y=('HPO', 'effect/phenotype', '12', 'Other'))
        self.assertEqual(len(patient_relationships(patient, [reversed_edge, wrong_namespace])), 1)

    def test_end_to_end_snapshot_and_viewer_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            kg, patient_file = root / 'kg.csv', root / 'patient.json'
            write_csv(kg, [edge(), edge()], FIELDS)
            patient_file.write_text(json.dumps({'patient_id': 'P', 'name': 'Test', 'age': 70,
                'sex': 'F', 'conditions': [{'name': 'Condition'}],
                'medications': [{'drug_name': 'Alpha', 'drugbank_id': 'DB1'}]}))
            saved = root / 'saved.json'
            label = {'setid': 's', 'match': 'exact_generic_name', 'rxcui': [],
                     'sections': {'warnings': ['evidence' * 1000]}}
            saved.write_text(json.dumps([{'source': 'DrugBank', 'entity_id': 'DB1', 'name': 'Alpha',
                'apis': {api: {'status': 'candidates_review_required', 'candidates': [label],
                              'total_reported': 1} for api in ('openfda', 'dailymed')}}]))
            output = root / 'output'
            args = ['--input', str(kg), '--patients', str(patient_file), '--output', str(output),
                    '--select', 'first', '--all-rows', '--saved-labels', str(saved), '--offline']
            with patch('requests.Session.get', side_effect=AssertionError('Unexpected network')):
                self.assertEqual(main(args), 0)
            drugs, relationships = load_mapping(output)
            self.assertEqual(len(drugs), 1)
            self.assertEqual(len(relationships), 2)
            patient = json.loads(patient_file.read_text())
            normalized = mapped_patient(patient, patient_file, output)
            self.assertEqual(normalized['conditions'][0]['primekg_id'], '12')
            self.assertEqual(len(patient_relationships(normalized, relationships)), 2)
            with (output / 'label_candidates.csv').open(encoding='utf-8-sig', newline='') as f:
                self.assertEqual(len(next(csv.DictReader(f))['warnings']), 1500)
            section = json.loads((output / 'label_sections.jsonl').read_text().splitlines()[0])
            self.assertEqual(len(section['text']), 8000)
            manifest = json.loads((output / 'manifest.json').read_text())
            self.assertEqual(manifest['counts']['network_requests'], 0)
            with (output / 'primekg_fda_labels.csv').open(encoding='utf-8-sig', newline='') as f:
                self.assertEqual(next(csv.DictReader(f))['fda_status'], 'found')
            # Reading the previous outputs as inputs must hash them before replacement.
            old_hash = hashlib.sha256((output / 'mapping_full.json').read_bytes()).hexdigest()
            offline_args = args.copy()
            offline_args[offline_args.index(str(saved))] = str(output / 'mapping_full.json')
            self.assertEqual(main(offline_args), 0)
            updated = json.loads((output / 'manifest.json').read_text())
            self.assertEqual(updated['inputs']['saved_labels']['sha256'], old_hash)
            self.assertEqual(main(['--report-only', '--output', str(output)]), 0)
            patient_file.write_text(patient_file.read_text() + ' ')
            self.assertEqual(mapped_patient(patient, patient_file, output), patient)


if __name__ == '__main__':
    unittest.main()
