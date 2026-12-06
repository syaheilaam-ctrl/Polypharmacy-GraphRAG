# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Builds text-only, graph-only, and combined evidence packages (the GraphRAG arm).
# Output: GraphRetrieval/output/combined_all_patients.json under a shared token budget.
"""Combined graph + label-text retrieval (the GraphRAG arm), with equal-budget
evidence packages for all three experiment arms.

For each mapped patient this:
  1. runs the text-only patient queries (TextRetrieval's fixed queries, searched in
     Neo4j) and the graph-only templates (graph_retrieval.py);
  2. turns graph facts into narrower label searches ("graph-guided"). A side effect
     searches that drug's label for the PrimeKG term (for example Cough); an
     interaction searches each drug's label for the other drug and its drug class; a
     contraindication searches for the condition; a shared protein for the protein;
  3. links a passage to a graph fact when the passage comes from the label of a drug
     in the fact and mentions one of the fact's terms: the PrimeKG term the drug's
     edge points to (plus the patient's own term when the match is exact), or for
     interactions the other drug or its class. A hierarchy hop's far end is not a
     term: it is a different concept. For a cascade, drug A's label must mention the
     side effects and drug B's label the condition;
  4. builds three packages under one token budget, so the comparison measures which
     evidence helps rather than how much:
       text_only   patient-query passages, fused across queries by reciprocal rank
       graph_only  graph facts in template order
       combined    graph facts, then up to two linked passages per fact (so one fact
                   with a common term cannot crowd out the rest), then the remaining
                   patient-query passages

Evidence is stored once by handle (G1, G2, ... graph facts; T1, T2, ... label
passages) and each package lists handles. A link means the label and the graph
mention the same thing, not two independent confirmations: PrimeKG side effects come
from SIDER, which was mined from drug labels. Matching is by whole-word mention,
which is transparent but misses synonyms. Drug classes come only from exactly
matched labels, never from combination products.

Run from the repository root after the chunk `load` and the graph `expand`:

    python -m GraphRetrieval.combined_retrieval --output GraphRetrieval/output/combined_all_patients.json

Needs DataMapping/requirements.txt, TextRetrieval/requirements.txt and the
downloaded embedding model.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import logging
from pathlib import Path
import re
import sys

if __package__ in (None, ''):
    # Direct execution: make the repository root importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from GraphRetrieval.chunk_vector_index import DEFAULT_MODEL_DIR, MODES, Neo4jChunkRetriever
from GraphRetrieval.graph_retrieval import (DEFAULT_MAPPING_DIR, DEFAULT_PATIENTS, GraphRetriever,
                                            GraphRetrievalError, _printable, open_session,
                                            read_rows, sample_file_name)

RRF_K = 60  # the usual reciprocal-rank-fusion constant
DEFAULT_BUDGET = 3000
DEFAULT_LINKS_PER_FACT = 2
MAX_CASCADE_EFFECTS = 5
SIDE_EFFECT_SECTIONS = ('adverse_reactions', 'boxed_warning', 'precautions', 'warnings',
                        'warnings_and_cautions')
CONTRAINDICATION_SECTIONS = ('contraindications', 'precautions', 'warnings', 'warnings_and_cautions')
INTERACTION_SECTIONS = ('boxed_warning', 'drug_interactions', 'precautions', 'warnings',
                        'warnings_and_cautions')
PROTEIN_SECTIONS = ('drug_interactions', 'mechanism_of_action')
SIDE_EFFECT_ENDING = 'Drug label warnings, precautions and adverse reactions.'
# Classes from combination products (for example fosinopril with hydrochlorothiazide)
# would describe the wrong drug, so only these label matches supply classes.
EXACT_LABEL_MATCHES = ['exact_generic_name', 'exact_normalized_product_name', 'salt_or_variant']
NOTE = ('Packages share one token budget. A graph-passage link means both mention the same '
        'term, not two independent confirmations. Evidence candidates, not risk verdicts.')
logger = logging.getLogger(__name__)

DRUG_CLASSES = '''
UNWIND $drug_keys AS key
MATCH (d:Drug:PGRMapping {dataset: $dataset, source: key[0], id: key[1]})-[r:HAS_LABEL]->(:DrugLabel)-[:HAS_PHARM_CLASS]->(c:PharmClass)
WHERE r.match_type IN $match_types
RETURN key, collect(DISTINCT c.name) AS classes
'''


def _key(drug):
    return (drug['source'], drug['id'])


def _normalize(value, *, term=False):
    """Lowercase; drop possessives (Parkinson's -> parkinson) and hyphens; for a term,
    also drop a trailing qualifier such as PrimeKG's "(disease)"."""
    value = value.lower().replace('’', "'")
    if term:
        value = re.sub(r'\s*\([^)]*\)\s*$', '', value)
    value = re.sub(r"'s\b", '', value).replace('-', ' ')
    return ' '.join(value.split())


def mentions(text, terms):
    """The terms that occur in text as whole words, ignoring case and possessives."""
    normalized = _normalize(text)
    found = set()
    for term in terms:
        word = _normalize(term or '', term=True)
        if word and re.search(r'(?<![a-z0-9])' + re.escape(word) + r'(?![a-z0-9])', normalized):
            found.add(term)
    return sorted(found)


class CombinedRetriever:
    """Text-only, graph-only and combined evidence for one patient at a time.

    text_retriever: Neo4jChunkRetriever, or TextRetrieval's FAISS Retriever (same interface).
    graph_retriever: graph_retrieval.GraphRetriever.
    session: Neo4j session used for drug classes; None skips class expansion.
    """

    def __init__(self, text_retriever, graph_retriever, *, session=None, dataset='polypharmacy',
                 top_k=5, guided_top_k=3, budget_tokens=DEFAULT_BUDGET,
                 links_per_fact=DEFAULT_LINKS_PER_FACT):
        if min(top_k, guided_top_k, budget_tokens, links_per_fact) < 1:
            raise ValueError('Require positive top_k, guided_top_k, budget_tokens and links_per_fact')
        self.text, self.graph, self.session, self.dataset = (text_retriever, graph_retriever,
                                                             session, dataset)
        self.top_k, self.guided_top_k, self.budget = top_k, guided_top_k, budget_tokens
        self.links_per_fact = links_per_fact
        self.tokenizer = text_retriever.encoder.tokenizer
        self.indexed = {(chunk['drug_source'], chunk['drug_id']) for chunk in text_retriever.chunks}

    def tokens(self, text):
        return len(self.tokenizer.encode(text, add_special_tokens=False))

    def retrieve(self, patient):
        from TextRetrieval.patients import retrieve_patient
        graph = self.graph.retrieve(patient)
        text = retrieve_patient(self.text, patient, top_k=self.top_k)
        facts = {fact['id']: dict(fact, kind='graph_fact', text=fact['statement'])
                 for fact in graph['evidence']}
        classes = self._classes(facts.values())

        queries, found, best = [], defaultdict(list), {}
        for query in text['queries']:
            record = {'id': f'Q{len(queries) + 1}', 'origin': 'patient_query',
                      'category': query['category'], 'focus': query['focus'],
                      'drug': query['drug_name'], 'query': query['query'], 'status': query['status']}
            self._collect(record, query['results'], found, best)
            queries.append(record)
        for spec in self._guided_specs(facts.values(), self._routes(patient), classes):
            response = self.text.search(spec['query'], top_k=self.guided_top_k,
                                        drugs={spec['drug_key']}, sections=set(spec['sections']))
            record = {'id': f'Q{len(queries) + 1}', 'origin': 'graph_guided',
                      'graph_facts': spec['graph_facts'], 'drug': spec['drug_name'],
                      'query': spec['query'], 'sections': spec['sections'],
                      'status': response['status']}
            self._collect(record, response['results'], found, best)
            queries.append(record)

        # Patient-query passages are fused by reciprocal rank; graph-guided-only passages
        # (no patient-query rank) follow, by score.
        rrf = defaultdict(float)
        for chunk, hits in found.items():
            for hit in hits:
                if hit['origin'] == 'patient_query':
                    rrf[chunk] += 1 / (RRF_K + hit['rank'])
        order = sorted(best, key=lambda chunk: (-rrf[chunk], -best[chunk]['score'], chunk))
        handle = {chunk: f'T{number}' for number, chunk in enumerate(order, 1)}
        passages = {handle[chunk]: self._passage(best[chunk], found[chunk], rrf[chunk])
                    for chunk in order}
        for record in queries:
            record['results'] = [{'id': handle[result['chunk_id']], 'rank': result['rank'],
                                  'score': result['score']} for result in record['results']]

        for fact_id, fact in facts.items():
            fact['label_passages'], fact['tokens'] = [], self.tokens(fact['text'])
            drugs = {_key(drug) for drug in fact['drugs']}
            for passage_id, passage in passages.items():
                drug = _key(passage['drug'])
                if drug in drugs:
                    terms = mentions(passage['text'], self._terms(fact, drug, classes))
                    if terms:
                        fact['label_passages'].append({'id': passage_id, 'terms': terms})
                        passage['graph_facts'].append({'id': fact_id, 'terms': terms})

        fact_ids = list(facts)
        text_ids = [handle[chunk] for chunk in order if rrf[chunk] > 0]
        linked = []
        for fact_id in fact_ids:
            ranked = sorted(facts[fact_id]['label_passages'],
                            key=lambda link: (-passages[link['id']]['best_score'], link['id']))
            # A fact's best passages; one already promoted for an earlier fact still counts.
            linked += [link['id'] for link in ranked[:self.links_per_fact] if link['id'] not in linked]
        combined = fact_ids + linked + [item for item in text_ids if item not in linked]
        evidence = {**facts, **passages}
        mentioned = [fact_id for fact_id in fact_ids if facts[fact_id]['label_passages']]
        return {
            'patient_id': patient.get('patient_id'), 'mode': self.text.manifest['settings']['mode'],
            'index_signature': self.text.manifest['build_signature'], 'dataset': self.dataset,
            'budget_tokens': self.budget, 'graph': graph['graph'],
            'coverage': {'graph': graph['coverage'], 'text': text['medication_coverage']},
            'packages': {'text_only': self._package(text_ids, evidence),
                         'graph_only': self._package(fact_ids, evidence),
                         'combined': self._package(combined, evidence)},
            'summary': {'graph_facts': len(fact_ids), 'label_passages': len(passages),
                        'patient_queries': len(text['queries']),
                        'graph_guided_queries': len(queries) - len(text['queries']),
                        'facts_with_label_mentions': mentioned,
                        'facts_without_label_mentions': [f for f in fact_ids if f not in mentioned]},
            'evidence': evidence, 'queries': queries, 'note': NOTE}

    def _package(self, ids, evidence):
        """Items in priority order until the next one would exceed the budget."""
        chosen, used = [], 0
        for item in ids:
            cost = evidence[item]['tokens']
            if used + cost > self.budget:
                break
            chosen.append(item)
            used += cost
        return {'items': chosen, 'tokens': used, 'omitted': len(ids) - len(chosen)}

    @staticmethod
    def _collect(record, hits, found, best):
        record['results'] = []
        for hit in hits:
            chunk = hit['chunk_id']
            found[chunk].append({'query': record['id'], 'origin': record['origin'],
                                 'rank': hit['rank'], 'score': hit['score']})
            if chunk not in best or hit['score'] > best[chunk]['score']:
                best[chunk] = hit
            record['results'].append({'chunk_id': chunk, 'rank': hit['rank'], 'score': hit['score']})

    def _passage(self, hit, found_by, rrf):
        labels = {}
        for location in hit.get('provenance', []):
            for origin in location.get('origins', []):
                labels.setdefault((str(origin.get('api')), str(origin.get('setid'))), {
                    'api': origin.get('api'), 'set_id': origin.get('setid'),
                    'label_url': origin.get('label_url'),
                    'review_required': bool(origin.get('review_required'))})
        return {'kind': 'label_passage', 'chunk_id': hit['chunk_id'], 'text': hit['text'],
                'drug': {'name': hit['drug_name'], 'source': hit['drug_source'], 'id': hit['drug_id']},
                'section': hit['section'], 'best_score': hit['score'], 'rrf': round(rrf, 6),
                'labels': [labels[key] for key in sorted(labels)], 'found_by': found_by,
                'graph_facts': [], 'tokens': self.tokens(hit['text'])}

    def _classes(self, facts):
        keys = sorted({_key(drug) for fact in facts for drug in fact['drugs']})
        if self.session is None or not keys:
            return {}
        rows = read_rows(self.session, DRUG_CLASSES, {
            'dataset': self.dataset, 'drug_keys': [list(key) for key in keys],
            'match_types': EXACT_LABEL_MATCHES})
        return {tuple(row['key']): sorted(row['classes']) for row in rows}

    @staticmethod
    def _routes(patient):
        routes = {}
        for medication in patient.get('medications', []):
            mapping = medication.get('primekg_mapping') or {}
            if mapping.get('status') == 'mapped':
                routes[(mapping['primekg_source'], mapping['primekg_id'])] = medication.get('route', '')
        return routes

    @staticmethod
    def _terms(fact, passage_drug, classes):
        """Words that tie a passage from passage_drug's label to this fact. The drug's own
        name is left out, because its label mentions it everywhere."""
        if fact['template'] == 'prescribing_cascade':
            # graph_nodes is [condition, side effects...]: drug A's label should mention the
            # side effects, drug B's label the condition it is used for.
            nodes = fact['graph_nodes']
            return {node['name'] for node in
                    (nodes[1:] if _key(fact['drugs'][0]) == passage_drug else nodes[:1])}
        # The node the drug's edge points to (effect, condition or protein). A hop's far end
        # and the patient's wording describe the fact only when the match is exact.
        nodes = fact['graph_nodes']
        terms = {nodes[0]['name']} if nodes else set()
        if fact['match'] == 'exact':
            terms |= {term['name'] for term in fact['patient_terms'] if term['category'] != 'medication'}
        for drug in fact['drugs']:
            if _key(drug) != passage_drug:
                terms.add(drug['name'])
                terms.update(classes.get(_key(drug), []))
        return terms

    def _guided_specs(self, facts, routes, classes):
        specs = {}

        def add(fact, drug, focus, sections, ending):
            key = _key(drug)
            if key not in self.indexed:
                return  # no label chunks for this drug (for example Lepirudin)
            medication = ' '.join(part for part in (drug['name'], routes.get(key, '')) if part)
            query = f'{focus}. Medication: {medication}. {ending}'
            spec = specs.setdefault((query, key, sections), {
                'query': query, 'drug_key': key, 'drug_name': drug['name'],
                'sections': list(sections), 'graph_facts': []})
            if fact['id'] not in spec['graph_facts']:
                spec['graph_facts'].append(fact['id'])

        for fact in facts:
            template, nodes, drugs = fact['template'], fact['graph_nodes'], fact['drugs']
            if template == 'side_effect':
                add(fact, drugs[0], nodes[0]['name'], SIDE_EFFECT_SECTIONS, SIDE_EFFECT_ENDING)
            elif template == 'drug_condition' and fact.get('relation') == 'contraindication':
                add(fact, drugs[0], 'Contraindicated in ' + nodes[0]['name'],
                    CONTRAINDICATION_SECTIONS, 'Drug label contraindications and warnings.')
            elif template == 'drug_interaction':
                for drug, partner in ((drugs[0], drugs[1]), (drugs[1], drugs[0])):
                    names = ', '.join([partner['name']] + classes.get(_key(partner), [])[:2])
                    add(fact, drug, 'Drug interactions with ' + names, INTERACTION_SECTIONS,
                        'Drug label drug interactions and warnings.')
            elif template == 'prescribing_cascade':
                for effect in nodes[1:1 + MAX_CASCADE_EFFECTS]:
                    add(fact, drugs[0], effect['name'], SIDE_EFFECT_SECTIONS, SIDE_EFFECT_ENDING)
            elif template == 'shared_protein':
                for drug in drugs:
                    add(fact, drug, f"{nodes[0]['name']} metabolism and drug interactions",
                        PROTEIN_SECTIONS, 'Drug label drug interactions and mechanism of action.')
        return list(specs.values())


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--input', type=Path, default=DEFAULT_PATIENTS,
                        help='Mapped patient JSON file or directory')
    parser.add_argument('--mapping-dir', type=Path, default=DEFAULT_MAPPING_DIR,
                        help='DataMapping output (for the sample edge file name)')
    parser.add_argument('--output', type=Path, help='Save results to JSON (otherwise print)')
    parser.add_argument('--budget-tokens', type=int, default=DEFAULT_BUDGET,
                        help='Evidence budget shared by all three packages, in embedding-model tokens')
    parser.add_argument('--top-k', type=int, default=5, help='Passages per patient query')
    parser.add_argument('--guided-top-k', type=int, default=3, help='Passages per graph-guided query')
    parser.add_argument('--links-per-fact', type=int, default=DEFAULT_LINKS_PER_FACT,
                        help='Linked passages promoted per graph fact in the combined package')
    parser.add_argument('--mode', choices=sorted(MODES), help='Which loaded chunk corpus to search')
    parser.add_argument('--model-dir', type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument('--dataset', default='polypharmacy', help='Loader namespace in Neo4j')
    parser.add_argument('--keys', type=Path,
                        help='Neo4j keys file (default: newest .txt in DataMapping/neo4jkey)')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Show debug logs and Neo4j server notifications')
    args = parser.parse_args(argv)
    if (min(args.budget_tokens, args.top_k, args.guided_top_k, args.links_per_fact) < 1
            or not args.dataset.strip()):
        parser.error('Require positive budget, top-k, guided-top-k and links-per-fact, '
                     'and a nonempty dataset')
    return args


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format='%(levelname)s %(message)s')
    # Never enable driver debug logs while credentials are in use.
    logging.getLogger('neo4j').setLevel(logging.WARNING)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    try:
        files = [args.input] if args.input.is_file() else sorted(args.input.glob('patient_*.json'))
        if not files:
            raise ValueError(f'No patient JSON files in {args.input}')
        if args.output and args.output.resolve() in {path.resolve() for path in files}:
            raise ValueError('Output must not overwrite a patient input')
        with open_session(args.keys, verbose=args.verbose) as session:
            combined = CombinedRetriever(
                Neo4jChunkRetriever(session, args.model_dir, dataset=args.dataset, mode=args.mode),
                GraphRetriever(session, dataset=args.dataset,
                               sample_file=sample_file_name(args.mapping_dir)),
                session=session, dataset=args.dataset, top_k=args.top_k,
                guided_top_k=args.guided_top_k, budget_tokens=args.budget_tokens,
                links_per_fact=args.links_per_fact)
            result = {'patients': [combined.retrieve(json.loads(path.read_text(encoding='utf-8')))
                                   for path in files]}
        for output in result['patients']:
            sizes = {name: len(package['items']) for name, package in output['packages'].items()}
            logger.info('%s: package items %s, %d of %d graph facts mentioned in label passages',
                        output['patient_id'], sizes, len(output['summary']['facts_with_label_mentions']),
                        output['summary']['graph_facts'])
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
    except (GraphRetrievalError, RuntimeError) as exc:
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
