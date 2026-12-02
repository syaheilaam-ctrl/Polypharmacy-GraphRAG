# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Selects, deduplicates, and chunks label sections before embedding.
# Output: Returns review decisions, cleaned sections, and traceable text chunks in memory.
"""Review selection, conservative deduplication, and tokenizer-aware chunking."""
import csv
import hashlib
import json
import re
from pathlib import Path


def stable_id(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_jsonl(path):
    with Path(path).open(encoding='utf-8') as stream:
        for number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except ValueError as exc:
                    raise ValueError(f'{path}:{number}: invalid JSON') from exc


def review_key(row):
    return (row.get('drug_source') or 'DrugBank', row['drug_id'], row['api'], row['setid'])


def load_reviews(path):
    result = {}
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        required = {'drug_id', 'api', 'setid', 'decision', 'reason', 'reviewer'}
        if not required <= set(reader.fieldnames or []):
            raise ValueError('Review CSV requires ' + ', '.join(sorted(required)))
        for row in reader:
            if row['decision'] not in {'keep', 'reject', 'uncertain'}:
                raise ValueError('Review decision must be keep, reject, or uncertain')
            if not all(row.get(k, '').strip() for k in required):
                raise ValueError('Review rows require nonempty identifiers, reason, and reviewer')
            key = review_key(row)
            if key in result:
                raise ValueError('Duplicate review decision: ' + str(key))
            result[key] = row
    return result


def prepare_sections(path, *, demo=False, reviews=None):
    if not demo and reviews is None:
        raise ValueError('Choose demo mode or supply label reviews')
    grouped = {}
    counts = {'input_sections': 0, 'excluded_sections': 0, 'empty_sections': 0}
    for row in read_jsonl(path):
        counts['input_sections'] += 1
        required = ('drug_id', 'drug_source', 'drug_name', 'api', 'setid', 'section', 'text', 'section_id')
        if any(not isinstance(row.get(key), str) or (key != 'text' and not row[key].strip())
               for key in required):
            raise ValueError('Label section is missing required string metadata')
        decision = (reviews or {}).get(review_key(row))
        if not demo and (decision is None or decision['decision'] != 'keep'):
            counts['excluded_sections'] += 1
            continue
        text = ' '.join(row['text'].split())
        if not text:
            counts['empty_sections'] += 1
            continue
        # Do not merge distinct drugs or section categories. Keep every source origin.
        key = (row['drug_source'], row['drug_id'], row['section'], text)
        origin = {key: row.get(key, '') for key in (
            'section_id', 'api', 'setid', 'record_id', 'version', 'effective_time',
            'label_url', 'requests', 'text_sha256')}
        origin['review'] = decision if not demo else None
        origin['review_required'] = demo
        if key not in grouped:
            grouped[key] = {'drug_id': row['drug_id'], 'drug_source': row['drug_source'],
                            'drug_name': row['drug_name'], 'section': row['section'],
                            'text': text, 'origins': []}
        if origin not in grouped[key]['origins']:
            grouped[key]['origins'].append(origin)
    counts['selected_sections'] = counts['input_sections'] - counts['excluded_sections'] - counts['empty_sections']
    counts['unique_sections'] = len(grouped)
    return list(grouped.values()), counts


def chunk_sections(sections, tokenizer, *, max_tokens=180, overlap=30, model_limit=256):
    if not 0 <= overlap < max_tokens or not 32 <= max_tokens <= model_limit:
        raise ValueError('Require 32 <= max_tokens <= model limit, and 0 <= overlap < max_tokens')
    special = tokenizer.num_special_tokens_to_add(pair=False)
    chunks = {}
    for section in sections:
        prefix = f"Drug: {section['drug_name']}. Section: {section['section'].replace('_', ' ')}. "
        budget = max_tokens - special - len(tokenizer.encode(prefix, add_special_tokens=False)) - 2
        if budget <= overlap:
            raise ValueError('Chunk size too small for metadata prefix and overlap')
        text = section['text']
        offsets = tokenizer(text, add_special_tokens=False, truncation=False,
                            return_offsets_mapping=True, verbose=False)['offset_mapping']
        if not offsets:
            continue
        sentence_ends = {m.end() for m in re.finditer(r'[.!?](?=\s|$)', text)}
        start = 0
        while start < len(offsets):
            end = min(start + budget, len(offsets))
            if end < len(offsets):
                # Prefer a sentence boundary in the final third of this window.
                boundaries = [i for i in range(start + max(overlap + 1, budget * 2 // 3), end + 1)
                              if offsets[i - 1][1] in sentence_ends]
                if boundaries:
                    end = boundaries[-1]
            a, b = offsets[start][0], offsets[end - 1][1]
            passage = text[a:b]
            embedding_text = prefix + passage
            token_count = len(tokenizer.encode(embedding_text, add_special_tokens=True))
            while token_count > max_tokens and end > start + 1:
                end -= 1
                b = offsets[end - 1][1]
                passage = text[a:b]
                embedding_text = prefix + passage
                token_count = len(tokenizer.encode(embedding_text, add_special_tokens=True))
            if token_count > max_tokens:
                raise ValueError('Cannot fit passage within embedding token limit')
            identifier = stable_id([section['drug_source'], section['drug_id'], section['section'], passage])
            if identifier not in chunks:
                chunks[identifier] = {key: section[key] for key in
                                      ('drug_id', 'drug_source', 'drug_name', 'section')}
                chunks[identifier].update(chunk_id=identifier, text=passage, embedding_text=embedding_text,
                                          token_count=token_count, provenance=[])
            location = {'section_text_sha256': hashlib.sha256(text.encode()).hexdigest(), 'start_char': a, 'end_char': b,
                        'origins': section['origins']}
            if location not in chunks[identifier]['provenance']:
                chunks[identifier]['provenance'].append(location)
            if end == len(offsets):
                break
            start = max(start + 1, end - overlap)
    return list(chunks.values())
