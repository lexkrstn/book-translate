#!/usr/bin/env python3
"""
glossary.py - Term-consistency glossary for parallel-subagent translation.

A separate sub-agent translates each chunk with a fresh context. Without
shared state, the same proper noun can get translated three different ways
across a 100-chunk book. This module manages a hand-editable glossary.json
that the main agent injects into each sub-agent's prompt as a per-chunk term
table — so every sub-agent sees the same canonical translations for the
terms that matter to its chunk.

The schema (v2):

    {
      "version": 2,
      "terms": [
        {"id": "Manhattan", "source": "Manhattan", "target": "曼哈顿",
         "category": "place", "aliases": [], "gender": "unknown",
         "confidence": "medium", "frequency": 12,
         "evidence_refs": [], "chunks": [], "notes": ""}
      ],
      "high_frequency_top_n": 20,
      "applied_meta_hashes": {}
    }

Lives at <temp_dir>/glossary.json and is meant to be hand-edited.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path


GLOSSARY_SCHEMA_VERSION = 2
DEFAULT_TOP_N = 20
# Chunks are about 20k characters, and a busy one can use well over 50 terms.
DEFAULT_MAX_TERMS = 200

CONFLICTS_FILE = 'glossary_conflicts.json'
REVIEW_FILE = 'glossary_review.md'
RARE_TERM_MAX_FREQUENCY = 2

VALID_GENDERS = ('male', 'female', 'nonbinary', 'unknown')
VALID_CONFIDENCES = ('low', 'medium', 'high')

_HEX_RE = re.compile(r'^[0-9a-f]+$')

_CJK_RANGES = (
    (0x3400, 0x4DBF),   # CJK Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0x3040, 0x309F),   # Hiragana
    (0x30A0, 0x30FF),   # Katakana
    (0xAC00, 0xD7AF),   # Hangul Syllables
)


def _contains_cjk(s):
    for c in s:
        cp = ord(c)
        for lo, hi in _CJK_RANGES:
            if lo <= cp <= hi:
                return True
    return False


def _canonical_json(data):
    """Stable JSON for hashing — sorted keys, no whitespace, unicode preserved."""
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def glossary_hash(glossary):
    """SHA-256 of the canonical glossary. Input order / whitespace insensitive."""
    return hashlib.sha256(_canonical_json(glossary).encode('utf-8')).hexdigest()


def term_hash(term):
    """SHA-256 of a single term's prompt-affecting fields.

    Aliases participate because they are injected into the per-chunk term
    table (别名 column): adding or editing an alias changes the prompt
    contract for chunks that already selected this term, so run_state must
    see a different hash and plan a re-translation. The alias segment is
    appended only when aliases exist, so alias-less terms keep their
    historical hash and existing run_state.json records stay valid.

    Gender participates for the same reason (Gender column). It is appended
    only when known, so terms with gender "unknown" keep their historical hash.
    """
    payload = f"{term.get('source', '')}→{term.get('target', '')}|{term.get('category', '')}"
    aliases = sorted(term.get('aliases', []) or [])
    if aliases:
        payload += '|aliases=' + json.dumps(aliases, ensure_ascii=False)
    gender = term.get('gender') or 'unknown'
    if gender != 'unknown':
        payload += '|gender=' + gender
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _v2_term_defaults(term):
    """Apply v2 defaults to a term in place. Caller must have already
    validated v1-shape required fields."""
    term.setdefault('id', term.get('source', ''))
    term.setdefault('aliases', [])
    term.setdefault('gender', 'unknown')
    term.setdefault('confidence', 'medium')
    term.setdefault('evidence_refs', [])
    term.setdefault('chunks', [])
    term.setdefault('notes', '')
    term.setdefault('frequency', 0)


def _validate_term_strict(term, idx, path):
    """Strict v2 validation for a single term. Raises ValueError mentioning
    the file `path` for context."""
    if not isinstance(term, dict):
        raise ValueError(f"Glossary term #{idx} in {path} must be an object")

    for required in ('source', 'target'):
        if required not in term:
            raise ValueError(
                f"Glossary term #{idx} in {path} missing required field '{required}'"
            )
        if not isinstance(term[required], str):
            raise ValueError(
                f"Glossary term #{idx} in {path}: field '{required}' must be a string, "
                f"got {type(term[required]).__name__}"
            )

    if 'category' in term and not isinstance(term['category'], str):
        raise ValueError(
            f"Glossary term #{idx} in {path}: field 'category' must be a string, "
            f"got {type(term['category']).__name__}"
        )

    if 'frequency' in term:
        if isinstance(term['frequency'], bool) or not isinstance(term['frequency'], int):
            raise ValueError(
                f"Glossary term #{idx} in {path}: field 'frequency' must be an integer, "
                f"got {type(term['frequency']).__name__}"
            )

    if 'id' not in term:
        raise ValueError(f"Glossary term #{idx} in {path} missing required field 'id'")
    if not isinstance(term['id'], str) or not term['id']:
        raise ValueError(
            f"Glossary term #{idx} in {path}: 'id' must be a non-empty string"
        )

    aliases = term.get('aliases', [])
    if not isinstance(aliases, list):
        raise ValueError(
            f"Glossary term #{idx} (id={term['id']!r}) in {path}: 'aliases' must be a list, "
            f"got {type(aliases).__name__}"
        )
    for a_idx, alias in enumerate(aliases):
        if not isinstance(alias, str):
            raise ValueError(
                f"Glossary term #{idx} (id={term['id']!r}) in {path}: alias #{a_idx} "
                f"must be a string, got {type(alias).__name__}"
            )
        if alias == '':
            raise ValueError(
                f"Glossary term id={term['id']!r} in {path}: alias #{a_idx} is the empty "
                f"string. Empty aliases match nothing — remove it."
            )
        if alias == term['source']:
            raise ValueError(
                f"Glossary term id={term['id']!r} in {path}: alias #{a_idx} ({alias!r}) "
                f"equals the term's own source. Drop the redundant alias."
            )
    if len(set(aliases)) != len(aliases):
        seen = set()
        dup = next((a for a in aliases if a in seen or seen.add(a)), None)
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: alias {dup!r} is duplicated "
            f"within the term's aliases list. Each alias must be unique per term."
        )

    gender = term.get('gender')
    if gender not in VALID_GENDERS:
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: 'gender' must be one of "
            f"{list(VALID_GENDERS)}, got {gender!r}"
        )

    confidence = term.get('confidence')
    if confidence not in VALID_CONFIDENCES:
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: 'confidence' must be one of "
            f"{list(VALID_CONFIDENCES)}, got {confidence!r}"
        )

    evidence_refs = term.get('evidence_refs', [])
    if not isinstance(evidence_refs, list):
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: 'evidence_refs' must be a list, "
            f"got {type(evidence_refs).__name__}"
        )
    for e_idx, ref in enumerate(evidence_refs):
        if not isinstance(ref, str):
            raise ValueError(
                f"Glossary term id={term['id']!r} in {path}: evidence_refs #{e_idx} "
                f"must be a string, got {type(ref).__name__}"
            )

    chunks = term.get('chunks', [])
    if not isinstance(chunks, list):
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: 'chunks' must be a list, "
            f"got {type(chunks).__name__}"
        )
    for c_idx, cid in enumerate(chunks):
        if not isinstance(cid, str):
            raise ValueError(
                f"Glossary term id={term['id']!r} in {path}: chunks #{c_idx} "
                f"must be a string, got {type(cid).__name__}"
            )

    notes = term.get('notes', '')
    if not isinstance(notes, str):
        raise ValueError(
            f"Glossary term id={term['id']!r} in {path}: 'notes' must be a string, "
            f"got {type(notes).__name__}"
        )


def _validate_cross_term_invariants(data, path):
    """Term id uniqueness + surface-form uniqueness across terms +
    high_frequency_top_n shape + applied_meta_hashes shape. Run after every
    term has passed individual validation."""
    terms = data['terms']

    seen_ids = {}
    for idx, t in enumerate(terms):
        if t['id'] in seen_ids:
            raise ValueError(
                f"Glossary at {path}: duplicate term id {t['id']!r} "
                f"(terms #{seen_ids[t['id']]} and #{idx}). Each term must have a unique id."
            )
        seen_ids[t['id']] = idx

    surface_owner = {}  # surface -> (term_id, "source"|"alias")
    for t in terms:
        surfaces = [(t['source'], 'source')] + [(a, 'alias') for a in t.get('aliases', [])]
        for surface, role in surfaces:
            if surface in surface_owner:
                other_id, other_role = surface_owner[surface]
                raise ValueError(
                    f"Glossary at {path}: surface form {surface!r} appears as "
                    f"{other_role} of term id={other_id!r} AND as {role} of term id={t['id']!r}. "
                    f"v2 forbids the same surface form mapping to two different terms — "
                    f"the term table can only list one translation per word. "
                    f"Disambiguate by renaming one source, dropping one alias, or merging "
                    f"the two terms into a single entity."
                )
            surface_owner[surface] = (t['id'], role)

    if 'high_frequency_top_n' in data:
        top_n_val = data['high_frequency_top_n']
        if isinstance(top_n_val, bool) or not isinstance(top_n_val, int):
            raise ValueError(
                f"Glossary at {path}: 'high_frequency_top_n' must be an integer, "
                f"got {type(top_n_val).__name__}"
            )

    if 'applied_meta_hashes' in data:
        amh = data['applied_meta_hashes']
        if not isinstance(amh, dict):
            raise ValueError(
                f"Glossary at {path}: 'applied_meta_hashes' must be an object, "
                f"got {type(amh).__name__}"
            )
        for k, v in amh.items():
            if not isinstance(k, str):
                raise ValueError(
                    f"Glossary at {path}: 'applied_meta_hashes' key {k!r} must be a string"
                )
            if not isinstance(v, str) or not _HEX_RE.match(v):
                raise ValueError(
                    f"Glossary at {path}: 'applied_meta_hashes[{k!r}]' must be a hex string, "
                    f"got {v!r}"
                )


def _validate_v1_shape(terms, data, path):
    """Pre-upgrade validation for v1 inputs — catches bad source/target/etc.
    before defaults paper over them."""
    for i, t in enumerate(terms):
        if not isinstance(t, dict):
            raise ValueError(f"Glossary term #{i} in {path} must be an object")
        for required in ('source', 'target'):
            if required not in t:
                raise ValueError(
                    f"Glossary term #{i} in {path} missing required field '{required}'"
                )
            if not isinstance(t[required], str):
                raise ValueError(
                    f"Glossary term #{i} in {path}: field '{required}' must be a string, "
                    f"got {type(t[required]).__name__}"
                )
        if 'category' in t and not isinstance(t['category'], str):
            raise ValueError(
                f"Glossary term #{i} in {path}: field 'category' must be a string, "
                f"got {type(t['category']).__name__}"
            )
        if 'frequency' in t:
            if isinstance(t['frequency'], bool) or not isinstance(t['frequency'], int):
                raise ValueError(
                    f"Glossary term #{i} in {path}: field 'frequency' must be an integer, "
                    f"got {type(t['frequency']).__name__}"
                )
    if 'high_frequency_top_n' in data:
        top_n_val = data['high_frequency_top_n']
        if isinstance(top_n_val, bool) or not isinstance(top_n_val, int):
            raise ValueError(
                f"Glossary at {path}: 'high_frequency_top_n' must be an integer, "
                f"got {type(top_n_val).__name__}"
            )


def load_glossary(path):
    """Load and validate a glossary file. v1 files are auto-upgraded to v2
    on disk (atomic write-back) and a one-line stderr notice is emitted.
    Raises actionable errors on bad input."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Glossary not found: {path}")

    with open(path, 'r', encoding='utf-8') as f:
        try:
            data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Glossary at {path} is not valid JSON: {e}") from e

    if not isinstance(data, dict):
        raise ValueError(f"Glossary at {path} must be a JSON object, got {type(data).__name__}")

    version = data.get('version')
    if version not in (1, 2):
        raise ValueError(
            f"Glossary schema version mismatch in {path}: "
            f"expected 1 or 2, got {version!r}. "
            f"Delete the file to rebuild, or migrate it by hand."
        )

    terms = data.get('terms')
    if not isinstance(terms, list):
        raise ValueError(f"Glossary at {path} must have a 'terms' array")

    if version == 1:
        _validate_v1_shape(terms, data, path)

        # v1 legitimately allows two terms sharing a source (differentiated by
        # category). v2 forbids it because the term table can only list one
        # translation per surface form. Reject the upgrade with disambiguation
        # guidance BEFORE writing anything to disk.
        src_groups = {}
        for idx, t in enumerate(terms):
            src_groups.setdefault(t['source'], []).append(idx)
        for src, idxs in src_groups.items():
            if len(idxs) > 1:
                cats = [terms[i].get('category', '') for i in idxs]
                raise ValueError(
                    f"v1→v2 upgrade aborted for {path}: {len(idxs)} terms share source "
                    f"{src!r} (categories: {cats}). v2 forbids polysemous surface forms because "
                    f"the term table can only list one translation per word. Disambiguate by "
                    f"hand (e.g., change one source to {src!r} + a qualifier such as "
                    f"'{src} (Inc.)') and re-load. The file on disk has NOT been modified."
                )

        # Apply defaults, then run strict v2 validation. If v2 validation fails
        # here, the file is NOT rewritten — the user gets the original v1 back.
        data['version'] = GLOSSARY_SCHEMA_VERSION
        for term in terms:
            _v2_term_defaults(term)
        data.setdefault('applied_meta_hashes', {})

        for i, t in enumerate(terms):
            _validate_term_strict(t, i, path)
        _validate_cross_term_invariants(data, path)

        save_glossary(path, data)
        sys.stderr.write(f"Upgraded glossary.json at {path} from v1 to v2.\n")
    else:
        for i, t in enumerate(terms):
            _validate_term_strict(t, i, path)
        _validate_cross_term_invariants(data, path)

    return data


def save_glossary(path, glossary):
    """Atomically write the glossary as v2. Re-asserts the v2 invariants
    (per-term shape, surface-form uniqueness, etc.) before writing."""
    glossary['version'] = GLOSSARY_SCHEMA_VERSION
    glossary.setdefault('applied_meta_hashes', {})
    for term in glossary.get('terms', []):
        _v2_term_defaults(term)

    for i, t in enumerate(glossary.get('terms', [])):
        _validate_term_strict(t, i, path)
    _validate_cross_term_invariants(glossary, path)

    dirname = os.path.dirname(os.path.abspath(path)) or '.'
    fd, tmp_path = tempfile.mkstemp(dir=dirname, prefix='.glossary-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(glossary, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _contains_cyrillic(s):
    return any(0x0400 <= ord(c) <= 0x04FF for c in s)


def _is_short_all_caps(s):
    return bool(s) and len(s) <= 5 and s.isupper() and s != s.lower()


def _cyrillic_token_pattern(token, keep_initial_case=False):
    if _is_short_all_caps(token):
        return re.escape(token)
    if len(token) >= 5 and token[-1].lower() in 'аяоеиыуюйь':
        stem = token[:-1]
    else:
        stem = token
    if len(stem) >= 4 and _contains_cyrillic(stem):
        pattern = rf'{re.escape(stem)}\w{{0,3}}'
    else:
        pattern = re.escape(token)
    if keep_initial_case and token[:1].isupper():
        # The surrounding regex is IGNORECASE (so 'КОСТЯНА' in a heading still
        # matches); pin only the first letter so 'Костян' cannot match the
        # common adjective 'костяной'.
        head = re.escape(token[0])
        pattern = f'(?-i:{head}){pattern[len(head):]}'
    return pattern


# Categories whose single-word Cyrillic sources are treated as capitalized
# proper names: the text form must keep the capital first letter. Russian
# names are often ordinary words or stems of them (Костян/костяной,
# Света/свет, Второй/второй, Хрень/хрен); 'term' entries such as skill names
# are routinely written in lowercase, so they keep fully case-insensitive
# matching, as do multi-word surfaces (already specific enough).
PROPER_NOUN_CATEGORIES = ('character', 'person', 'place', 'organization')


def _keeps_initial_case(surface, category):
    surface = str(surface or '').strip()
    return (
        category in PROPER_NOUN_CATEGORIES
        and _contains_cyrillic(surface)
        and len(surface.split()) == 1
        and surface[:1].isupper()
        and not _is_short_all_caps(surface)
    )


def _surface_match_key(s):
    """Return a normalized key representing how the matcher sees `s`.

    Two surface strings with the same `_surface_match_key` match identical text
    spans (e.g., case variants or Cyrillic singular/plural/inflected forms that
    reduce to the same stem pattern).
    """
    s = str(s or '').strip()
    if not s:
        return ('empty', '')
    if _contains_cjk(s):
        return ('cjk', s)
    if _is_short_all_caps(s):
        return ('acr', s)
    if _contains_cyrillic(s):
        tokens = s.split()
        return ('cyr', tuple(_cyrillic_token_pattern(tok).casefold() for tok in tokens))
    return ('lat', s.casefold())


def _count_in_text(source, text, keep_initial_case=False):
    """Count occurrences of source in text. CJK uses substring; non-CJK uses
    boundary-aware regex (with Cyrillic inflection tolerance for stems >= 4 chars)
    so 'C++' and '.NET' work, 'cat' doesn't match 'category', 'Ино' doesn't match
    'Иногда', 'ОН' doesn't match lowercase 'он', and 'Сакура' matches 'Сакуру'/'Сакуре'.

    With keep_initial_case (see _keeps_initial_case), a capitalized Cyrillic
    token only matches text that is also capitalized: 'Костян' matches
    'Костяна' and 'КОСТЯНА' but not 'костяной'."""
    if not source:
        return 0
    if _contains_cjk(source):
        if len(source) <= 1:
            return 0
        return text.count(source)
    if _is_short_all_caps(source):
        escaped = re.escape(source)
        pattern = rf'(?<!\w){escaped}(?!\w)'
        return len(re.findall(pattern, text))
    if _contains_cyrillic(source):
        tokens = source.split()
        if not tokens:
            return 0
        body = r'\s+'.join(
            _cyrillic_token_pattern(tok, keep_initial_case) for tok in tokens
        )
        pattern = rf'(?<!\w){body}(?!\w)'
        return len(re.findall(pattern, text, flags=re.IGNORECASE))
    escaped = re.escape(source)
    pattern = rf'(?<!\w){escaped}(?!\w)'
    return len(re.findall(pattern, text))


def _appears_in_text(source, text, keep_initial_case=False):
    """Boundary-aware presence check. Single-CJK-char sources return False
    (would over-match)."""
    return _count_in_text(source, text, keep_initial_case) > 0


def _term_appears_in_text(term, text):
    """True if the term's source OR any alias appears in text. Each surface
    form is checked via the same boundary-aware matcher."""
    category = term.get('category', '')
    for surface in [term.get('source', '')] + list(term.get('aliases', [])):
        if _appears_in_text(surface, text, _keeps_initial_case(surface, category)):
            return True
    return False


def count_frequencies(glossary_path, chunks_dir):
    """Scan all source chunks and write per-term frequency back into the glossary.

    Frequency = sum of source-occurrences plus every alias-occurrence. Source
    chunk discovery excludes `output_chunk*.md` files so re-runs don't
    double-count translated text.
    """
    glossary = load_glossary(glossary_path)
    chunks_dir_path = Path(chunks_dir)

    chunk_paths = sorted(
        p for p in chunks_dir_path.glob('chunk*.md')
        if not p.name.startswith('output_')
    )

    if not chunk_paths:
        print(f"Warning: no chunk*.md files found under {chunks_dir}", file=sys.stderr)

    all_text_parts = []
    for p in chunk_paths:
        try:
            all_text_parts.append(p.read_text(encoding='utf-8'))
        except OSError as e:
            print(f"Warning: could not read {p}: {e}", file=sys.stderr)
    all_text = '\n'.join(all_text_parts)

    for term in glossary['terms']:
        category = term.get('category', '')
        # One representative surface per match key. If any surface sharing a
        # key matches case-insensitively (e.g. an explicit lowercase alias
        # 'хомяк' next to source 'Хомяк'), it covers the case-pinned one.
        by_key = {}
        for surface in [term.get('source', '')] + list(term.get('aliases', [])):
            if not surface:
                continue
            if _contains_cjk(surface) and len(surface) <= 1:
                print(
                    f"Warning: skipping frequency count for single-character CJK surface "
                    f"{surface!r} in term id={term.get('id')!r} (would over-match as substring)",
                    file=sys.stderr,
                )
                continue
            mkey = _surface_match_key(surface)
            keep_case = _keeps_initial_case(surface, category)
            if mkey not in by_key or (by_key[mkey][1] and not keep_case):
                by_key[mkey] = (surface, keep_case)
        term['frequency'] = sum(
            _count_in_text(surface, all_text, keep_case)
            for surface, keep_case in by_key.values()
        )

    save_glossary(glossary_path, glossary)


def chunk_id_from_name(name):
    """'chunk0001.md', 'path/to/chunk0001.md' or 'chunk0001' -> 'chunk0001'."""
    base = os.path.basename(str(name).strip())
    return base[:-3] if base.endswith('.md') else base


def _normalize_chunk_ids(values):
    """Keep well-formed chunk ids (chunkNNNN), normalized and de-duplicated."""
    out = set()
    for v in values or []:
        if not isinstance(v, str):
            continue
        cid = chunk_id_from_name(v)
        if re.fullmatch(r'chunk\d+', cid):
            out.add(cid)
    return sorted(out)


def remap_chunk_ids(path, mapping):
    """Rewrite the `chunks` list of every term in a glossary.json or
    glossary_batch_*.json file after the book was re-split.

    `mapping` maps an old chunk id to the new chunk ids that cover its text.
    Ids missing from the mapping are dropped. The file is rewritten in place.
    """
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    for term in data.get('terms', []) if isinstance(data, dict) else []:
        if not isinstance(term, dict):
            continue
        remapped = set()
        for old_id in _normalize_chunk_ids(term.get('chunks')):
            remapped.update(mapping.get(old_id, []))
        term['chunks'] = sorted(remapped)
    dirname = os.path.dirname(os.path.abspath(path)) or '.'
    fd, tmp_path = tempfile.mkstemp(dir=dirname, prefix='.glossary-', suffix='.tmp')
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write('\n')
    os.replace(tmp_path, path)


def _term_seen_in_chunk(term, chunk_id):
    """True if extraction recorded this term in chunk_id. Covers forms the
    text matcher cannot find (stem changes such as Заяц -> Зайца, derived
    forms such as Заячий)."""
    return bool(chunk_id) and chunk_id in (term.get('chunks') or [])


def select_terms_for_chunk(glossary, chunk_text, top_n=None, max_terms=DEFAULT_MAX_TERMS,
                           chunk_id=None):
    """Return terms relevant to a single chunk: union of (terms whose source
    or any alias appears in chunk_text, or that extraction recorded in
    chunk_id) and (top-N most-frequent terms across the whole book).

    Local hits are protected — if the union exceeds max_terms, local hits keep
    their slots and global top-N is what gets truncated.
    """
    if top_n is None:
        top_n = glossary.get('high_frequency_top_n', DEFAULT_TOP_N)

    terms = glossary.get('terms', [])
    if not terms:
        return []

    sort_key = lambda t: (-t.get('frequency', 0), t.get('source', ''))

    if chunk_id:
        chunk_id = chunk_id_from_name(chunk_id)
    local_terms = [
        t for t in terms
        if t.get('source') and (
            _term_appears_in_text(t, chunk_text) or _term_seen_in_chunk(t, chunk_id)
        )
    ]
    local_terms.sort(key=sort_key)

    local_ids = {t.get('id', t.get('source')) for t in local_terms}
    top_pool = sorted(
        (t for t in terms if t.get('id', t.get('source')) not in local_ids),
        key=sort_key,
    )
    top_terms = top_pool[:max(0, top_n)]

    if max_terms <= 0:
        return []
    if len(local_terms) >= max_terms:
        return local_terms[:max_terms]
    remaining = max_terms - len(local_terms)
    return local_terms + top_terms[:remaining]


def format_terms_for_prompt(terms):
    """Render a 4-col markdown table: Source | Aliases | Target | Gender.

    Empty input yields empty string so the caller can omit the rule line
    entirely. The Aliases column is empty for terms without aliases, and the
    Gender column is empty when gender is unknown. Pipes in any field escape
    to \\|.
    """
    if not terms:
        return ''
    rows = ['| Source | Aliases | Target | Gender |', '|--------|---------|--------|--------|']
    for t in terms:
        source = t.get('source', '').replace('|', '\\|')
        aliases = t.get('aliases', []) or []
        alias_str = ', '.join(a.replace('|', '\\|') for a in aliases)
        target = t.get('target', '').replace('|', '\\|')
        gender = t.get('gender') or 'unknown'
        gender_str = '' if gender == 'unknown' else gender
        rows.append(f"| {source} | {alias_str} | {target} | {gender_str} |")
    return '\n'.join(rows)


def merge_batches(temp_dir, top_n=0):
    """Merge <temp_dir>/glossary_batch_*.json files into <temp_dir>/glossary.json,
    enforce v2 uniqueness invariants, count frequencies across chunks, and return
    a summary dict including any conflicts resolved by majority vote."""
    temp_path = Path(temp_dir)
    batch_paths = sorted(temp_path.glob('glossary_batch_*.json'))
    if not batch_paths:
        raise FileNotFoundError(
            f"No glossary_batch_*.json files found in {temp_dir}"
        )

    raw_by_source = {}  # source -> list of (batch_name, item_dict)
    malformed_batches = []

    for bpath in batch_paths:
        bname = bpath.name
        try:
            data = json.loads(bpath.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as e:
            sys.stderr.write(f"Warning: skipping malformed batch {bpath}: {e}\n")
            malformed_batches.append(bname)
            continue

        if isinstance(data, dict):
            items = data.get('terms', [])
        elif isinstance(data, list):
            items = data
        else:
            sys.stderr.write(f"Warning: skipping batch {bpath} (expected object or list)\n")
            malformed_batches.append(bname)
            continue

        if not isinstance(items, list):
            sys.stderr.write(f"Warning: skipping batch {bpath} ('terms' must be a list)\n")
            malformed_batches.append(bname)
            continue

        for item in items:
            if not isinstance(item, dict):
                continue
            src = str(item.get('source', '')).strip()
            tgt = str(item.get('target', '')).strip()
            if not src or not tgt:
                continue
            raw_by_source.setdefault(src, []).append((bname, item))

    conflicts = []

    # Collapse source strings that are case-insensitive duplicates
    # (e.g. "Нематериальность"/"нематериальность") or singular/plural variants
    # sharing the same _surface_match_key (e.g. "Ромашка"/"Ромашки"), without
    # merging distinct indeclinable proper names like "Минори" and "Минору".
    def _can_collapse_sources(s1, s2):
        if s1.casefold() == s2.casefold():
            return True
        if _surface_match_key(s1) != _surface_match_key(s2):
            return False
        w1, w2 = s1.split(), s2.split()
        if len(w1) != len(w2):
            return False
        for t1, t2 in zip(w1, w2):
            if t1.casefold() == t2.casefold():
                continue
            # Only treat as inflection/plural variant if one ends in a standard
            # nominative singular ending (consonant or -а/-я/-о/-е/-й/-ь) and the
            # other ends in a plural/case suffix (-ы/-и/-а/-я/-у/-е), not two
            # distinct foreign vowel endings like -и vs -у.
            c1, c2 = t1[-1].lower(), t2[-1].lower()
            if {c1, c2} <= set('иуоэ'):
                return False
        return True

    by_match_key = {}
    for src, entries in list(raw_by_source.items()):
        mkey = _surface_match_key(src)
        by_match_key.setdefault(mkey, []).append((src, entries))

    def _source_preference_key(src_str, count, idx):
        # Higher count wins; on ties, prefer singular/citation endings over plural/oblique,
        # capitalized first character over all-lowercase, and earlier appearance.
        last_ch = src_str[-1].lower() if src_str else ''
        looks_plural_or_oblique = 1 if (len(src_str) >= 5 and last_ch in 'иыуею') else 0
        starts_upper = 1 if (src_str and src_str[0].isupper()) else 0
        return (count, -looks_plural_or_oblique, starts_upper, -idx)

    for mkey, group in by_match_key.items():
        if len(group) <= 1:
            continue
        best_src = max(
            range(len(group)),
            key=lambda i: _source_preference_key(group[i][0], len(group[i][1]), i),
        )
        canonical_src = group[best_src][0]
        for idx, (variant_src, entries) in enumerate(group):
            if idx == best_src or not _can_collapse_sources(canonical_src, variant_src):
                continue
            for bname, item in raw_by_source.pop(variant_src, []):
                merged_item = dict(item)
                merged_item['source'] = canonical_src
                raw_by_source[canonical_src].append((bname, merged_item))

    # Merge same-target alias-as-source variants into the primary source group
    # (e.g. if Batch 1 has source="Наруто", aliases=["Узумаки Наруто"], target="Naruto"
    # and Batch 2 has source="Узумаки Наруто", target="Naruto").
    alias_to_primary = {}
    for src, entries in list(raw_by_source.items()):
        for _, item in entries:
            for a in item.get('aliases', []) or []:
                if isinstance(a, str):
                    a_clean = a.strip()
                    if a_clean and _surface_match_key(a_clean) != _surface_match_key(src):
                        alias_to_primary.setdefault(a_clean, set()).add(src)

    for candidate_alias, parent_sources in list(alias_to_primary.items()):
        if candidate_alias not in raw_by_source or len(parent_sources) != 1:
            continue
        parent_src = next(iter(parent_sources))
        if parent_src not in raw_by_source or parent_src == candidate_alias:
            continue
        parent_targets = {str(it.get('target', '')).strip() for _, it in raw_by_source[parent_src]}
        cand_targets = {str(it.get('target', '')).strip() for _, it in raw_by_source[candidate_alias]}
        if parent_targets == cand_targets and len(raw_by_source[parent_src]) >= len(raw_by_source[candidate_alias]):
            for bname, item in raw_by_source.pop(candidate_alias):
                merged_item = dict(item)
                existing_aliases = list(merged_item.get('aliases', []) or [])
                if candidate_alias not in existing_aliases:
                    existing_aliases.append(candidate_alias)
                merged_item['source'] = parent_src
                merged_item['aliases'] = existing_aliases
                raw_by_source[parent_src].append((bname, merged_item))

    def _pick_most_common(values, default='', weights=None):
        if not values:
            return default
        counts = {}
        first_idx = {}
        for idx, v in enumerate(values):
            w = weights[idx] if weights and idx < len(weights) else 1
            counts[v] = counts.get(v, 0) + w
            first_idx.setdefault(v, idx)
        return max(counts.keys(), key=lambda v: (counts[v], -first_idx[v]))

    conf_weights = {'high': 3, 'medium': 2, 'low': 1}
    preliminary_terms = []
    claimed_sources = set(raw_by_source.keys())
    claimed_source_keys = {_surface_match_key(s): s for s in claimed_sources}

    for src in sorted(raw_by_source.keys()):
        entries = raw_by_source[src]
        src_mkey = _surface_match_key(src)
        batch_refs = sorted({bname for bname, _ in entries})
        targets = []
        target_weights = []
        for _, it in entries:
            t_val = str(it.get('target', '')).strip()
            if t_val:
                targets.append(t_val)
                c_val = str(it.get('confidence', 'medium') or 'medium').strip().lower()
                target_weights.append(conf_weights.get(c_val, 2))
        chosen_target = _pick_most_common(targets, weights=target_weights)
        distinct_targets = []
        for t in targets:
            if t not in distinct_targets:
                distinct_targets.append(t)

        notes_parts = []
        for _, it in entries:
            n = str(it.get('notes', '') or '').strip()
            if n and n not in notes_parts:
                notes_parts.append(n)

        if len(distinct_targets) > 1:
            conflicts.append({
                'kind': 'target_conflict',
                'source': src,
                'chosen_target': chosen_target,
                'competing_targets': distinct_targets,
            })
            notes_parts.append(f"Competing target proposals: {', '.join(distinct_targets)}")

        categories = [
            str(it.get('category', '') or '').strip()
            for _, it in entries
            if str(it.get('category', '') or '').strip()
        ]
        chosen_category = _pick_most_common(categories, default='')

        genders = []
        for _, it in entries:
            g = str(it.get('gender', '') or '').strip().lower()
            if g in VALID_GENDERS and g != 'unknown':
                genders.append(g)
        chosen_gender = _pick_most_common(genders, default='unknown')

        alias_counts = {}
        alias_by_mkey = {}
        for _, it in entries:
            for a in it.get('aliases', []) or []:
                if not isinstance(a, str):
                    continue
                a_clean = a.strip()
                if not a_clean or a_clean == src:
                    continue
                a_mkey = _surface_match_key(a_clean)
                if a_mkey == src_mkey:
                    # Drop aliases that are purely case/inflection variants of source
                    continue
                canonical_a = alias_by_mkey.setdefault(a_mkey, a_clean)
                alias_counts[canonical_a] = alias_counts.get(canonical_a, 0) + 1

        chunk_ids = _normalize_chunk_ids(
            cid for _, it in entries for cid in (it.get('chunks', []) or [])
        )

        for _, it in entries:
            for r in it.get('evidence_refs', []) or []:
                if isinstance(r, str) and r.strip() and r.strip() not in batch_refs:
                    batch_refs.append(r.strip())

        n_batches = len(batch_refs)
        if n_batches >= 3:
            confidence = 'high'
        elif n_batches == 2:
            confidence = 'medium'
        else:
            confidence = 'low'

        preliminary_terms.append({
            'id': src,
            'source': src,
            'target': chosen_target,
            'category': chosen_category,
            'aliases': list(alias_counts.keys()),
            '_alias_counts': alias_counts,
            'gender': chosen_gender,
            'confidence': confidence,
            'frequency': 0,
            'evidence_refs': batch_refs,
            'chunks': chunk_ids,
            'notes': '; '.join(notes_parts),
        })

    # Enforce global surface-form uniqueness across all sources and aliases
    alias_owners = {}  # alias_mkey -> list of (count, src, alias_str, term_dict)
    for term in preliminary_terms:
        kept_aliases = []
        for a in term['aliases']:
            a_mkey = _surface_match_key(a)
            if a in claimed_sources or a_mkey in claimed_source_keys:
                existing_src = a if a in claimed_sources else claimed_source_keys[a_mkey]
                conflicts.append({
                    'kind': 'alias_collides_with_source',
                    'alias': a,
                    'dropped_from': term['source'],
                    'existing_source': existing_src,
                })
                continue
            kept_aliases.append(a)
            alias_owners.setdefault(a_mkey, []).append(
                (term['_alias_counts'].get(a, 1), term['source'], a, term)
            )
        term['aliases'] = kept_aliases

    for a_mkey, owners in alias_owners.items():
        if len(owners) <= 1:
            continue
        owners.sort(key=lambda item: (-item[0], item[1]))
        winner_src = owners[0][1]
        for _, loser_src, loser_alias, loser_term in owners[1:]:
            loser_term['aliases'] = [a for a in loser_term['aliases'] if a != loser_alias]
            conflicts.append({
                'kind': 'shared_alias_collision',
                'alias': loser_alias,
                'kept_on': winner_src,
                'dropped_from': loser_src,
            })

    for term in preliminary_terms:
        term.pop('_alias_counts', None)

    glossary_path = os.path.join(temp_dir, 'glossary.json')
    glossary_data = {
        'version': GLOSSARY_SCHEMA_VERSION,
        'terms': preliminary_terms,
        'high_frequency_top_n': top_n,
        'applied_meta_hashes': {},
    }
    save_glossary(glossary_path, glossary_data)
    count_frequencies(glossary_path, temp_dir)

    # Promote confidence based on book-wide frequency if higher than batch count
    updated = load_glossary(glossary_path)
    for term in updated['terms']:
        freq = term.get('frequency', 0)
        if freq >= 10:
            term['confidence'] = 'high'
        elif freq >= 3 and term.get('confidence') == 'low':
            term['confidence'] = 'medium'
    save_glossary(glossary_path, updated)

    # Kept on disk so `review` can list disputed entries without re-merging.
    with open(os.path.join(temp_dir, CONFLICTS_FILE), 'w', encoding='utf-8') as f:
        json.dump(conflicts, f, ensure_ascii=False, indent=2)
        f.write('\n')

    # Batch files are kept: they are the raw extraction evidence, needed to
    # audit what each batch did or did not extract, and to re-merge.

    return {
        'batches_merged': len(batch_paths) - len(malformed_batches),
        'malformed_batches': malformed_batches,
        'total_terms': len(updated['terms']),
        'conflicts': conflicts,
    }


def _cell(value, limit=None):
    text = ' '.join(str(value or '').split()).replace('|', '\\|')
    if limit and len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text


def write_review(temp_dir):
    """Write <temp_dir>/glossary_review.md, a compact view of glossary.json for
    review: entries that need a decision first, then rare terms, then every
    term by frequency. Returns a summary dict."""
    glossary = load_glossary(os.path.join(temp_dir, 'glossary.json'))
    terms = sorted(glossary['terms'], key=lambda t: (-t.get('frequency', 0), t.get('source', '')))

    disputed = {}
    conflicts_path = os.path.join(temp_dir, CONFLICTS_FILE)
    if os.path.exists(conflicts_path):
        try:
            with open(conflicts_path, 'r', encoding='utf-8') as f:
                for conflict in json.load(f):
                    if conflict.get('kind') == 'target_conflict':
                        disputed[conflict.get('source')] = conflict.get('competing_targets', [])
        except (OSError, ValueError):
            pass

    attention = []
    for term in terms:
        reasons = []
        if term.get('confidence') == 'low':
            reasons.append('low confidence')
        if term.get('source') in disputed:
            others = [t for t in disputed[term['source']] if t != term.get('target')]
            reasons.append('batches disagreed' + (': also ' + ', '.join(others) if others else ''))
        if reasons:
            attention.append((term, '; '.join(reasons)))
    attention_ids = {id(term) for term, _ in attention}
    rare = [
        t for t in terms
        if t.get('frequency', 0) <= RARE_TERM_MAX_FREQUENCY and id(t) not in attention_ids
    ]

    lines = [
        f"# Glossary review: {len(terms)} terms",
        "",
        "Generated from `glossary.json` by `glossary.py review`. Changes made here are ignored:",
        "edit `glossary.json`, or use `glossary.py set`, `add` and `drop`.",
        "",
        f"## Needs a decision ({len(attention)})",
        "",
    ]
    if attention:
        lines += ["| Source | Target | Why | Freq | Note |", "|---|---|---|---|---|"]
        for term, why in attention:
            lines.append(
                f"| {_cell(term['source'])} | {_cell(term['target'])} | {_cell(why)} "
                f"| {term.get('frequency', 0)} | {_cell(term.get('notes'), 160)} |"
            )
    else:
        lines.append("None.")
    lines += [
        "",
        f"## Rare terms ({len(rare)})",
        "",
        f"These occur at most {RARE_TERM_MAX_FREQUENCY} times, so they cannot drift much. Keep one only if",
        "its target is a deliberate choice the translator would not make unprompted.",
        "",
    ]
    if rare:
        lines += ["| Source | Target | Freq | Note |", "|---|---|---|---|"]
        for term in rare:
            lines.append(
                f"| {_cell(term['source'])} | {_cell(term['target'])} "
                f"| {term.get('frequency', 0)} | {_cell(term.get('notes'), 100)} |"
            )
    else:
        lines.append("None.")
    lines += [
        "",
        "## All terms by frequency",
        "",
        "| Source | Target | Category | Gender | Freq | Aliases |",
        "|---|---|---|---|---|---|",
    ]
    for term in terms:
        gender = term.get('gender') or 'unknown'
        lines.append(
            f"| {_cell(term['source'])} | {_cell(term['target'])} | {_cell(term.get('category'))} "
            f"| {'' if gender == 'unknown' else gender} | {term.get('frequency', 0)} "
            f"| {_cell(', '.join(term.get('aliases') or []))} |"
        )

    review_path = os.path.join(temp_dir, REVIEW_FILE)
    with open(review_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return {
        'review_file': review_path,
        'total_terms': len(terms),
        'needs_decision': len(attention),
        'rare_terms': len(rare),
    }


def _find_term(glossary, source):
    for term in glossary['terms']:
        if source in (term.get('source'), term.get('id')):
            return term
    raise ValueError(f"No glossary term with source {source!r}")


def _save_edited(temp_dir, glossary):
    """Validate and save an edited glossary, refresh frequencies, and refresh
    the review file when one exists."""
    glossary_path = os.path.join(temp_dir, 'glossary.json')
    save_glossary(glossary_path, glossary)
    count_frequencies(glossary_path, temp_dir)
    if os.path.exists(os.path.join(temp_dir, REVIEW_FILE)):
        write_review(temp_dir)


def set_term(temp_dir, source, target=None, category=None, gender=None, confidence=None,
             notes=None, add_aliases=(), remove_aliases=()):
    """Change fields of one term. Returns the updated term."""
    glossary = load_glossary(os.path.join(temp_dir, 'glossary.json'))
    term = _find_term(glossary, source)
    for field, value in (('target', target), ('category', category), ('gender', gender),
                         ('confidence', confidence), ('notes', notes)):
        if value is not None:
            term[field] = value
    aliases = [a for a in term.get('aliases') or [] if a not in set(remove_aliases)]
    aliases += [a for a in add_aliases if a not in aliases]
    term['aliases'] = aliases
    _save_edited(temp_dir, glossary)
    return _find_term(load_glossary(os.path.join(temp_dir, 'glossary.json')), source)


def add_term(temp_dir, source, target, category='term', gender='unknown', notes='', aliases=()):
    """Add a new term. Returns the stored term."""
    glossary = load_glossary(os.path.join(temp_dir, 'glossary.json'))
    glossary['terms'].append({
        'id': source, 'source': source, 'target': target, 'category': category,
        'gender': gender, 'confidence': 'high', 'aliases': list(aliases), 'notes': notes,
    })
    _save_edited(temp_dir, glossary)
    return _find_term(load_glossary(os.path.join(temp_dir, 'glossary.json')), source)


def drop_terms(temp_dir, sources):
    """Remove terms by source. Returns the sources removed."""
    glossary = load_glossary(os.path.join(temp_dir, 'glossary.json'))
    doomed = [_find_term(glossary, source) for source in sources]
    glossary['terms'] = [t for t in glossary['terms'] if not any(t is d for d in doomed)]
    _save_edited(temp_dir, glossary)
    return [t['source'] for t in doomed]


def main():
    parser = argparse.ArgumentParser(description="Glossary management for book-translate")
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_merge = sub.add_parser(
        'merge-batches',
        help="Merge glossary_batch_*.json files into glossary.json and count frequencies",
    )
    p_merge.add_argument('temp_dir', help="Path to <book>_temp/ directory")
    p_merge.add_argument('--top-n', type=int, default=0,
                         help="high_frequency_top_n value (default: 0, local chunk matches only)")

    p_count = sub.add_parser('count-frequencies', help="Update frequencies in glossary.json")
    p_count.add_argument('temp_dir', help="Path to <book>_temp/ directory")

    p_print = sub.add_parser('print-terms-for-chunk', help="Print markdown table of terms for a chunk")
    p_print.add_argument('temp_dir')
    p_print.add_argument('chunk_filename', help="e.g. chunk0001.md")
    p_print.add_argument('--top-n', type=int, default=None,
                         help="Override high_frequency_top_n from glossary.json")
    p_print.add_argument('--max-terms', type=int, default=DEFAULT_MAX_TERMS,
                         help=f"Cap on terms in the table (default: {DEFAULT_MAX_TERMS})")

    p_hash = sub.add_parser('compute-hash', help="Print glossary_hash to stdout")
    p_hash.add_argument('temp_dir')

    p_review = sub.add_parser('review', help=f"Write {REVIEW_FILE}, a compact view for review")
    p_review.add_argument('temp_dir')

    p_set = sub.add_parser('set', help="Change fields of one term")
    p_set.add_argument('temp_dir')
    p_set.add_argument('source', help="The term's source form")
    p_set.add_argument('--target')
    p_set.add_argument('--category')
    p_set.add_argument('--gender', choices=VALID_GENDERS)
    p_set.add_argument('--confidence', choices=VALID_CONFIDENCES)
    p_set.add_argument('--notes')
    p_set.add_argument('--add-alias', action='append', default=[])
    p_set.add_argument('--remove-alias', action='append', default=[])

    p_add = sub.add_parser('add', help="Add a new term")
    p_add.add_argument('temp_dir')
    p_add.add_argument('source')
    p_add.add_argument('target')
    p_add.add_argument('--category', default='term')
    p_add.add_argument('--gender', choices=VALID_GENDERS, default='unknown')
    p_add.add_argument('--notes', default='')
    p_add.add_argument('--alias', action='append', default=[])

    p_drop = sub.add_parser('drop', help="Remove terms by source")
    p_drop.add_argument('temp_dir')
    p_drop.add_argument('sources', nargs='+')

    args = parser.parse_args()
    glossary_path = os.path.join(args.temp_dir, 'glossary.json')

    try:
        if args.cmd == 'review':
            print(json.dumps(write_review(args.temp_dir), ensure_ascii=False, indent=2))
            return
        if args.cmd == 'set':
            term = set_term(
                args.temp_dir, args.source, target=args.target, category=args.category,
                gender=args.gender, confidence=args.confidence, notes=args.notes,
                add_aliases=args.add_alias, remove_aliases=args.remove_alias,
            )
            print(json.dumps(term, ensure_ascii=False, indent=2))
            return
        if args.cmd == 'add':
            term = add_term(
                args.temp_dir, args.source, args.target, category=args.category,
                gender=args.gender, notes=args.notes, aliases=args.alias,
            )
            print(json.dumps(term, ensure_ascii=False, indent=2))
            return
        if args.cmd == 'drop':
            print(json.dumps({'dropped': drop_terms(args.temp_dir, args.sources)},
                             ensure_ascii=False, indent=2))
            return
    except (ValueError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if args.cmd == 'merge-batches':
        summary = merge_batches(args.temp_dir, top_n=args.top_n)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    elif args.cmd == 'count-frequencies':
        count_frequencies(glossary_path, args.temp_dir)
    elif args.cmd == 'print-terms-for-chunk':
        glossary = load_glossary(glossary_path)
        chunk_path = os.path.join(args.temp_dir, args.chunk_filename)
        with open(chunk_path, 'r', encoding='utf-8') as f:
            chunk_text = f.read()
        terms = select_terms_for_chunk(
            glossary, chunk_text, top_n=args.top_n, max_terms=args.max_terms,
            chunk_id=args.chunk_filename,
        )
        table = format_terms_for_prompt(terms)
        if table:
            print(table)
    elif args.cmd == 'compute-hash':
        glossary = load_glossary(glossary_path)
        print(glossary_hash(glossary))


if __name__ == '__main__':
    main()
