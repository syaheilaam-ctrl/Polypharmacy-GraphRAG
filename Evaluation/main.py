# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline: Entity references and analysis reports to entity and evidence evaluation.
# Output: metrics.json, entity_results.csv, arm_comparison.csv, and evaluation.txt.
"""Evaluate namespace-aware entity links and compare three evidence arms offline."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from Analysis.main import ARMS, digest, read_json, read_rows, write_json, write_rows


def fraction(a, b):
    return a / b if b else None


def exact_name_baseline(predictions, nodes_path):
    """Surface-name ablation: no supplied IDs, aliases, fuzzy links, or type overrides."""
    def normalize(text):
        return ' '.join(re.sub(r'[\W_]+', ' ', text.casefold()).split())
    wanted = {normalize(row['query']) for row in predictions}
    names = {}
    with Path(nodes_path).open(encoding='utf-8-sig', newline='') as stream:
        import csv
        for node in csv.DictReader(stream):
            name = normalize(node['node_name'])
            if name in wanted:
                target = node['node_source'], node['node_type'], node['node_id']
                names.setdefault(name, set()).add(target)
    types = {'medications': {'drug'}, 'conditions': {'disease'},
             'symptoms': {'effect/phenotype', 'phenotype', 'effect', 'symptom'}}
    result = []
    for row in predictions:
        candidates = [target for target in names.get(normalize(row['query']), set())
                      if target[1] in types[row['category']]]
        target = candidates[0] if len(candidates) == 1 else ('', '', '')
        result.append(row | {'status': 'mapped' if len(candidates) == 1 else 'unmapped',
                             'method': 'exact_name_baseline', 'primekg_source': target[0],
                             'primekg_type': target[1], 'primekg_id': target[2]})
    return result


def entity_metrics(predictions, reference):
    """A wrong accepted link is both an FP and a missed correct target (FN)."""
    def key(row):
        return row['patient_id'], row['category'], row['item_index']
    def indexed(rows):
        result = {key(r): r for r in rows}
        if len(result) != len(rows):
            raise ValueError('Duplicate entity occurrence key')
        return result
    predicted, expected = indexed(predictions), indexed(reference)
    if not expected or predicted.keys() != expected.keys():
        raise ValueError('Reference must cover exactly the predicted entity occurrences')
    tp = fp = fn = correct = abstained = 0
    details = []
    for identity, gold in expected.items():
        row = predicted[identity]
        if row['query'] != gold['query']:
            raise ValueError(f'Query mismatch for {identity}')
        accepted = row['status'] == 'mapped'
        target = (gold['expected_source'], gold['expected_type'], gold['expected_id'])
        if gold['expected_action'] not in {'link', 'abstain'}:
            raise ValueError('Reference expected_action must be link or abstain')
        linkable = gold['expected_action'] == 'link'
        if linkable != all(target) or (not linkable and any(target)):
            raise ValueError('Reference link needs source/type/ID; abstain must have none')
        observed = (row['primekg_source'], row['primekg_type'], row['primekg_id'])
        hit = accepted and linkable and observed == target
        tp += hit
        fp += accepted and not hit
        fn += linkable and not hit
        abstained += not accepted
        ok = hit or (not accepted and not linkable)
        correct += ok
        details.append({'patient_id': identity[0], 'category': identity[1], 'item_index': identity[2],
                        'query': row['query'], 'method': row['method'], 'status': row['status'],
                        'expected_action': gold['expected_action'], 'correct': ok,
                        'predicted_target': '|'.join(observed), 'expected_target': '|'.join(target),
                        'challenge': gold['challenge'], 'rationale': gold['rationale']})
    return {'n': len(expected), 'true_positive': tp, 'false_positive': fp, 'false_negative': fn,
            'precision': fraction(tp, tp + fp), 'recall': fraction(tp, tp + fn),
            'f1': fraction(2 * tp, 2 * tp + fp + fn), 'decision_accuracy': fraction(correct, len(expected)),
            'abstention_rate': fraction(abstained, len(expected))}, details


def evaluate_evidence(reports, retrieval, reviews=None):
    patients = {p['patient_id']: p for p in retrieval['patients']}
    expected = {(pid, arm) for pid in patients for arm in ARMS}
    if len(reports) != len(expected) or {(r['patient_id'], r['arm']) for r in reports} != expected:
        raise ValueError('Analysis must contain exactly one report per patient and arm')
    reviewed = {}
    for row in reviews or []:
        key = row['patient_id'], row['arm'], row['citation']
        if key in reviewed:
            raise ValueError('Duplicate evidence review')
        if row['relevant'] not in {'yes', 'no'} or row['supports_patient_risk'] not in {'yes', 'no'}:
            raise ValueError('Completed reviews require yes/no labels')
        if not row['reviewer'].strip() or not row['reason'].strip():
            raise ValueError('Completed reviews require reviewer and reason')
        reviewed[key] = row
    comparison, known = [], set()
    for report in reports:
        pid, arm = report['patient_id'], report['arm']
        source = patients[pid]
        allowed = set(source['packages'][arm]['items'])
        claims = report['claims']
        citations = [c['citation'] for c in claims]
        if len(citations) != len(set(citations)):
            raise ValueError('Duplicate report citations')
        valid = exact = 0
        labels = []
        for claim in claims:
            handle = claim['citation']
            key = pid, arm, handle
            known.add(key)
            valid += handle in allowed
            item = source['evidence'].get(handle, {})
            exact += handle in allowed and claim['text'] == item.get('text')
            if key in reviewed:
                labels.append(reviewed[key])
        kinds = Counter(c['kind'] for c in claims)
        comparison.append({'patient_id': pid, 'arm': arm, 'claims': len(claims),
                           'graph_facts': kinds['graph_fact'], 'label_passages': kinds['label_passage'],
                           'tokens': report['tokens'], 'budget_tokens': report['budget_tokens'],
                           'package_coverage': fraction(len(set(citations) & allowed), len(allowed)),
                           'citation_validity': fraction(valid, len(claims)),
                           'verbatim_evidence_rate': fraction(exact, len(claims)),
                           'with_provenance': sum(bool(c['provenance']) for c in claims),
                           'unreviewed_label_passages': sum(c['review_required'] for c in claims),
                           'reviewed_claims': len(labels),
                           'reviewed_relevance': fraction(sum(r['relevant'] == 'yes' for r in labels), len(labels)),
                           'reviewed_risk_support': fraction(sum(r['supports_patient_risk'] == 'yes' for r in labels), len(labels))})
    if reviewed.keys() - known:
        raise ValueError('Review references an unknown patient/arm/citation')
    return comparison


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--analysis', type=Path, default=ROOT / 'Analysis/output/analysis.json')
    parser.add_argument('--retrieval', type=Path, default=ROOT / 'GraphRetrieval/output/combined_all_patients.json')
    parser.add_argument('--entities', type=Path, default=ROOT / 'DataMapping/output/patient_entities.csv')
    parser.add_argument('--reference', type=Path, default=ROOT / 'Evaluation/input/entity_reference.csv')
    parser.add_argument('--nodes', type=Path, default=ROOT / 'DataMapping/output/nodes.csv')
    parser.add_argument('--reviews', type=Path, help='Completed evidence review CSV; omit for structural checks only')
    parser.add_argument('--output', type=Path, default=ROOT / 'Evaluation/output')
    parser.add_argument('--submission-snapshot', action='store_true',
                        help='Refresh the descriptive submission text from this evaluation and its analysis input')
    args = parser.parse_args(argv)
    analysis = read_json(args.analysis)
    # Prevent evaluating stale reports against a different retrieval/mapping snapshot.
    for source in (args.retrieval, args.entities):
        resolved = source.resolve()
        name = str(resolved.relative_to(ROOT) if resolved.is_relative_to(ROOT) else resolved)
        if analysis['sources_sha256'].get(name) != digest(source):
            raise ValueError('Analysis input changed; rerun Analysis before evaluation: ' + str(source))
    predictions, reference = read_rows(args.entities), read_rows(args.reference)
    metrics, details = entity_metrics(predictions, reference)
    baseline, baseline_details = entity_metrics(exact_name_baseline(predictions, args.nodes), reference)
    comparison = evaluate_evidence(analysis['reports'], read_json(args.retrieval),
                                   read_rows(args.reviews) if args.reviews else None)
    args.output.mkdir(parents=True, exist_ok=True)
    result = {'schema_version': 1, 'entity_linking': metrics, 'exact_name_baseline': baseline,
              'ablation_note': 'Surface names only versus the saved pipeline with supplied ID validation, aliases, and explicit type overrides. Same development cases; not a held-out experiment.',
              'unique_mentions': len({(r['category'], r['query']) for r in predictions}),
              'arms': comparison,
              'reference_status': 'Author-created development reference after inspecting mapping and catalog; not independent gold or held-out evaluation.',
              'clinical_risk_precision_recall_f1': None,
              'limitations': 'Verbatim citation checks measure extraction integrity, not relevance, clinical support, or superiority. Human review is optional and separately reported.',
              'sources_sha256': {str(p.relative_to(ROOT) if p.is_relative_to(ROOT) else p): digest(p)
                                 for p in [args.analysis.resolve(), args.retrieval.resolve(),
                                           args.entities.resolve(), args.reference.resolve(), args.nodes.resolve()]
                                 + ([args.reviews.resolve()] if args.reviews else [])}}
    write_json(args.output / 'metrics.json', result)
    write_rows(args.output / 'entity_results.csv', details, list(details[0]))
    write_rows(args.output / 'exact_name_results.csv', baseline_details, list(baseline_details[0]))
    write_rows(args.output / 'arm_comparison.csv', comparison, list(comparison[0]))
    text = ['DEVELOPMENT EVALUATION', result['reference_status'], result['limitations'],
            f"Entity occurrences: {metrics['n']}; TP={metrics['true_positive']}, FP={metrics['false_positive']}, FN={metrics['false_negative']}",
            f"Link precision={metrics['precision']}; recall={metrics['recall']}; F1={metrics['f1']}",
            f"Exact-name-only baseline: precision={baseline['precision']}; recall={baseline['recall']}; F1={baseline['f1']}",
            result['ablation_note'],
            'These scores describe agreement with development annotations, not generalization.',
            'Clinical risk precision/recall/F1: unavailable (no independently reviewed risk reference).', '']
    for row in comparison:
        text.append(f"{row['patient_id']} {row['arm']}: {row['claims']} extracts, "
                    f"{row['graph_facts']} graph facts, {row['label_passages']} label passages, "
                    f"{row['tokens']}/{row['budget_tokens']} tokens; "
                    f"citation validity={row['citation_validity']}; reviewed={row['reviewed_claims']}")
    (args.output / 'evaluation.txt').write_text('\n'.join(text) + '\n', encoding='utf-8')
    if args.submission_snapshot:
        submission = ROOT / 'Documentations/submission items'
        submission.mkdir(parents=True, exist_ok=True)
        extracts = ['EXTRACTIVE PATIENT REPORTS', analysis['reports'][0]['limitations']]
        for report in analysis['reports']:
            extracts += ['', report['patient_id'] + ' / ' + report['arm']]
            for claim in report['claims']:
                import json
                extracts += [f"[{claim['citation']}] {claim['text']}",
                             'Source: ' + json.dumps(claim['provenance'], ensure_ascii=False)]
        (submission / 'output_analysis_evaluation.txt').write_text(
            '\n'.join(text + ['', 'INPUT HASHES', str(result['sources_sha256']), ''] + extracts) + '\n',
            encoding='utf-8')
    print('\n'.join(text))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
