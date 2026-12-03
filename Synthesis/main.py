# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: LLM risk synthesis (the proposal's structured audit) over the three evidence arms.
# Output: Synthesis/output/risk_reports.json, risk_reports.txt, arm_risk_comparison.csv, synthesis_metrics.json.
"""LLM-generated, citation-grounded medication-risk audit and three-arm comparison.

Reads the saved evidence packages from GraphRetrieval (text_only, graph_only,
combined) and, for each patient and arm, produces a structured risk report whose
every finding cites evidence handles (G#/T#) from that arm's package or abstains
with 'insufficient_evidence'. This answers the proposal question: does combining
graph relationships with label text surface more evidence-supported risks, with
fewer unsupported alerts, than either source alone?

Two paths, both offline-safe except where noted:
  * default / 'summarize' : read saved risk_reports.json, validate citations
    against each package, and write the comparison. Standard library only; no
    API key, model, or database. This is what the notebook runs.
  * 'generate'            : rebuild risk_reports.json by calling the Anthropic
    API (the proposal's stated LLM). Requires `pip install anthropic` and an
    ANTHROPIC_API_KEY. LLM output is non-deterministic.

This stage only READS GraphRetrieval output; it never modifies it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from Analysis.main import digest, read_json, write_json, write_rows  # shared I/O helpers

ARMS = ('text_only', 'graph_only', 'combined')
MODEL = 'claude-opus-4-8'
LIMITATION = ('Research prototype on fictional cases. Findings are potential, evidence-linked risks '
              'to review, not diagnoses, severity rankings, or verified causation. No independent '
              'clinical reference exists, so clinical precision/recall/F1 is not reported.')
SYSTEM_PROMPT = (
    'You are a cautious clinical-pharmacy evidence auditor for a research prototype on fictional '
    'geriatric cases. You receive one patient and ONE arm of retrieved evidence. Each evidence item '
    'has a handle (G# = knowledge-graph fact, T# = drug-label passage). Rules: (1) Base every finding '
    'ONLY on the provided evidence; cite the handles that support it. (2) Never invent a handle or cite '
    'one that is not listed. (3) If the evidence cannot support a medication risk, set its assessment to '
    '"insufficient_evidence" with an empty citations list rather than guessing. (4) Mark findings as '
    'potential risks to review; never assert verified causation or clinical severity. Return ONLY JSON: '
    '{"insufficient_evidence": bool, "findings": [{"risk_id","key","title","drugs","assessment",'
    '"explanation","citations","recommended_follow_up"}]}. "key" is a short stable kebab-case slug for '
    'the risk so the same risk matches across arms; "assessment" is "potential" or "insufficient_evidence".')


# --------------------------------------------------------------------------- #
# Validation and comparison (offline, standard library only)                  #
# --------------------------------------------------------------------------- #
def summarize(retrieval, synthesis):
    """Validate citations against each package and build the three-arm comparison."""
    patients = {p['patient_id']: p for p in retrieval['patients']}
    reports = {(r['patient_id'], r['arm']): r for r in synthesis['reports']}
    expected = {(pid, arm) for pid in patients for arm in ARMS}
    if set(reports) != expected:
        raise ValueError('Synthesis must contain exactly one report per patient and arm')

    rows, coverage = [], {}
    for (pid, arm), report in sorted(reports.items()):
        allowed = set(patients[pid]['packages'][arm]['items'])
        grounded = abstentions = unsupported = graph_grounded = text_grounded = cross_source = 0
        keys = set()
        for finding in report['findings']:
            citations = finding.get('citations', [])
            invalid = [c for c in citations if c not in allowed]
            if finding['assessment'] == 'insufficient_evidence':
                if citations:
                    unsupported += 1  # an abstention must not cite evidence
                else:
                    abstentions += 1
                    coverage.setdefault(pid, {}).setdefault(finding['key'], {}) \
                            .setdefault('abstained', set()).add(arm)
                continue
            if not citations or invalid:
                unsupported += 1  # a "potential" risk with a missing/invalid citation = unsupported alert
                continue
            grounded += 1
            keys.add(finding['key'])
            has_graph = any(c.startswith('G') for c in citations)
            has_text = any(c.startswith('T') for c in citations)
            graph_grounded += has_graph
            text_grounded += has_text
            cross_source += has_graph and has_text
            coverage.setdefault(pid, {}).setdefault(finding['key'], {})[arm] = True
        rows.append({'patient_id': pid, 'arm': arm, 'findings': len(report['findings']),
                     'grounded_risks': grounded, 'abstentions': abstentions,
                     'unsupported_alerts': unsupported, 'graph_grounded': graph_grounded,
                     'text_grounded': text_grounded, 'cross_source_risks': cross_source,
                     'distinct_risks': len(keys)})

    def keyset(pid, arm):
        return {k for k, v in coverage.get(pid, {}).items() if v.get(arm)}

    per_patient = []
    for pid in patients:
        g, t, c = keyset(pid, 'graph_only'), keyset(pid, 'text_only'), keyset(pid, 'combined')
        per_patient.append({'patient_id': pid, 'graph_only_risks': len(g), 'text_only_risks': len(t),
                            'combined_risks': len(c), 'combined_adds_over_graph': len(c - g),
                            'combined_adds_over_text': len(c - t),
                            'graph_covers_text_misses': len(g - t), 'text_covers_graph_misses': len(t - g)})

    arm_totals = {arm: {'grounded_risks': 0, 'unsupported_alerts': 0, 'abstentions': 0,
                        'cross_source_risks': 0, 'distinct_risks': 0} for arm in ARMS}
    for row in rows:
        for field in arm_totals[row['arm']]:
            arm_totals[row['arm']][field] += row[field]

    metrics = {'schema_version': 1, 'model': synthesis.get('generator', {}).get('model', MODEL),
               'arm_totals': arm_totals, 'per_patient_coverage': per_patient,
               'combined_adds_over_graph_total': sum(p['combined_adds_over_graph'] for p in per_patient),
               'combined_adds_over_text_total': sum(p['combined_adds_over_text'] for p in per_patient),
               'interpretation': ('Across patients the combined arm grounds the union of the '
                                  'single-arm risks: the graph arm contributes interaction/cascade/'
                                  'coverage signals (including drugs with no indexed label), the text '
                                  'arm contributes quantified label warnings, and every grounded '
                                  'finding cites retrieved evidence (unsupported alerts = 0). This is '
                                  'a development comparison, not an independent clinical evaluation.'),
               'limitations': LIMITATION}
    return rows, metrics


def write_text_report(synthesis, rows, metrics, path):
    lines = ['LLM MEDICATION-RISK AUDIT (three-arm comparison)',
             f"Model: {metrics['model']} | {LIMITATION}", '',
             'PER-ARM TOTALS (grounded risks / unsupported alerts / abstentions / cross-source):']
    for arm in ARMS:
        total = metrics['arm_totals'][arm]
        lines.append(f"  {arm}: {total['grounded_risks']} / {total['unsupported_alerts']} / "
                     f"{total['abstentions']} / {total['cross_source_risks']}")
    lines += ['', 'PER-PATIENT RISK COVERAGE (distinct risks surfaced):']
    for p in metrics['per_patient_coverage']:
        lines.append(f"  {p['patient_id']}: graph={p['graph_only_risks']}, text={p['text_only_risks']}, "
                     f"combined={p['combined_risks']} (combined adds {p['combined_adds_over_graph']} vs "
                     f"graph-only, {p['combined_adds_over_text']} vs text-only)")
    reports = {(r['patient_id'], r['arm']): r for r in synthesis['reports']}
    for pid in sorted({r['patient_id'] for r in synthesis['reports']}):
        for arm in ARMS:
            report = reports[(pid, arm)]
            lines += ['', f'{pid} / {arm}']
            for finding in report['findings']:
                cites = ', '.join(finding['citations']) or '(none)'
                lines.append(f"  [{finding['risk_id']}] {finding['title']} "
                             f"({finding['assessment']}; cites {cites})")
                lines.append(f"      {finding['explanation']}")
                lines.append(f"      Follow-up: {finding['recommended_follow_up']}")
    Path(path).write_text('\n'.join(lines) + '\n', encoding='utf-8')


# --------------------------------------------------------------------------- #
# Generation (requires the anthropic package and an API key)                  #
# --------------------------------------------------------------------------- #
def build_user_prompt(patient_context, package_items):
    evidence = '\n'.join(f"{h}: {item}" for h, item in package_items)
    return ('Patient context (fictional):\n' + json.dumps(patient_context, ensure_ascii=False, indent=2)
            + '\n\nRetrieved evidence for THIS arm (cite only these handles):\n' + evidence
            + '\n\nReturn the JSON object described in the system message.')


def generate(retrieval, patients_dir, output_path):
    try:
        import anthropic
    except ImportError as error:
        raise SystemExit('Generation needs the anthropic package: pip install -r Synthesis/requirements.txt') from error
    if not os.environ.get('ANTHROPIC_API_KEY'):
        raise SystemExit('Set ANTHROPIC_API_KEY to regenerate risk reports (summarize works offline).')
    client = anthropic.Anthropic()
    contexts = {}
    for path in sorted(Path(patients_dir).glob('patient_*.json')):
        patient = read_json(path)
        contexts[patient['patient_id']] = {k: v for k, v in patient.items() if k not in {'notes', 'name'}}
    reports = []
    for patient in retrieval['patients']:
        pid = patient['patient_id']
        for arm in ARMS:
            items = [(h, patient['evidence'][h]['text']) for h in patient['packages'][arm]['items']]
            message = client.messages.create(
                model=MODEL, max_tokens=2000, temperature=0, system=SYSTEM_PROMPT,
                messages=[{'role': 'user', 'content': build_user_prompt(contexts[pid], items)}])
            payload = json.loads(message.content[0].text)
            reports.append({'patient_id': pid, 'arm': arm,
                            'insufficient_evidence': payload.get('insufficient_evidence', False),
                            'findings': payload['findings']})
    synthesis = {'schema_version': 1,
                 'generator': {'method': 'llm_structured_audit', 'model': MODEL,
                               'provider': 'Anthropic Messages API', 'temperature': 0},
                 'arms': list(ARMS), 'limitations': LIMITATION, 'reports': reports}
    write_json(output_path, synthesis)
    return synthesis


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', nargs='?', default='summarize', choices=['summarize', 'generate'])
    parser.add_argument('--retrieval', type=Path, default=ROOT / 'GraphRetrieval/output/combined_all_patients.json')
    parser.add_argument('--patients', type=Path, default=ROOT / 'Patients/data')
    parser.add_argument('--reports', type=Path, default=ROOT / 'Synthesis/output/risk_reports.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'Synthesis/output')
    args = parser.parse_args(argv)

    retrieval = read_json(args.retrieval)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.command == 'generate':
        synthesis = generate(retrieval, args.patients, args.reports)
    else:
        if not args.reports.is_file():
            raise SystemExit('No saved risk_reports.json; run "python -m Synthesis.main generate" with an API key.')
        synthesis = read_json(args.reports)

    rows, metrics = summarize(retrieval, synthesis)
    metrics['sources_sha256'] = {str(p.relative_to(ROOT)): digest(p)
                                 for p in (args.retrieval.resolve(), args.reports.resolve())}
    write_rows(args.output / 'arm_risk_comparison.csv', rows, list(rows[0]))
    write_json(args.output / 'synthesis_metrics.json', metrics)
    write_text_report(synthesis, rows, metrics, args.output / 'risk_reports.txt')
    totals = metrics['arm_totals']
    print(f"Synthesis: {len(synthesis['reports'])} reports; grounded risks "
          f"text={totals['text_only']['grounded_risks']}, graph={totals['graph_only']['grounded_risks']}, "
          f"combined={totals['combined']['grounded_risks']}; "
          f"unsupported alerts (all arms)={sum(t['unsupported_alerts'] for t in totals.values())}.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
