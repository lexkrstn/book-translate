#!/usr/bin/env python3
"""
qa.py - Deterministic checks on translated chunks.

A translated chunk that exists and is non-empty can still be wrong in ways a
script can see: paragraphs left out, text left in the source language, a
"Here is the translation" preamble, a dropped image or footnote, a glossary
term rendered some other way. This script compares each output_chunk*.md with
its chunk*.md and reports what it finds, so a bad chunk goes back to a
translator instead of into the book.

Issues are `fail` (send the chunk back for repair) or `warn` (worth a look,
not worth a retry). The checks are heuristics: a chunk that still fails after
one repair attempt is reported to the user, not retried forever.
"""

import argparse
import json
import os
import re
import statistics
import sys

import glossary as glossary_mod
import tidy as tidy_mod
from convert import text_size
from manifest import load_manifest, read_output_text
from merge_and_build import _scan_footnote_labels, _scan_image_refs


# Chunks smaller than this are too short for length ratios to mean anything
# (a title page, a one-line epigraph).
MIN_SIZE_FOR_RATIO = 1500
# Output/source size ratio, in text_size units, that no language pair should
# leave. Used until enough chunks exist to compare against the book's median.
ABSOLUTE_RATIO_BOUNDS = (0.4, 2.5)
MIN_SAMPLES_FOR_MEDIAN = 8
# Allowed deviation from the book's median ratio.
MEDIAN_RATIO_BOUNDS = (0.7, 1.5)

SCRIPT_RANGES = {
    'latin': ((0x41, 0x5A), (0x61, 0x7A), (0xC0, 0x24F)),
    'cyrillic': ((0x400, 0x52F),),
    'greek': ((0x370, 0x3FF),),
    'han': ((0x3400, 0x4DBF), (0x4E00, 0x9FFF)),
    'kana': ((0x3040, 0x30FF),),
    'hangul': ((0xAC00, 0xD7AF), (0x1100, 0x11FF)),
    'arabic': ((0x600, 0x6FF),),
    'hebrew': ((0x590, 0x5FF),),
    'thai': ((0xE00, 0xE7F),),
    'devanagari': ((0x900, 0x97F),),
}
# Scripts written without spaces: a short run is already a whole sentence.
DENSE_SCRIPTS = ('han', 'kana', 'hangul', 'thai')

# Scripts a translation into each language is expected to be written in.
# Languages not listed are assumed to use the Latin script.
TARGET_SCRIPTS = {
    'ru': {'cyrillic'}, 'uk': {'cyrillic'}, 'be': {'cyrillic'}, 'bg': {'cyrillic'},
    'sr': {'cyrillic', 'latin'}, 'mk': {'cyrillic'}, 'kk': {'cyrillic'},
    'zh': {'han'}, 'ja': {'han', 'kana'}, 'ko': {'hangul', 'han'},
    'ar': {'arabic'}, 'fa': {'arabic'}, 'ur': {'arabic'},
    'he': {'hebrew'}, 'el': {'greek'}, 'th': {'thai'}, 'hi': {'devanagari'},
}

_PREAMBLE_RE = re.compile(
    r"^\W*(here is|here's|here are|below is|sure[,!.]|certainly[,!.]|translation:|"
    r"translated (text|chunk|version)|i have translated|i've translated|"
    r"the following is|voici la traduction|aquí está la traducción|"
    r"hier ist die übersetzung|вот перевод|以下是|译文[:：])",
    re.IGNORECASE,
)
_LEADING_ARTICLES = {
    'the', 'a', 'an', 'le', 'la', 'les', 'un', 'une', 'der', 'die', 'das',
    'ein', 'eine', 'el', 'los', 'las', 'il', 'lo', 'gli', 'o', 'os', 'as',
}
# Punctuation that may sit inside one run of untranslated text.
_RUN_SEPARATORS = r"""\s,.;:!?…—–\-«»"'()，。、；：！？「」『』（）“”‘’"""
_HEADING_RE = re.compile(r'^ {0,3}(#{1,6})\s', re.MULTILINE)
_LINK_TARGET_RE = re.compile(r'\]\([^)]*\)|<[^>]+>')


def _issue(code, severity, detail):
    return {"code": code, "severity": severity, "detail": detail}


def _script_class(script):
    return ''.join(f'{chr(lo)}-{chr(hi)}' for lo, hi in SCRIPT_RANGES[script])


def _script_counts(text):
    counts = {}
    for script in SCRIPT_RANGES:
        counts[script] = len(re.findall(f'[{_script_class(script)}]', text))
    return counts


def _prose(text):
    """Text without link targets and HTML tags, which legitimately stay as-is."""
    return _LINK_TARGET_RE.sub(' ', text)


def _paragraphs(text):
    return [block for block in re.split(r'\n\s*\n', text.strip()) if block.strip()]


def _size(text):
    return text_size(' '.join(text.split()))


def length_ratio(source_text, output_text):
    """Output/source size ratio, or None when the chunk is too small to judge."""
    source_size = _size(source_text)
    if source_size < MIN_SIZE_FOR_RATIO:
        return None
    return _size(output_text) / source_size


def target_scripts(lang):
    code = re.split(r'[-_]', str(lang or '').strip().lower())[0]
    return TARGET_SCRIPTS.get(code, {'latin'})


def _check_untranslated(source_text, output_text, lang):
    source_counts = _script_counts(_prose(source_text))
    total = sum(source_counts.values())
    if not total:
        return []
    allowed = target_scripts(lang)
    residue_scripts = [
        script for script, count in source_counts.items()
        if count / total >= 0.2 and script not in allowed
    ]
    if not residue_scripts:
        return []

    output_prose = _prose(output_text)
    output_letters = sum(_script_counts(output_prose).values()) or 1
    issues = []
    for script in residue_scripts:
        cls = _script_class(script)
        dense = script in DENSE_SCRIPTS
        runs = re.findall(rf"[{cls}]+(?:[{_RUN_SEPARATORS}]+[{cls}]+)*", output_prose)
        if not runs:
            continue
        longest = max(runs, key=len)
        leftover = sum(len(re.findall(f'[{cls}]', run)) for run in runs)
        if len(longest) >= (12 if dense else 40) or leftover / output_letters > 0.02:
            issues.append(_issue(
                "untranslated_text", "fail",
                f"{leftover} {script} characters remain in the translation; "
                f"longest run: {longest[:120]!r}",
            ))
    return issues


def _check_paragraphs(source_text, output_text):
    source_count = len(_paragraphs(source_text))
    output_count = len(_paragraphs(output_text))
    tolerance = max(2, round(source_count * 0.05))
    if abs(source_count - output_count) <= tolerance:
        return []
    code = "paragraphs_missing" if output_count < source_count else "paragraphs_extra"
    return [_issue(
        code, "fail",
        f"source has {source_count} paragraphs, translation has {output_count}",
    )]


def _check_length(ratio, median_ratio):
    if ratio is None:
        return []
    if median_ratio is not None:
        low, high = (median_ratio * bound for bound in MEDIAN_RATIO_BOUNDS)
        basis = f"the book's median is {median_ratio:.2f}"
    else:
        low, high = ABSOLUTE_RATIO_BOUNDS
        basis = f"expected between {low} and {high}"
    if ratio < low:
        return [_issue("too_short", "fail",
                       f"translation/source length ratio is {ratio:.2f}; {basis}")]
    if ratio > high:
        return [_issue("too_long", "fail",
                       f"translation/source length ratio is {ratio:.2f}; {basis}")]
    return []


def _check_structure(source_text, output_text):
    issues = []
    source_levels = [len(m) for m in _HEADING_RE.findall(source_text)]
    output_levels = [len(m) for m in _HEADING_RE.findall(output_text)]
    if source_levels != output_levels:
        issues.append(_issue(
            "headings_differ", "fail",
            f"source heading levels {source_levels}, translation {output_levels}",
        ))

    src_html, src_md, _ = _scan_image_refs(source_text)
    out_html, out_md, _ = _scan_image_refs(output_text)
    if src_html != out_html or src_md != out_md:
        missing = sorted(((src_html - out_html) + (src_md - out_md)).keys())
        extra = sorted(((out_html - src_html) + (out_md - src_md)).keys())
        issues.append(_issue(
            "image_refs_differ", "fail",
            f"missing image references: {missing or 'none'}; unexpected: {extra or 'none'}",
        ))

    src_refs, src_defs = _scan_footnote_labels(source_text)
    out_refs, out_defs = _scan_footnote_labels(output_text)
    if src_refs != out_refs or src_defs != out_defs:
        missing = sorted(((src_refs - out_refs) + (src_defs - out_defs)).keys())
        extra = sorted(((out_refs - src_refs) + (out_defs - src_defs)).keys())
        issues.append(_issue(
            "footnote_labels_differ", "fail",
            f"missing footnote labels: {missing or 'none'}; unexpected: {extra or 'none'}",
        ))
    return issues


def _check_commentary(source_text, output_text):
    issues = []
    source_first = source_text.strip().split('\n', 1)[0] if source_text.strip() else ''
    output_first = output_text.strip().split('\n', 1)[0] if output_text.strip() else ''
    if output_first.startswith('```') and not source_first.startswith('```'):
        issues.append(_issue(
            "wrapped_in_code_fence", "fail",
            "the translation is wrapped in a code fence; the file must hold only the text",
        ))
    elif _PREAMBLE_RE.match(output_first) and not _PREAMBLE_RE.match(source_first):
        issues.append(_issue(
            "preamble", "fail",
            f"the file starts with commentary instead of the text: {output_first[:100]!r}",
        ))
    return issues


def _candidate_found(candidate, output_text):
    candidate = candidate.strip()
    if not candidate:
        return True
    if candidate.casefold() in output_text.casefold():
        return True
    if glossary_mod._contains_cjk(candidate):
        return False
    tokens = re.findall(r'\w+', candidate)
    if len(tokens) > 1 and tokens[0].casefold() in _LEADING_ARTICLES:
        tokens = tokens[1:]
    if not tokens:
        return True
    # Tolerate inflection of the target: match each word by its stem.
    parts = []
    for token in tokens:
        keep = len(token) if len(token) <= 4 else max(3, len(token) - 2)
        parts.append(re.escape(token[:keep]) + r'\w*')
    pattern = r'(?<!\w)' + r'[\W_]+'.join(parts)
    return re.search(pattern, output_text, flags=re.IGNORECASE) is not None


def target_found(target, output_text):
    """True if a glossary target, in some grammatical form, is in the text.
    `A / B` targets match on either alternative; parentheticals are ignored."""
    stripped = re.sub(r'\([^)]*\)', ' ', target)
    return any(
        _candidate_found(candidate, output_text)
        for candidate in re.split(r'\s*/\s*', stripped)
    )


def _check_glossary(glossary, source_text, output_text, chunk_id=None):
    if not glossary:
        return []
    issues = []
    for term in glossary.get('terms', []):
        chunks = term.get('chunks')
        if chunk_id and chunks and chunk_id not in chunks:
            continue
        category = term.get('category', '')
        occurrences = sum(
            glossary_mod._count_in_text(
                surface, source_text, glossary_mod._keeps_initial_case(surface, category)
            )
            for surface in [term.get('source', '')] + list(term.get('aliases') or [])
        )
        if occurrences < 2 or target_found(term.get('target', ''), output_text):
            continue
        issues.append(_issue(
            "glossary_term_missing", "fail" if occurrences >= 3 else "warn",
            f"{term['source']!r} appears {occurrences} times in the source, but its glossary "
            f"target {term['target']!r} is not in the translation",
        ))
    return issues


def check_texts(source_text, output_text, lang='en', glossary=None, median_ratio=None, chunk_id=None):
    """Run every check on one source/translation pair. Returns a list of issues."""
    issues = []
    issues += _check_commentary(source_text, output_text)
    issues += _check_length(length_ratio(source_text, output_text), median_ratio)
    issues += _check_paragraphs(source_text, output_text)
    issues += _check_untranslated(source_text, output_text, lang)
    issues += _check_structure(source_text, output_text)
    issues += _check_glossary(glossary, source_text, output_text, chunk_id=chunk_id)
    return issues


def _output_lang(temp_dir):
    config_path = os.path.join(temp_dir, 'config.txt')
    if os.path.exists(config_path):
        with open(config_path, 'r', encoding='utf-8') as f:
            for line in f:
                if line.startswith('output_lang='):
                    return line.split('=', 1)[1].strip()
    return 'en'


def _chunk_ids(temp_dir):
    manifest = load_manifest(temp_dir)
    if manifest:
        return [c["id"] for c in sorted(manifest["chunks"], key=lambda c: c.get("order", 0))]
    return sorted(
        name[:-3] for name in os.listdir(temp_dir)
        if re.fullmatch(r'chunk\d+\.md', name)
    )


def _read_pair(temp_dir, chunk_id):
    source = read_output_text(os.path.join(temp_dir, f'{chunk_id}.md'))
    output_path = os.path.join(temp_dir, f'output_{chunk_id}.md')
    output = read_output_text(output_path) if os.path.exists(output_path) else None
    return source, output


def check(temp_dir, chunk_ids=None, tidy=True):
    """Check translated chunks. With no chunk_ids, checks every chunk that has
    an output file. Returns a report dict.

    Unless tidy is False, redundant escapes are first removed from the chunks
    being checked (see tidy.py), so one command leaves them clean and verified.
    """
    all_ids = _chunk_ids(temp_dir)
    explicit = bool(chunk_ids)
    if explicit:
        wanted = [glossary_mod.chunk_id_from_name(c) for c in chunk_ids]
        unknown = [c for c in wanted if c not in all_ids]
        if unknown:
            raise ValueError(f"Unknown chunk id(s): {', '.join(unknown)}")
    else:
        wanted = all_ids
    tidied = tidy_mod.tidy_outputs(temp_dir, wanted) if tidy else []

    # The median comes from every translated chunk, not just the ones asked
    # about, so a small batch is still judged against the whole book.
    ratios = []
    for chunk_id in all_ids:
        source, output = _read_pair(temp_dir, chunk_id)
        if source is not None and output and output.strip():
            ratio = length_ratio(source, output)
            if ratio is not None:
                ratios.append(ratio)
    median_ratio = statistics.median(ratios) if len(ratios) >= MIN_SAMPLES_FOR_MEDIAN else None

    glossary_path = os.path.join(temp_dir, 'glossary.json')
    glossary = glossary_mod.load_glossary(glossary_path) if os.path.exists(glossary_path) else None
    lang = _output_lang(temp_dir)

    report = {
        "checked": 0,
        "passed": 0,
        "failed_chunk_ids": [],
        "warned_chunk_ids": [],
        "issues": {},
        "median_length_ratio": round(median_ratio, 3) if median_ratio is not None else None,
        "tidied_chunk_ids": tidied,
    }
    for chunk_id in wanted:
        source, output = _read_pair(temp_dir, chunk_id)
        if output is None or not output.strip():
            if not explicit:
                continue  # not translated yet: run_state.py reports those
            issues = [_issue("missing_output", "fail", "no translation was written")]
        elif source is None:
            issues = [_issue("missing_source", "fail", f"{chunk_id}.md cannot be read")]
        else:
            issues = check_texts(source, output, lang, glossary, median_ratio, chunk_id=chunk_id)

        report["checked"] += 1
        if any(issue["severity"] == "fail" for issue in issues):
            report["failed_chunk_ids"].append(chunk_id)
        elif issues:
            report["warned_chunk_ids"].append(chunk_id)
        else:
            report["passed"] += 1
        if issues:
            report["issues"][chunk_id] = issues
    return report


def main():
    parser = argparse.ArgumentParser(description="Check translated chunks against their sources")
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_check = sub.add_parser('check', help="Check translated chunks and print a JSON report")
    p_check.add_argument('temp_dir')
    p_check.add_argument('chunk_ids', nargs='*',
                         help="Chunks to check (default: every chunk that has an output file)")
    p_check.add_argument('--no-tidy', action='store_true',
                         help="Only check; do not remove redundant escapes first")
    p_check.add_argument('--details', action='store_true',
                         help="Include the explanation of every issue, not just its code")
    args = parser.parse_args()

    try:
        report = check(args.temp_dir, args.chunk_ids, tidy=not args.no_tidy)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if not args.details:
        report["issues"] = {
            chunk_id: sorted({f"{i['severity']}:{i['code']}" for i in issues})
            for chunk_id, issues in report["issues"].items()
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
