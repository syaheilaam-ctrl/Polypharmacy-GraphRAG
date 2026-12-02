# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline: Synthetic adversarial fixtures to analysis/evaluation contract checks.
# Output: unittest results; no clinical claims or external services.
"""Run with python -m unittest Evaluation.checks."""
import copy
import unittest

from Analysis.main import analyze
from Evaluation.main import entity_metrics, evaluate_evidence


def fixture():
    row = {'patient_id': 'P', 'category': 'symptoms', 'item_index': '0',
           'query': 'Bleeding', 'method': 'exact_name', 'status': 'mapped',
           'primekg_source': 'HPO', 'primekg_type': 'effect/phenotype', 'primekg_id': '1'}
    reference = {'patient_id': 'P', 'category': 'symptoms', 'item_index': '0',
                 'query': 'Bleeding', 'expected_action': 'link', 'expected_source': 'HPO',
                 'expected_type': 'effect/phenotype', 'expected_id': '1',
                 'challenge': 'namespace', 'rationale': 'Synthetic target'}
    patient = {'patient_id': 'P', 'mode': 'demo_unreviewed', 'budget_tokens': 100,
               'coverage': {}, 'packages': {
                   'text_only': {'items': ['T1'], 'tokens': 5, 'omitted': 0},
                   'graph_only': {'items': ['G1'], 'tokens': 5, 'omitted': 0},
                   'combined': {'items': ['T1', 'G1'], 'tokens': 10, 'omitted': 0}},
               'evidence': {'T1': {'kind': 'label_passage', 'text': 'Label excerpt',
                                    'labels': [{'set_id': 'x', 'review_required': True}]},
                            'G1': {'kind': 'graph_fact', 'text': 'Graph statement',
                                   'provenance': [{'kg_row': 1}]}}}
    return row, reference, {'patients': [patient]}


class Contracts(unittest.TestCase):
    def test_wrong_namespace_counts_fp_and_fn(self):
        row, ref, _ = fixture()
        row['primekg_source'] = 'MONDO'
        score, _ = entity_metrics([row], [ref])
        self.assertEqual((score['true_positive'], score['false_positive'], score['false_negative']), (0, 1, 1))

    def test_abstention_not_counted_as_correct_link(self):
        row, ref, _ = fixture()
        row['status'] = 'review_required'
        score, _ = entity_metrics([row], [ref])
        self.assertIsNone(score['precision'])
        self.assertEqual(score['recall'], 0)

    def test_correct_abstention(self):
        row, ref, _ = fixture()
        row['status'] = 'not_in_catalog'
        ref.update(expected_action='abstain', expected_source='', expected_type='', expected_id='')
        score, _ = entity_metrics([row], [ref])
        self.assertEqual(score['decision_accuracy'], 1)
        self.assertIsNone(score['f1'])

    def test_missing_reference_rejected(self):
        row, _, _ = fixture()
        with self.assertRaises(ValueError):
            entity_metrics([row], [])

    def test_duplicate_reference_rejected(self):
        row, ref, _ = fixture()
        with self.assertRaises(ValueError):
            entity_metrics([row], [ref, ref])

    def test_unknown_handle_rejected(self):
        row, _, data = fixture()
        data['patients'][0]['packages']['combined']['items'].append('T999')
        with self.assertRaises(KeyError):
            analyze(data, [row])

    def test_arm_leakage_rejected(self):
        row, _, data = fixture()
        data['patients'][0]['packages']['text_only']['items'] = ['G1']
        with self.assertRaises(ValueError):
            analyze(data, [row])

    def test_budget_violation_rejected(self):
        row, _, data = fixture()
        data['patients'][0]['packages']['combined']['tokens'] = 101
        with self.assertRaises(ValueError):
            analyze(data, [row])

    def test_tampered_claim_detected(self):
        row, _, data = fixture()
        reports, _ = analyze(data, [row])
        reports[0]['claims'][0]['text'] = 'Unsupported claim'
        results = evaluate_evidence(reports, data)
        self.assertEqual(results[0]['citation_validity'], 1)
        self.assertEqual(results[0]['verbatim_evidence_rate'], 0)
        self.assertIsNone(results[0]['reviewed_risk_support'])

    def test_out_of_arm_citation_detected(self):
        row, _, data = fixture()
        reports, _ = analyze(data, [row])
        reports[0]['claims'][0] = copy.deepcopy(reports[1]['claims'][0])
        result = evaluate_evidence(reports, data)[0]
        self.assertEqual(result['citation_validity'], 0)

    def test_unknown_review_rejected(self):
        row, _, data = fixture()
        reports, _ = analyze(data, [row])
        review = {'patient_id': 'P', 'arm': 'combined', 'citation': 'T999',
                  'relevant': 'yes', 'supports_patient_risk': 'no',
                  'reviewer': 'tester', 'reason': 'Synthetic'}
        with self.assertRaises(ValueError):
            evaluate_evidence(reports, data, [review])


if __name__ == '__main__':
    unittest.main()
