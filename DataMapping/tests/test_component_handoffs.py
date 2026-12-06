# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Offline check that the DataMapping, Neo4j loader and TextRetrieval entry points still match what LLMReport calls.
# Output: Prints unittest results; writes no files.
"""Check the interfaces used by the unchanged teammate components, offline."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ComponentHandoffs(unittest.TestCase):
    def test_mapping_api_is_the_current_implementation(self):
        from DataMapping.main import EntityMapper as current
        from DataMapping.mapping.entities import EntityMapper
        self.assertIs(EntityMapper, current)

    def test_legacy_inputs_match_canonical_inputs(self):
        for name in ('aliases.json', 'sample_primekg.csv'):
            self.assertEqual((ROOT/'DataMapping'/name).read_bytes(),
                             (ROOT/'DataMapping/input'/name).read_bytes())

    def test_dummy_records_map_through_llmreport(self):
        from LLMReport.medication_report import map_patient, parse_record
        paths = sorted((ROOT/'DummyPatientRecord').glob('patient_*.txt'))
        self.assertEqual(len(paths), 4)
        with tempfile.TemporaryDirectory() as folder:
            for path in paths:
                patient = parse_record(path)
                mapped = map_patient(patient, Path(folder))
                self.assertEqual(mapped['patient_id'], patient['patient_id'])
                self.assertEqual(len(mapped['medications']), len(patient['medications']))
                for medication in mapped['medications']:
                    self.assertEqual(medication['primekg_mapping']['status'], 'mapped')

    def test_text_cli_accepts_prepare_arguments(self):
        try:
            from TextRetrieval.main import main
            from TextRetrieval.engine import main as current, parse_args
        except ImportError as exc:
            if 'Application Control policy' in str(exc):
                self.skipTest('Host Application Control blocks the installed FAISS DLL')
            raise
        self.assertIs(main, current)
        args = parse_args(['build', '--demo', '--input', 'labels.jsonl', '--output', 'index'])
        self.assertTrue(args.demo)
        self.assertEqual(args.output, Path('index'))

    def test_graph_import_dry_run(self):
        from DataMapping.neo4j_loader import main
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = main(['--input-dir', str(ROOT/'DataMapping/output'), '--dry-run'])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.getvalue())['dry_run'])

    def test_graph_retrieval_imports(self):
        from GraphRetrieval.combined_retrieval import CombinedRetriever
        from TextRetrieval.patients import retrieve_patient
        from TextRetrieval import retrieve_patient as current
        self.assertIs(retrieve_patient, current)
        self.assertTrue(callable(CombinedRetriever))


if __name__ == '__main__':
    unittest.main()
