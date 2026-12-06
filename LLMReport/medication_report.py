# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Final stage and orchestrator: `prepare` builds everything the pipeline needs; `report` turns retrieved evidence into a cited medication-conflict report with two LLM calls.
# Output: LLMReport/work/ (prepared data) and LLMReport/reports/<ID>_<arm>_<time>.txt and .json.
"""Medication conflict reports: patient record -> Neo4j GraphRAG evidence -> OpenAI -> report.

Two commands, run from the repository root:

  prepare  Loads the DummyPatientRecord patients into their own Neo4j dataset ("dummy").
           It maps their medicines, symptoms and conditions to PrimeKG, fetches their drug
           labels from openFDA and DailyMed, builds the text index, and loads the labels,
           chunks and surrounding PrimeKG edges into Neo4j. Every step is an existing
           pipeline command; this script only runs them in order, into LLMReport/work/.
  report   For one patient: retrieves evidence from Neo4j (graph facts and label passages),
           sends it to an OpenAI model with the prompts in LLMReport/prompts/ in two
           LangChain steps (find the conflicts, then recommend what to do), and saves a
           text report plus the structured JSON in LLMReport/reports/.

    python -m LLMReport.medication_report prepare
    python -m LLMReport.medication_report report DP003 --print
    python -m LLMReport.medication_report report DummyPatientRecord/patient_DP003.txt --arm graph_only
    python -m LLMReport.medication_report report DP003 --dry-run


OpenAI key in LLMReport/.env as OPENAI_API_KEY=... (copy LLMReport/.env.example),

"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import string
import subprocess
import sys
import textwrap
from typing import Literal

if __package__ in (None, ''):

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pydantic import BaseModel, Field

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RECORDS_DIR = ROOT / 'DummyPatientRecord'
WORK_DIR = HERE / 'work'
PROMPTS_DIR = HERE / 'prompts'
REPORTS_DIR = HERE / 'reports'
NODES = ROOT / 'DataMapping' / 'output' / 'nodes.csv'
BASE_ALIASES = ROOT / 'DataMapping' / 'aliases.json'
EXTRA_ALIASES = HERE / 'aliases.json'
SAMPLE_EDGES = ROOT / 'DataMapping' / 'sample_primekg.csv'
DEFAULT_MODEL = 'gpt-6.2-sol'
GRAPH_SHARE = 0.4 
ARMS = ('combined', 'text_only', 'graph_only')

ARM_DESCRIPTIONS = {
    'combined': 'knowledge-graph facts (G) and drug-label passages (T), linked where both '
                'mention the same thing.',
    'text_only': 'drug-label passages (T) only. No knowledge-graph facts were retrieved for '
                 'this run.',
    'graph_only': 'knowledge-graph facts (G) only. No drug-label text was retrieved for this '
                  'run.',
}

PROMPT_FILES = {
    'system': ('system_prompt.txt', set()),
    'analysis': ('analysis_prompt.txt', {'arm_description', 'patient_record', 'coverage',
                                         'evidence'}),
    'recommendation': ('recommendation_prompt.txt', {'patient_record', 'analysis', 'evidence'}),
}

SECTIONS = ('conditions', 'medications', 'symptoms', 'labs', 'notes')

HEADER_FIELDS = {'patient id': 'patient_id', 'name': 'name', 'age': 'age', 'sex': 'sex',
                 'weight (kg)': 'weight_kg', 'weight': 'weight_kg', 'record date': 'record_date'}

DISCLAIMER = ('Research prototype output about a fictional patient, for review by a clinician. '
              'It is not medical advice. Retrieved evidence is a set of candidates, not a '
              'verdict, and the model can be wrong.')

WIDTH = 96
logger = logging.getLogger(__name__)


class PrepareError(RuntimeError):
    """A pipeline step run by prepare failed."""


class LLMError(RuntimeError):
    """The model did not return a usable answer."""




class Conflict(BaseModel):
    conflict_id: str = Field(description='C1, C2, and so on, most severe first')
    title: str = Field(description='Short name, for example "Warfarin and ibuprofen: bleeding"')
    category: Literal['drug_drug_interaction', 'drug_condition', 'side_effect_explains_symptom',
                      'prescribing_cascade', 'duplicate_or_opposing_therapy',
                      'dose_or_lab_concern', 'other']
    drugs: list[str] = Field(description='Generic names of the drugs involved')
    patient_findings: list[str] = Field(
        description='Symptoms, conditions and lab values (with their numbers) involved')
    pathway: str = Field(description='The chain from cause to effect, in a few plain steps')
    severity: Literal['high', 'moderate', 'low', 'uncertain']
    severity_rationale: str
    evidence_ids: list[str] = Field(description='Evidence handles such as G2 or T5, as given')
    evidence_support: Literal['supported', 'partially_supported', 'not_in_retrieved_evidence']
    support_explanation: str = Field(
        description='What the cited evidence says, and what comes from general knowledge')


class ConflictAnalysis(BaseModel):
    summary: str = Field(description='Two or three sentences on the main risks for this patient')
    conflicts: list[Conflict]
    not_conflicts: list[str] = Field(
        description='Findings checked and judged not to be conflicts, each with a short reason')
    evidence_gaps: list[str] = Field(description='What the evidence could not cover')


class Alternative(BaseModel):
    option: str
    rationale: str
    cautions: str


class Recommendation(BaseModel):
    conflict_id: str
    action: Literal['discontinue', 'substitute', 'reduce_dose', 'adjust_timing', 'add_protection',
                    'monitor', 'review_indication', 'no_change']
    recommendation: str = Field(description='What to do, specific to this patient')
    alternatives: list[Alternative]
    monitoring: list[str]
    urgency: Literal['urgent', 'soon', 'routine']
    evidence_ids: list[str]
    basis: Literal['retrieved_evidence', 'general_clinical_knowledge', 'both']


class RecommendationPlan(BaseModel):
    recommendations: list[Recommendation]
    overall_plan: str
    questions_for_clinician: list[str]


# ---- Patient records ----

def _number(value):
    text = value.replace(',', '').strip()
    try:
        number = float(text)
    except ValueError:
        return value.strip()
    return int(number) if number.is_integer() and '.' not in text else number


def _condition(fields, where):
    item = {'name': fields[0]}
    for field in fields[1:]:
        if field.lower().startswith('since '):
            item['since'] = field[6:].strip()
        elif field:
            raise ValueError(f'{where}: unexpected condition field {field!r} (use "since ...")')
    return item


def _medication(fields, where):
    item, positional = {'drug_name': fields[0]}, []
    for field in fields[1:]:
        lowered = field.lower()
        if lowered.startswith('started '):
            item['start_date'] = field[8:].strip()
        elif lowered.startswith('for '):
            item['indication'] = field[4:].strip()
        elif lowered.startswith('drugbank '):
            item['drugbank_id'] = field[9:].strip()
        elif field:
            positional.append(field)
    if len(positional) > 3:
        raise ValueError(f'{where}: expected name | dose | route | frequency, then "started ...", '
                         '"for ..." and "DrugBank ..."')
    item.update(zip(('dose', 'route', 'frequency'), positional))
    return item


def _symptom(fields, where):
    item, rest = {'name': fields[0]}, []
    for field in fields[1:]:
        if field.lower().startswith('onset '):
            item['onset'] = field[6:].strip()
        elif field:
            rest.append(field)
    if rest:
        item['severity'] = rest[0]
    if len(rest) > 1:
        item['note'] = '; '.join(rest[1:])
    return item


def _lab(fields, where):
    if len(fields) < 2 or not fields[1]:
        raise ValueError(f'{where}: a lab needs at least "test | value"')
    item = {'test': fields[0], 'value': _number(fields[1])}
    if len(fields) > 2 and fields[2]:
        item['unit'] = fields[2]
    if len(fields) > 3 and fields[3]:
        item['date'] = fields[3]
    return item


ITEM_PARSERS = {'conditions': _condition, 'medications': _medication, 'symptoms': _symptom,
                'labs': _lab}


def parse_record(path):
    """Read a DummyPatientRecord text file into the patient format the retrievers use."""
    path = Path(path)
    patient = {'conditions': [], 'medications': [], 'symptoms': [], 'labs': []}
    section, notes = None, []
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        heading = line.rstrip(':').strip().lower()
        if heading in SECTIONS:
            section = heading
            continue
        if section is None:
            key, colon, value = line.partition(':')
            field = HEADER_FIELDS.get(key.strip().lower())
            if colon and field:
                patient[field] = value.strip()
            continue  # title and disclaimer lines
        if section == 'notes':
            notes.append(line)
            continue
        where = f'{path.name} line {number}'
        if not line.startswith('-'):
            raise ValueError(f'{where}: expected a "- " list item under {section.upper()}')
        fields = [field.strip() for field in line[1:].split('|')]
        if not fields[0]:
            raise ValueError(f'{where}: the item has no name')
        patient[section].append(ITEM_PARSERS[section](fields, where))
    if not patient.get('patient_id'):
        raise ValueError(f'{path.name}: missing "Patient ID: ..."')
    if not patient['medications']:
        raise ValueError(f'{path.name}: no MEDICATIONS listed')
    for field in ('age', 'weight_kg'):
        if patient.get(field):
            patient[field] = _number(patient[field])
            if not isinstance(patient[field], (int, float)):
                raise ValueError(f'{path.name}: {field} must be a number')
    patient['notes'] = ' '.join(notes)
    return patient


def merged_aliases(work_dir=WORK_DIR):
    """DataMapping's reviewed synonyms plus the few the dummy records need."""
    merged = json.loads(BASE_ALIASES.read_text(encoding='utf-8'))
    for category, values in json.loads(EXTRA_ALIASES.read_text(encoding='utf-8')).items():
        merged.setdefault(category, {}).update(values)
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / 'aliases.json'
    path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return path


def map_patient(patient, work_dir=WORK_DIR):
    """Attach PrimeKG mappings with DataMapping's own entity mapper (never invents an ID)."""
    from DataMapping.mapping.entities import EntityMapper, load_aliases
    mapper = EntityMapper([NODES], load_aliases(merged_aliases(work_dir)))
    mapped, _ = mapper.map_patient(patient)
    return mapped


def find_patient_file(value):
    path = Path(value)
    if path.is_file():
        return path
    for candidate in (RECORDS_DIR / f'patient_{value}.txt', RECORDS_DIR / f'{value}.txt'):
        if candidate.is_file():
            return candidate
    raise ValueError(f'No patient file {value!r}. Pass a path, or an ID such as DP003 '
                     f'for {RECORDS_DIR.name}/patient_DP003.txt.')


def load_patient(path, work_dir=WORK_DIR):
    patient = (json.loads(path.read_text(encoding='utf-8')) if path.suffix.lower() == '.json'
               else parse_record(path))
    unmapped = any('primekg_mapping' not in item for field in ('medications', 'symptoms', 'conditions')
                   for item in patient.get(field, []))
    return map_patient(patient, work_dir) if unmapped else patient


# ---- Text the model sees ----

def patient_text(patient, include_notes=False):
    sex = {'F': 'female', 'M': 'male'}.get(str(patient.get('sex', '')).upper(),
                                            patient.get('sex') or 'sex not recorded')
    about = [f"{patient['age']} years old" if patient.get('age') not in (None, '')
             else 'age not recorded', sex]
    if patient.get('weight_kg') not in (None, ''):
        about.append(f"{patient['weight_kg']} kg")
    lines = [f"Patient {patient['patient_id']}: {', '.join(about)}."
             + (f" Record date {patient['record_date']}." if patient.get('record_date') else '')]

    def section(title, items):
        lines.append(f'{title}:')
        lines.extend(f'- {item}' for item in items) if items else lines.append('- none recorded')

    section('Conditions', [c['name'] + (f" (since {c['since']})" if c.get('since') else '')
                           for c in patient.get('conditions', [])])
    medications = []
    for m in patient.get('medications', []):
        text = ' '.join([m['drug_name']] + [str(m[k]) for k in ('dose', 'route', 'frequency') if m.get(k)])
        if m.get('start_date'):
            text += f", started {m['start_date']}"
        if m.get('indication'):
            text += f", for {m['indication']}"
        medications.append(text)
    section('Medications', medications)
    symptoms = []
    for s in patient.get('symptoms', []):
        details = [f"onset {s['onset']}" if s.get('onset') else '', s.get('severity', ''), s.get('note', '')]
        symptoms.append(s['name'] + ''.join(f', {d}' for d in details if d))
    section('Symptoms', symptoms)
    section('Labs', [f"{l['test']}: {l['value']}" + (f" {l['unit']}" if l.get('unit') else '')
                     + (f" ({l['date']})" if l.get('date') else '') for l in patient.get('labs', [])])
    if include_notes and patient.get('notes'):
        lines += ['Clinician notes:', str(patient['notes'])]
    return '\n'.join(lines)


def fact_priority(fact):
    """0 = risk facts (interactions, contraindications, exact side effects, cascades);
    1 = hierarchy hops and alternative explanations; 2 = shared proteins; 3 = indications."""
    if fact['template'] == 'drug_condition' and fact.get('relation') in ('indication', 'off_label_use'):
        return 3  # context for why a drug is prescribed, not a risk
    if fact['template'] == 'shared_protein':
        return 2
    if fact['match'] == 'hierarchy_1hop' or fact['template'] == 'condition_explains':
        return 1
    return 0


def build_packages(result, budget, graph_share=GRAPH_SHARE, links_per_fact=2):
    """Pack the three arms for the model from everything the retrievers found.

    Patients on five or more common drugs get dozens of PrimeKG facts, most of them shared
    proteins, so graph facts go in risk order and, in the combined arm, get at most
    graph_share of the budget; linked label passages and patient-query passages fill the rest.
    """
    evidence = result['evidence']
    number = lambda handle: int(handle[1:])
    facts = sorted((h for h in evidence if h.startswith('G')),
                   key=lambda h: (fact_priority(evidence[h]), number(h)))
    passages = sorted((h for h, e in evidence.items() if h.startswith('T') and e['rrf'] > 0), key=number)

    def take(candidates, limit, chosen, used):
        for handle in candidates:
            if handle in chosen:
                continue
            if used + evidence[handle]['tokens'] > limit:
                break
            chosen.append(handle)
            used += evidence[handle]['tokens']
        return used

    def package(chosen, used, offered):
        return {'items': chosen, 'tokens': used, 'omitted': len(set(offered)) - len(chosen)}

    packages = {}
    for arm, candidates in (('text_only', passages), ('graph_only', facts)):
        chosen = []
        packages[arm] = package(chosen, take(candidates, budget, chosen, 0), candidates)
    chosen = []
    used = take(facts, budget * graph_share, chosen, 0)
    linked = []
    for handle in list(chosen):
        ranked = sorted(evidence[handle]['label_passages'],
                        key=lambda link: (-evidence[link['id']]['best_score'], number(link['id'])))
        linked += [link['id'] for link in ranked[:links_per_fact] if link['id'] not in linked]
    used = take(linked + passages, budget, chosen, used)
    packages['combined'] = package(chosen, used, facts + linked + passages)
    return packages


def _path_text(fact):
    return '; '.join(f'{a} -[{relation}]-> {b}' for a, relation, b in fact['path'])


def _rows_text(fact):
    return ', '.join(f"{p['kg_file']} row {p['kg_row']}" for p in fact['provenance'])


def evidence_text(result, ids):
    included = set(ids)
    blocks = []
    for handle in ids:
        item = result['evidence'][handle]
        if item['kind'] == 'graph_fact':
            links = [link['id'] for link in item['label_passages'] if link['id'] in included]
            blocks.append(f"[{handle}] Knowledge-graph fact ({item['template'].replace('_', ' ')}, "
                          f"{item['match'].replace('_', ' ')}): {item['statement']}\n"
                          f"    Path: {_path_text(item)}\n    Source: PrimeKG, {_rows_text(item)}"
                          + (f"\n    Label passages that mention it: {', '.join(links)}" if links else ''))
        else:
            label = item['labels'][0] if item['labels'] else {}
            versions = len(item['labels'])
            links = [link['id'] for link in item['graph_facts'] if link['id'] in included]
            blocks.append(f"[{handle}] Drug-label passage: {item['drug']['name']}, section "
                          f"{item['section'].replace('_', ' ')} ({label.get('api', 'label')} SetID "
                          f"{label.get('set_id', 'unknown')}"
                          + (f', and {versions - 1} more copies' if versions > 1 else '')
                          + f')\n    "{item["text"]}"'
                          + (f"\n    Graph facts it mentions: {', '.join(links)}" if links else ''))
    return '\n\n'.join(blocks) if blocks else 'No evidence was retrieved for this arm.'


def coverage_text(result, package):
    indexed = {c['drug_name']: c['status'] == 'indexed' for c in result['coverage']['text']}
    lines = ['Medications:']
    for med in result['coverage']['graph']['medications']:
        label = 'label text indexed' if indexed.get(med['name']) else 'no label text in the index'
        if med['mapping_status'] != 'mapped':
            graph = 'not mapped to PrimeKG, so no graph data'
        else:
            counts = {k: v for k, v in med.get('graph_targets_by_relation', {}).items() if k != 'HAS_LABEL'}
            graph = ('graph: ' + ', '.join(f'{k.lower().replace("_", " ")} {v}' for k, v in sorted(counts.items()))
                     if counts else 'no PrimeKG edges loaded')
        lines.append(f"- {med['name']}: {label}; {graph}")
    unmapped = [f"{item['name']} ({group[:-1]})" for group in ('conditions', 'symptoms')
                for item in result['coverage']['graph'][group] if item['mapping_status'] != 'mapped']
    lines.append('Patient terms not mapped to PrimeKG (no graph lookup; label text was still '
                 'searched by their wording): ' + (', '.join(unmapped) or 'none'))
    lines.append(f"Evidence budget: {len(package['items'])} items ({package['tokens']} tokens) fit; "
                 f"{package['omitted']} lower-ranked items were left out.")
    return '\n'.join(lines)


# ---- Prompts and the two LangChain steps ----

def load_prompts():
    prompts = {}
    for name, (filename, expected) in PROMPT_FILES.items():
        text = (PROMPTS_DIR / filename).read_text(encoding='utf-8')
        try:
            fields = {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}
        except ValueError as exc:
            raise ValueError(f'{filename}: {exc}. Write a literal brace as {{{{ or }}}}.') from exc
        if fields != expected:
            raise ValueError(f'{filename} must use exactly the placeholders '
                             f'{sorted(expected) or "(none)"}; it has {sorted(fields) or "(none)"}')
        prompts[name] = text
    return prompts


def prompt_hashes():
    return {name: hashlib.sha256((PROMPTS_DIR / filename).read_bytes()).hexdigest()
            for name, (filename, _) in PROMPT_FILES.items()}


def _parsed(output, what, usage, key):
    """Unwrap with_structured_output(include_raw=True) and keep the token usage."""
    if isinstance(output, dict) and 'parsed' in output:
        if output.get('parsing_error') or output.get('parsed') is None:
            raise LLMError(f'The model did not return a valid {what} '
                           f'({output.get("parsing_error") or "empty or refused answer"}).')
        meta = getattr(output.get('raw'), 'usage_metadata', None)
        if meta:
            usage[key] = dict(meta)
        return output['parsed']
    return output


def run_llm(inputs, *, model, reasoning_effort=None, timeout=300, analysis_llm=None,
            recommendation_llm=None):
    
    # Step 1 finds the conflicts; step 2 recommends what to do about them.

    from langchain_core.prompts import ChatPromptTemplate
    prompts = load_prompts()
    if analysis_llm is None or recommendation_llm is None:
        from langchain_openai import ChatOpenAI
        options = {'model': model, 'timeout': timeout, 'max_retries': 2}
        if reasoning_effort:
            options['reasoning_effort'] = reasoning_effort
        chat = ChatOpenAI(**options)
        analysis_llm = chat.with_structured_output(ConflictAnalysis, method='json_schema',
                                                   strict=True, include_raw=True)
        
        recommendation_llm = chat.with_structured_output(RecommendationPlan, method='json_schema',
                                                         strict=True, include_raw=True)
        

    def step(name, llm):
        return ChatPromptTemplate.from_messages([('system', prompts['system']),
                                                 ('human', prompts[name])]) | llm

    usage = {}
    logger.info('Step 1 of 2: asking %s to find the conflicts.', model)
    analysis = _parsed(step('analysis', analysis_llm).invoke(inputs), 'conflict analysis',
                       usage, 'analysis')
    if not analysis.conflicts:
        return analysis, RecommendationPlan(
            recommendations=[], overall_plan='No conflicts were identified, so no changes are '
            'suggested.', questions_for_clinician=[]), usage
    logger.info('Step 2 of 2: asking for recommendations on %d conflicts.', len(analysis.conflicts))
    plan = _parsed(step('recommendation', recommendation_llm).invoke({
        'patient_record': inputs['patient_record'], 'evidence': inputs['evidence'],
        'analysis': analysis.model_dump_json(indent=2)}), 'recommendation plan', usage,
        'recommendations')
    return analysis, plan, usage


def check_citations(analysis, plan, allowed):
    cited = [(item, handle) for group in (analysis.conflicts, plan.recommendations)
             for item in group for handle in item.evidence_ids]
    unknown = sorted({handle for _, handle in cited if handle not in allowed})
    return {'citations': len(cited), 'valid': sum(handle in allowed for _, handle in cited),
            'unknown_handles': unknown,
            'conflicts_without_evidence': [c.conflict_id for c in analysis.conflicts
                                           if not any(h in allowed for h in c.evidence_ids)]}


# ---- The report ----

def _wrap(text, indent=''):
    return textwrap.fill(str(text), width=WIDTH, initial_indent=indent, subsequent_indent=indent)


def _cite_line(handle, result, allowed):
    if handle not in allowed:
        return f'{handle}  (not in the evidence the model was given)'
    item = result['evidence'][handle]
    if item['kind'] == 'graph_fact':
        return f'{handle}  PrimeKG: {_path_text(item)} ({_rows_text(item)})'
    excerpt = ' '.join(item['text'].split())
    excerpt = excerpt if len(excerpt) <= 220 else excerpt[:217].rsplit(' ', 1)[0] + '...'
    return f'{handle}  {item["drug"]["name"]} label, {item["section"].replace("_", " ")}: "{excerpt}"'


def render_report(meta, patient, result, package, analysis, plan, check):
    allowed, rule = set(package['items']), '=' * WIDTH
    sex = {'F': 'female', 'M': 'male'}.get(str(patient.get('sex', '')).upper(), patient.get('sex') or '')
    out = [rule, 'MEDICATION CONFLICT REPORT', _wrap(DISCLAIMER), rule,
           f"Patient     {patient['patient_id']}, {patient.get('age', '?')} years, {sex}",
           f"Generated   {meta['generated_utc']}",
           f"Model       {meta['model']} (OpenAI API, via LangChain)",
           f"Evidence    {meta['arm']} arm: {len(package['items'])} items, {package['tokens']} of "
           f"{meta['budget_tokens']} tokens, Neo4j dataset '{meta['dataset']}'"
           + (f", graph facts capped at {meta['graph_share']:.0%}" if meta['arm'] == 'combined' else ''),
           '', 'SUMMARY', _wrap(analysis.summary), '', 'MEDICATIONS']
    for m in patient.get('medications', []):
        text = ' '.join([m['drug_name']] + [str(m[k]) for k in ('dose', 'route', 'frequency') if m.get(k)])
        out.append(_wrap(f"- {text}" + (f", since {m['start_date']}" if m.get('start_date') else '')
                         + (f", for {m['indication']}" if m.get('indication') else '')))
    out += ['', f'POTENTIAL CONFLICTS ({len(analysis.conflicts)})']
    for c in analysis.conflicts:
        out += ['', f'[{c.conflict_id}] {c.title}',
                f"     {c.severity.upper()} severity, {c.category.replace('_', ' ')}",
                _wrap('Drugs: ' + ', '.join(c.drugs), '     '),
                _wrap('Findings: ' + ('; '.join(c.patient_findings) or 'none named'), '     '),
                _wrap('Pathway: ' + c.pathway, '     '),
                _wrap('Why this severity: ' + c.severity_rationale, '     '),
                _wrap(f"Evidence ({c.evidence_support.replace('_', ' ')}): {c.support_explanation}", '     ')]
        out += [_wrap(_cite_line(handle, result, allowed), '       ') for handle in c.evidence_ids]
    out += ['', 'RECOMMENDATIONS']
    if not plan.recommendations:
        out.append('None.')
    for r in plan.recommendations:
        out += ['', f"[{r.conflict_id}] {r.action.replace('_', ' ').upper()}, {r.urgency}",
                _wrap(r.recommendation, '     ')]
        if r.alternatives:
            out.append('     Alternatives:')
            out += [_wrap(f'- {a.option}: {a.rationale} Caution: {a.cautions}', '       ')
                    for a in r.alternatives]
        if r.monitoring:
            out.append(_wrap('Monitoring: ' + '; '.join(r.monitoring), '     '))
        out.append(_wrap(f"Basis: {r.basis.replace('_', ' ')}"
                         + (f" ({', '.join(r.evidence_ids)})" if r.evidence_ids else ''), '     '))
    out += ['', 'OVERALL PLAN', _wrap(plan.overall_plan)]
    if plan.questions_for_clinician:
        out += ['', 'QUESTIONS FOR THE CLINICIAN'] + [_wrap(f'- {q}') for q in plan.questions_for_clinician]
    if analysis.not_conflicts:
        out += ['', 'CHECKED AND NOT CONSIDERED CONFLICTS'] + [_wrap(f'- {n}') for n in analysis.not_conflicts]
    out += ['', 'EVIDENCE GAPS AND COVERAGE'] + [_wrap(f'- {g}') for g in analysis.evidence_gaps]
    out += [_wrap(line) for line in meta['coverage'].splitlines()]
    out += ['', 'CITATION CHECK',
            _wrap(f"{check['valid']} of {check['citations']} citations point to evidence the model was "
                  'given.' + (f" Unknown handles: {', '.join(check['unknown_handles'])}."
                              if check['unknown_handles'] else '')
                  + (f" Conflicts with no valid citation: {', '.join(check['conflicts_without_evidence'])}."
                     if check['conflicts_without_evidence'] else ''))]
    out += ['', 'EVIDENCE GIVEN TO THE MODEL']
    for handle in package['items']:
        item = result['evidence'][handle]
        line = (f"{handle}  {item['statement']}" if item['kind'] == 'graph_fact'
                else f"{handle}  {item['drug']['name']} label, {item['section'].replace('_', ' ')}")
        out.append(_wrap(line, '  '))
    out += ['', rule, _wrap(DISCLAIMER), rule]
    return '\n'.join(out) + '\n'


# ---- Commands ----

def retrieve_evidence(patient, args, mapping_dir):
    from GraphRetrieval.chunk_vector_index import DEFAULT_MODEL_DIR, Neo4jChunkRetriever
    from GraphRetrieval.combined_retrieval import CombinedRetriever
    from GraphRetrieval.graph_retrieval import GraphRetriever, open_session, sample_file_name
    with open_session(args.keys, verbose=args.verbose) as session:
        try:
            text = Neo4jChunkRetriever(session, args.model_dir or DEFAULT_MODEL_DIR,
                                       dataset=args.dataset)
        except ValueError as exc:
            hint = (' Run "python -m LLMReport.medication_report prepare" first.'
                    if args.dataset != 'polypharmacy' else '')
            raise ValueError(f"{exc}{hint}") from exc
        combined = CombinedRetriever(
            text, GraphRetriever(session, dataset=args.dataset,
                                 sample_file=sample_file_name(mapping_dir)),
            session=session, dataset=args.dataset, top_k=args.top_k,
            guided_top_k=args.guided_top_k, budget_tokens=args.budget_tokens,
            links_per_fact=args.links_per_fact)
        return combined.retrieve(patient)


def report(args):
    path = find_patient_file(args.patient)
    args.dataset = args.dataset or ('polypharmacy' if path.suffix.lower() == '.json' else 'dummy')
    mapping_dir = (ROOT / 'DataMapping' / 'output' if args.dataset == 'polypharmacy'
                   else args.work_dir / 'mapping')
    model = None
    if not args.dry_run:
        from dotenv import load_dotenv
        load_dotenv(HERE / '.env')
        if not os.environ.get('OPENAI_API_KEY'):
            raise ValueError(f'No OpenAI API key. Put OPENAI_API_KEY=... in {HERE / ".env"} '
                             '(copy .env.example there), or set the OPENAI_API_KEY environment variable.')
        model = args.model or os.environ.get('OPENAI_MODEL') or DEFAULT_MODEL
    patient = load_patient(path, args.work_dir)
    logger.info('Retrieving evidence for %s from Neo4j dataset %r.', patient['patient_id'], args.dataset)
    result = retrieve_evidence(patient, args, mapping_dir)
    package = build_packages(result, args.budget_tokens, args.graph_share, args.links_per_fact)[args.arm]
    inputs = {'arm_description': ARM_DESCRIPTIONS[args.arm],
              'patient_record': patient_text(patient, args.include_notes),
              'coverage': coverage_text(result, package),
              'evidence': evidence_text(result, package['items'])}
    now = datetime.now(timezone.utc)
    stem = f"{patient['patient_id']}_{args.arm}_{now.strftime('%Y%m%d-%H%M%S')}"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if args.dry_run:
        prompts = load_prompts()
        preview = args.output_dir / f'{stem}_prompt.txt'
        preview.write_text('SYSTEM PROMPT\n' + prompts['system'] + '\n\nSTEP 1 PROMPT (conflicts)\n'
                           + prompts['analysis'].format(**inputs), encoding='utf-8')
        (args.output_dir / f'{stem}_evidence.json').write_text(json.dumps(
            {'package': package, 'evidence': {h: result['evidence'][h] for h in package['items']},
             'coverage': result['coverage']}, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        print(f'Dry run: no OpenAI call. Saved {preview} and {stem}_evidence.json')
        return 0
    analysis, plan, usage = run_llm(inputs, model=model, reasoning_effort=args.reasoning_effort,
                                    timeout=args.timeout)
    check = check_citations(analysis, plan, set(package['items']))
    meta = {'patient_id': patient['patient_id'], 'arm': args.arm, 'model': model,
            'reasoning_effort': args.reasoning_effort, 'dataset': args.dataset,
            'generated_utc': now.isoformat(timespec='seconds'), 'budget_tokens': args.budget_tokens,
            'graph_share': args.graph_share, 'coverage': inputs['coverage']}
    text = render_report(meta, patient, result, package, analysis, plan, check)
    (args.output_dir / f'{stem}.txt').write_text(text, encoding='utf-8')
    record = {**meta, 'source_file': str(path), 'include_notes': args.include_notes,
              'retrieval': {'top_k': args.top_k, 'guided_top_k': args.guided_top_k,
                            'links_per_fact': args.links_per_fact, 'graph_share': args.graph_share,
                            'fact_order': 'risk facts, hierarchy hops, shared proteins, indications',
                            'mode': result['mode'],
                            'index_signature': result['index_signature'], 'graph': result['graph']},
              'prompt_sha256': prompt_hashes(), 'package': package,
              'evidence': {h: result['evidence'][h] for h in package['items']},
              'analysis': analysis.model_dump(), 'recommendations': plan.model_dump(),
              'citation_check': check, 'usage': usage}
    (args.output_dir / f'{stem}.json').write_text(json.dumps(record, indent=2, ensure_ascii=False)
                                                  + '\n', encoding='utf-8')
    if args.show:
        print(text)
    print(f"Saved {args.output_dir / (stem + '.txt')} and {stem}.json "
          f"({len(analysis.conflicts)} conflicts, {check['valid']}/{check['citations']} citations valid)")
    return 0


def _read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def _summarize_mapping(mapping):
    for row in _read_csv(mapping / 'patient_entities.csv'):
        if row['status'] != 'mapped':
            logger.warning('%s: %s "%s" is %s, so the graph is not searched for it.',
                           row['patient_id'], row['category'][:-1], row['query'], row['status'])
    for row in _read_csv(mapping / 'drugs.csv'):
        if row['dailymed_status'] != 'candidates_review_required' and \
                row['openfda_status'] != 'candidates_review_required':
            logger.warning('%s: no drug label found (DailyMed %s, openFDA %s).', row['drug_name'],
                           row['dailymed_status'], row['openfda_status'])


def prepare(args):
    records = sorted(args.records.glob('patient_*.txt'))
    if not records:
        raise ValueError(f'No patient_*.txt records in {args.records}')
    patients_dir = args.work_dir / 'patients'
    patients_dir.mkdir(parents=True, exist_ok=True)
    for old in patients_dir.glob('patient_*.json'):
        old.unlink()  # only this script's own copies; records removed since stay removed
    ids = []
    for path in records:
        patient = parse_record(path)
        ids.append(patient['patient_id'])
        (patients_dir / f"patient_{patient['patient_id']}.json").write_text(
            json.dumps(patient, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    if len(set(ids)) != len(ids):
        raise ValueError('Two records share a Patient ID')
    logger.info('Read %d records: %s', len(ids), ', '.join(ids))
    mapping, index = args.work_dir / 'mapping', args.work_dir / 'text_index'
    keys = ['--keys', str(args.keys)] if args.keys else []
    steps = [
        ('Map the patients to PrimeKG and fetch their drug labels', 'DataMapping.main',
         ['--input', str(SAMPLE_EDGES), '--select', 'first', '--all-rows', '--nodes', str(NODES),
          '--patients', str(patients_dir), '--aliases', str(merged_aliases(args.work_dir)),
          '--output', str(mapping), '--max-candidates', str(args.max_candidates)]
         + (['--offline'] if args.offline else [])),
        ('Build the text index (chunks and embeddings)', 'TextRetrieval.main',
         ['build', '--demo', '--input', str(mapping / 'label_sections.jsonl'), '--output', str(index)]),
    ]
    if not args.local_only:
        steps += [
            (f"Import the graph into Neo4j dataset '{args.dataset}'", 'DataMapping.neo4j_loader',
             ['--input-dir', str(mapping), '--dataset', args.dataset] + keys),
            ('Load the chunks and the vector index', 'GraphRetrieval.chunk_vector_index',
             ['load', '--index-dir', str(index), '--graph-input-dir', str(mapping),
              '--dataset', args.dataset] + keys),
            ('Add the PrimeKG edges around the patients', 'GraphRetrieval.graph_retrieval',
             ['expand', '--mapping-dir', str(mapping), '--dataset', args.dataset]
             + (['--kg', str(args.kg)] if args.kg else []) + keys),
        ]
    for number, (title, module, argv) in enumerate(steps, 1):
        print(f'\n[{number}/{len(steps)}] {title}', flush=True)
        code = subprocess.run([sys.executable, '-m', module, *argv], cwd=ROOT).returncode
        if code == 1 and module == 'DataMapping.main':
            logger.warning('Some label lookups failed; continuing with the labels that were found.')
        elif code != 0:
            raise PrepareError(f'Step {number} failed (exit {code}). To retry it alone: '
                               f'python -m {module} ' + ' '.join(argv))
        if module == 'DataMapping.main':
            _summarize_mapping(mapping)
    where = 'locally only (no Neo4j writes)' if args.local_only else f"into Neo4j dataset '{args.dataset}'"
    print(f'\nPrepared {len(ids)} patients {where}. Next: '
          'python -m LLMReport.medication_report report DP001 --print')
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare', help='Load the dummy patients into their own Neo4j dataset')
    prep.add_argument('--records', type=Path, default=RECORDS_DIR, help='Folder of patient_*.txt records')
    prep.add_argument('--max-candidates', type=int, default=3,
                      help='Label candidates per drug per source (DailyMed, openFDA)')
    prep.add_argument('--kg', type=Path, help='Full PrimeKG kg.csv (default: as graph_retrieval expand)')
    prep.add_argument('--offline', action='store_true', help='Reuse cached label responses only')
    prep.add_argument('--local-only', action='store_true',
                      help='Map, fetch labels and build the index, but do not write to Neo4j')
    rep = commands.add_parser('report', help='Write a conflict report for one patient')
    rep.add_argument('patient', help='Patient file (.txt record or mapped .json), or an ID such as DP003')
    rep.add_argument('--arm', choices=ARMS, default='combined', help='Evidence package the model sees')
    rep.add_argument('--model', help=f'OpenAI model (default: OPENAI_MODEL, else {DEFAULT_MODEL})')
    rep.add_argument('--reasoning-effort', choices=('low', 'medium', 'high', 'xhigh', 'max'),
                     help='Reasoning effort for reasoning models (default: the model default)')
    rep.add_argument('--budget-tokens', type=int, default=3000)
    rep.add_argument('--top-k', type=int, default=5, help='Passages per patient query')
    rep.add_argument('--guided-top-k', type=int, default=3, help='Passages per graph-guided query')
    rep.add_argument('--links-per-fact', type=int, default=2)
    rep.add_argument('--graph-share', type=float, default=GRAPH_SHARE,
                     help='Most of the combined budget graph facts may use (0-1)')
    rep.add_argument('--include-notes', action='store_true',
                     help='Also send the free-text NOTES (left out by default: they can give away the answer)')
    rep.add_argument('--output-dir', type=Path, default=REPORTS_DIR)
    rep.add_argument('--print', dest='show', action='store_true', help='Also print the report')
    rep.add_argument('--dry-run', action='store_true', help='Save the evidence and prompt; no OpenAI call')
    rep.add_argument('--timeout', type=int, default=300, help='Seconds per OpenAI request')
    rep.add_argument('--model-dir', type=Path, help='Embedding model folder (default: TextRetrieval)')
    for command, dataset in ((prep, 'dummy'), (rep, None)):
        command.add_argument('--dataset', default=dataset,
                             help='Neo4j dataset (report default: dummy for .txt, polypharmacy for .json)')
        command.add_argument('--work-dir', type=Path, default=WORK_DIR)
        command.add_argument('--keys', type=Path, help='Neo4j keys file (default: DataMapping/neo4jkey)')
        command.add_argument('-v', '--verbose', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'prepare' and args.max_candidates < 1:
        parser.error('Require a positive --max-candidates')
    if args.command == 'report' and min(args.budget_tokens, args.top_k, args.guided_top_k,
                                        args.links_per_fact, args.timeout) < 1:
        parser.error('Require positive budget, top-k, guided-top-k, links-per-fact and timeout')
    if args.command == 'report' and not 0 < args.graph_share <= 1:
        parser.error('Require 0 < --graph-share <= 1')
    return args


def _describe_api_error(exc):
    status = getattr(exc, 'status_code', None)
    hint = {401: 'the OpenAI API key was rejected; check OPENAI_API_KEY in LLMReport/.env',
            403: 'this key cannot use that model', 404: 'unknown model name; check --model or OPENAI_MODEL',
            429: 'rate limit or quota reached on the OpenAI account'}.get(status, 'check connectivity, '
                                                                          'credentials and the model name')
    return f"{type(exc).__name__}{f' ({status})' if status else ''}: {hint}"


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    for name in ('neo4j', 'httpx', 'openai', 'urllib3'):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        return prepare(args) if args.command == 'prepare' else report(args)
    except ImportError as exc:
        logger.error('Missing dependency (%s). Install it with: python -m pip install -r '
                     'LLMReport/requirements.txt', exc.name or exc)
        return 2
    except (OSError, ValueError, KeyError) as exc:
        logger.error('%s', exc)
        return 2
    except RuntimeError as exc:  # PrepareError, LLMError, and the retrievers' state errors
        logger.error('%s', exc)
        return 1
    except Exception as exc:
        # Driver and API messages can include connection details; print a description only.
        logger.error('Request failed: %s', _describe_api_error(exc))
        if args.verbose:
            logger.debug('Details', exc_info=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
