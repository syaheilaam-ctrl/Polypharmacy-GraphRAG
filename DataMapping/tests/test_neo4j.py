"""Offline tests for the unified output -> Neo4j handoff."""
import contextlib
import copy
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from DataMapping.graph import loader
from DataMapping.graph.build import build_graph_rows, summarize


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.edges = [dict(kg_row='7', relation='drug-protein', x_source='DrugBank',
            x_type='drug', x_id='1', x_name='Example', y_source='NCBI',
            y_type='gene/protein', y_id='1', y_name='Target')]
        candidate = dict(setid='same-set', version='1', product_names=['Example'],
            sections={'warnings': ['Full warning ' * 400]}, metadata={
                'manufacturer_name': ['Maker'], 'route': ['ORAL'],
                'pharm_class_epc': ['Class [EPC]']})
        self.full = [dict(lookup_id='drug-1', source='DrugBank', entity_id='1',
            name='Example', apis={api: dict(status='found', candidates=[copy.deepcopy(candidate)])
                                 for api in ('dailymed', 'openfda')})]
        self.save()

    def write_csv(self, name, rows):
        with (self.folder / name).open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def save(self):
        self.write_csv('relationships_mapped.csv', self.edges)
        (self.folder / 'mapping_full.json').write_text(json.dumps(self.full), encoding='utf-8')

    def test_both_apis_namespace_identity_full_text_and_metadata(self):
        graph = build_graph_rows(self.folder)
        counts = summarize(graph)
        self.assertEqual(counts['entities'], 2)  # Same bare ID, different namespaces/types.
        self.assertEqual(counts['label_snapshots'], 2)
        self.assertEqual(counts['labels_by_api'], {'dailymed': 1, 'openfda': 1})
        self.assertGreater(len(graph['labels'][0]['sections'][0]['text']), 1500)
        self.assertEqual(graph['labels'][0]['manufacturers'], ['Maker'])
        self.assertEqual(graph['labels'][0]['pharm_classes'], ['Class'])
        self.assertTrue(all(link['review_required'] for link in graph['drug_label_links']))
        self.assertEqual(len(graph['edges_by_type']['DRUG_PROTEIN']), 1)

    def test_versions_and_cache_changes(self):
        original = build_graph_rows(self.folder)
        self.full[0]['apis']['dailymed']['candidates'][0]['requests'] = [{'cache_hit': True}]
        self.save()
        self.assertEqual(original['labels'], build_graph_rows(self.folder)['labels'])
        newer = copy.deepcopy(self.full[0]['apis']['dailymed']['candidates'][0])
        newer['version'] = '2'
        self.full[0]['apis']['dailymed']['candidates'].append(newer)
        self.save()
        self.assertEqual(summarize(build_graph_rows(self.folder))['label_snapshots'], 3)

    def test_no_labels_keeps_drug_and_edges(self):
        for result in self.full[0]['apis'].values():
            result.update(status='not_found', candidates=[])
        self.save()
        graph = build_graph_rows(self.folder)
        self.assertEqual(summarize(graph)['relationships'], 1)
        self.assertEqual(summarize(graph)['drug_entities'], 1)
        self.assertEqual(graph['labels'], [])
        self.assertIn('not_found', graph['drugs'][0]['statuses_json'])

    def test_only_accepted_patient_nodes_added(self):
        self.write_csv('nodes.csv', [dict(node_source='MONDO', node_type='disease',
            node_id=str(i), node_name='Disease ' + str(i)) for i in (1, 2)])
        self.write_csv('patient_entities.csv', [dict(status=status, primekg_source='MONDO',
            primekg_type='disease', primekg_id=str(i)) for status, i in
            [('mapped', 1), ('review_required', 2)]])
        graph = build_graph_rows(self.folder)
        self.assertEqual(summarize(graph)['entities'], 3)
        self.assertEqual([row['id'] for row in graph['nodes_by_label']['Disease']], ['1'])

    def test_conflicting_edge_rejected(self):
        duplicate = dict(self.edges[0], y_id='2')
        self.edges.append(duplicate)
        self.save()
        with self.assertRaisesRegex(ValueError, 'Conflicting edges'):
            build_graph_rows(self.folder)

    def test_untraceable_candidate_rejected(self):
        del self.full[0]['apis']['dailymed']['candidates'][0]['setid']
        self.save()
        with self.assertRaisesRegex(ValueError, 'SetID'):
            build_graph_rows(self.folder)

    def test_dry_run_never_reads_keys_or_connects(self):
        with patch.object(loader, 'find_keys_file', side_effect=AssertionError('credentials read')):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(loader.main(['--dry-run', '--input-dir', str(self.folder)]), 0)
        self.assertTrue(json.loads(output.getvalue())['dry_run'])

    def test_batched_writes_have_dataset_and_stable_merge_keys(self):
        graph = build_graph_rows(self.folder)
        session, tx = Mock(), Mock()
        session.execute_write.side_effect = lambda work: work(tx)
        loader.load_graph(session, graph, batch_size=1, dataset='test-only')
        self.assertGreater(tx.run.call_count, 5)
        for call in tx.run.call_args_list:
            self.assertEqual(call.kwargs['dataset'], 'test-only')
            self.assertEqual(len(call.kwargs['rows']), 1)
            if call.args[0] != loader.DRUG_STATUS_QUERY:
                self.assertIn('MERGE', call.args[0])
        self.assertIn('old.mapping_key IN row.link_keys', loader.DRUG_STATUS_QUERY)

    def test_connection_precedence_with_fake_secrets(self):
        keys = self.folder / 'keys.txt'
        keys.write_text('NEO4J_URI=neo4j://fake\nNEO4J_USERNAME=file-user\nNEO4J_PASSWORD=fake\n')
        (self.folder / '.env').write_text('NEO4J_USERNAME=dotenv-user\n')
        with patch.object(loader, 'HERE', self.folder), patch.dict(os.environ,
                {'NEO4J_PASSWORD': 'env-fake'}, clear=True):
            settings = loader.load_connection(keys)
        self.assertEqual(settings['NEO4J_USERNAME'], 'dotenv-user')
        self.assertEqual(settings['NEO4J_PASSWORD'], 'env-fake')

    def test_wipe_scoped_to_loader_dataset(self):
        session = Mock()
        session.run.return_value.single.side_effect = [{'deleted': 3}, {'deleted': 0}]
        loader.wipe(session, 'test-only')
        self.assertEqual(session.run.call_count, 2)
        for call in session.run.call_args_list:
            self.assertIn('n:PGRMapping {dataset: $dataset}', call.args[0])
            self.assertEqual(call.kwargs['dataset'], 'test-only')


if __name__ == '__main__':
    unittest.main()
