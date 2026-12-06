#!/usr/bin/env python3
"""
task.py - Print the complete instructions for one sub-agent task.

The coordinating agent launches hundreds of sub-agents. If it had to paste the
translation rules into each launch, it would carry them hundreds of times and
could shorten or reword them along the way. Instead each sub-agent is launched
with a one-line prompt telling it to run this script, which prints everything
it needs: the rules from prompts/, the book brief, the user's instructions,
the glossary terms for its chunk, and the paths to read and write.

Subcommands that print a prompt: `translate`, `revise`, `extract`, `brief`.
Subcommands that print JSON for the coordinator: `extract-plan`, `pilot`,
`pass-plan`. `notes` prints what translators left for the user.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import chunk_context
import glossary as glossary_mod
import run_state
from convert import DEFAULT_CHUNK_SIZE, text_size
from manifest import load_manifest

PROMPTS_DIR = Path(__file__).resolve().parent.parent / 'prompts'

BATCH_PLAN_FILE = 'glossary_batches.json'
BRIEF_FILE = 'brief.md'
INSTRUCTIONS_FILE = 'instructions.md'
NOTES_DIR = 'notes'

# Revision passes run on every translated chunk, in this order. Each name has a
# prompts/pass_<name>.md. A book can override the list with <temp_dir>/passes.txt
# (one name per line; `none` or an empty file turns passes off).
DEFAULT_PASSES = ('naturalness', 'localization')
PASSES_FILE = 'passes.txt'

# Polish passes run sequentially over multi-chunk batches in a single
# persistent sub-agent session after per-chunk passes finish. Override the
# count with an integer (or `none` / `0`) in <temp_dir>/polish_passes.txt.
DEFAULT_POLISH_PASS_COUNT = 3
DEFAULT_POLISH_BATCH_SIZE = 3
POLISH_PASSES_FILE = 'polish_passes.txt'

# Culture-bound items and the rendering chosen for them. adaptations.md is the
# user's or coordinator's own list and wins; adaptations/chunkNNNN.md are logs
# written by the localization pass.
ADAPTATIONS_FILE = 'adaptations.md'
ADAPTATIONS_DIR = 'adaptations'
MAX_ADAPTATIONS = 200
_ADAPTATION_RE = re.compile(r'^\s*(?:[-*]\s+)?(\S.*?)\s*=>\s*(\S.*?)\s*$')

# Source text one extraction sub-agent reads, in text_size units.
EXTRACT_BATCH_SIZE = 60000
# How much of the book is translated first and shown to the user.
PILOT_SIZE = 30000
PREV_EXCERPT_CHARS = 1200
NEXT_EXCERPT_CHARS = 400
BRIEF_SAMPLE_COUNT = 4

LANGUAGE_NAMES = {
    'ar': 'Arabic', 'bg': 'Bulgarian', 'cs': 'Czech', 'da': 'Danish', 'de': 'German',
    'el': 'Greek', 'en': 'English', 'es': 'Spanish', 'fa': 'Persian', 'fi': 'Finnish',
    'fr': 'French', 'he': 'Hebrew', 'hi': 'Hindi', 'hu': 'Hungarian', 'id': 'Indonesian',
    'it': 'Italian', 'ja': 'Japanese', 'ko': 'Korean', 'nl': 'Dutch', 'no': 'Norwegian',
    'pl': 'Polish', 'pt': 'Portuguese', 'ro': 'Romanian', 'ru': 'Russian', 'sr': 'Serbian',
    'sv': 'Swedish', 'th': 'Thai', 'tr': 'Turkish', 'uk': 'Ukrainian', 'vi': 'Vietnamese',
    'zh': 'Chinese',
}


def read_config(temp_dir):
    config = {}
    path = os.path.join(temp_dir, 'config.txt')
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    config[key.strip()] = value.strip()
    return config


def language_name(code):
    """'en' -> 'English'; an unknown code is returned as given."""
    code = str(code or '').strip()
    base = re.split(r'[-_]', code.lower())[0]
    name = LANGUAGE_NAMES.get(base)
    if not name:
        return code or 'the target language'
    return name if base == code.lower() else f"{name} ({code})"


def target_language(temp_dir):
    return language_name(read_config(temp_dir).get('output_lang', ''))


def chunk_files(temp_dir):
    """Source chunk filenames in book order."""
    manifest = load_manifest(temp_dir)
    if manifest:
        return [c["source_file"] for c in sorted(manifest["chunks"], key=lambda c: c.get("order", 0))]
    return sorted(
        name for name in os.listdir(temp_dir) if re.fullmatch(r'chunk\d+\.md', name)
    )


def _read(path):
    return Path(path).read_text(encoding='utf-8')


def _optional(temp_dir, name):
    path = os.path.join(temp_dir, name)
    return _read(path).strip() if os.path.exists(path) else ''


def _prompt(name, temp_dir):
    return _read(PROMPTS_DIR / name).replace('{{TARGET_LANGUAGE}}', target_language(temp_dir)).strip()


def _instructions_section(temp_dir):
    text = _optional(temp_dir, INSTRUCTIONS_FILE)
    if not text:
        return []
    return ["## User instructions\n\nThese come from the person who asked for the translation "
            "and outrank everything else here.\n\n" + text]


def _guidance_sections(temp_dir, chunk_id, source_path):
    """Brief, user instructions, glossary table and adaptations: the context
    every translator and editor of a chunk works under."""
    sections = []
    brief = _optional(temp_dir, BRIEF_FILE)
    if brief:
        sections.append("## Book brief\n\n" + re.sub(r'^# .*\n+', '', brief, count=1))
    sections += _instructions_section(temp_dir)

    glossary_path = os.path.join(temp_dir, 'glossary.json')
    if os.path.exists(glossary_path):
        terms = glossary_mod.select_terms_for_chunk(
            glossary_mod.load_glossary(glossary_path), _read(source_path), chunk_id=chunk_id
        )
        table = glossary_mod.format_terms_for_prompt(terms)
        if table:
            sections.append("## Glossary terms in this part\n\n" + table)

    adapted = adaptations(temp_dir)
    if adapted:
        listing = '\n'.join(f"- {source} => {rendering}" for source, rendering in adapted)
        sections.append(
            "## Adaptations already used in this book\n\n"
            "Things from the source's everyday world that other parts of the book have "
            "already adapted for the reader. Use the same rendering for the same thing.\n\n"
            + listing
        )
    return sections


def adaptations(temp_dir):
    """(source, rendering) pairs, the user's list first, one per source item."""
    paths = [os.path.join(temp_dir, ADAPTATIONS_FILE)]
    log_dir = Path(temp_dir) / ADAPTATIONS_DIR
    if log_dir.is_dir():
        paths += [str(p) for p in sorted(log_dir.glob('chunk*.md'))]
    found = {}
    for path in paths:
        if not os.path.exists(path):
            continue
        for line in _read(path).splitlines():
            match = _ADAPTATION_RE.match(line)
            # Prose that merely mentions the `a => b` format is not an entry.
            if match and not match.group(1).startswith(('`', '#', '>')):
                found.setdefault(match.group(1).casefold(), (match.group(1), match.group(2)))
    return list(found.values())[:MAX_ADAPTATIONS]


# --------------------------------------------------------------------------
# translate
# --------------------------------------------------------------------------

def translate_task(temp_dir, chunk_name, repair=False):
    chunk_id = glossary_mod.chunk_id_from_name(chunk_name)
    source_name = f"{chunk_id}.md"
    source_path = os.path.join(temp_dir, source_name)
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Source chunk not found: {source_path}")
    output_path = os.path.join(temp_dir, f"output_{source_name}")
    notes_path = os.path.join(temp_dir, NOTES_DIR, source_name)
    language = target_language(temp_dir)

    sections = [
        f"# Task: translate {chunk_id} into {language}\n\n"
        f"- Source file: `{source_path}`\n"
        f"- Output file: `{output_path}`\n"
        f"- Notes file (only if needed): `{notes_path}`"
    ]

    if repair:
        if not os.path.exists(output_path):
            raise FileNotFoundError(f"Nothing to repair, no translation at {output_path}")
        import qa
        issues = qa.check(temp_dir, [chunk_id])["issues"].get(chunk_id, [])
        listing = '\n'.join(f"- {i['code']}: {i['detail']}" for i in issues) or \
            "- The check no longer reports a problem. Reply `ok` without changing the file."
        sections.append(_prompt('repair.md', temp_dir))
        sections.append("## Check results\n\n" + listing)

    sections.append(_prompt('translate.md', temp_dir))
    sections += _guidance_sections(temp_dir, chunk_id, source_path)

    context = chunk_context.get_neighbor_context(temp_dir, source_name, chars=PREV_EXCERPT_CHARS)
    neighbours = []
    if context["prev_excerpt"]:
        neighbours.append(
            f"The source text just before this part ({context['prev_chunk']}):\n"
            f"```text\n{context['prev_excerpt']}\n```"
        )
        prev_output = os.path.join(temp_dir, f"output_{context['prev_chunk']}")
        if os.path.exists(prev_output):
            tail = _read(prev_output).strip()[-PREV_EXCERPT_CHARS:]
            if tail:
                neighbours.append(
                    "How the previous part's translation ends. Continue in the same voice:\n"
                    f"```text\n{tail}\n```"
                )
    if context["next_excerpt"]:
        neighbours.append(
            f"The source text just after this part ({context['next_chunk']}):\n"
            f"```text\n{context['next_excerpt'][:NEXT_EXCERPT_CHARS].strip()}\n```"
        )
    if neighbours:
        sections.append("## Neighbouring text (context only, do not translate)\n\n"
                        + '\n\n'.join(neighbours))

    return '\n\n'.join(sections)


# --------------------------------------------------------------------------
# revision passes
# --------------------------------------------------------------------------

def pass_names(temp_dir):
    """The revision passes for this book, in the order they run."""
    path = os.path.join(temp_dir, PASSES_FILE)
    if os.path.exists(path):
        names = [
            line.strip() for line in _read(path).splitlines()
            if line.strip() and not line.lstrip().startswith('#')
        ]
        if [name.lower() for name in names] == ['none']:
            names = []
    else:
        names = list(DEFAULT_PASSES)
    for name in names:
        if not (PROMPTS_DIR / f'pass_{name}.md').exists():
            raise ValueError(
                f"Unknown revision pass {name!r}: there is no prompts/pass_{name}.md"
            )
    return names


def pass_plan(temp_dir):
    names = pass_names(temp_dir)
    return {"passes": names, "pending": run_state.pending_passes(temp_dir, names)}


def revise_task(temp_dir, chunk_name, pass_name):
    if pass_name not in pass_names(temp_dir):
        raise ValueError(f"{pass_name!r} is not one of this book's passes: {pass_names(temp_dir)}")
    chunk_id = glossary_mod.chunk_id_from_name(chunk_name)
    source_name = f"{chunk_id}.md"
    source_path = os.path.join(temp_dir, source_name)
    output_path = os.path.join(temp_dir, f"output_{source_name}")
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Source chunk not found: {source_path}")
    if not os.path.exists(output_path):
        raise FileNotFoundError(f"Nothing to revise, no translation at {output_path}")
    notes_path = os.path.join(temp_dir, NOTES_DIR, source_name)
    log_path = os.path.join(temp_dir, ADAPTATIONS_DIR, source_name)

    sections = [
        f"# Task: revise the {target_language(temp_dir)} translation of {chunk_id} "
        f"({pass_name} pass)\n\n"
        f"- Translation to edit in place: `{output_path}`\n"
        f"- Source file, for reference: `{source_path}`\n"
        f"- Notes file (only if needed): `{notes_path}`",
        _prompt('revise.md', temp_dir),
        "## This pass\n\n"
        + _prompt(f'pass_{pass_name}.md', temp_dir).replace('{{ADAPTATIONS_LOG}}', log_path),
    ]
    sections += _guidance_sections(temp_dir, chunk_id, source_path)
    return '\n\n'.join(sections)


# --------------------------------------------------------------------------
# polish passes
# --------------------------------------------------------------------------

def polish_pass_names(temp_dir):
    """The polish passes for this book (default: polish_1..polish_3)."""
    path = os.path.join(temp_dir, POLISH_PASSES_FILE)
    if os.path.exists(path):
        lines = [
            line.strip() for line in _read(path).splitlines()
            if line.strip() and not line.lstrip().startswith('#')
        ]
        if not lines or [x.lower() for x in lines] in (['none'], ['0']):
            return []
        if len(lines) == 1 and lines[0].isdigit():
            count = int(lines[0])
            return [f"polish_{i}" for i in range(1, count + 1)]
        return lines
    return [f"polish_{i}" for i in range(1, DEFAULT_POLISH_PASS_COUNT + 1)]


def polish_plan(temp_dir, batch_size=DEFAULT_POLISH_BATCH_SIZE):
    """List the polish passes and the multi-chunk batches pending each pass.

    All passes and batches are meant to run sequentially inside a single
    persistent sub-agent session so that it retains full book context.
    """
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    p_passes = polish_pass_names(temp_dir)
    c_passes = pass_names(temp_dir)
    state = run_state.load_run_state(temp_dir)
    records = state.get("chunks", {})

    ready_ids = []
    for name in chunk_files(temp_dir):
        cid = glossary_mod.chunk_id_from_name(name)
        record = records.get(cid)
        output_path = os.path.join(temp_dir, f"output_{cid}.md")
        if record is None or not os.path.exists(output_path):
            continue
        done = record.get("passes_done", [])
        if all(p in done for p in c_passes):
            ready_ids.append(cid)

    batches = [
        ready_ids[i:i + batch_size]
        for i in range(0, len(ready_ids), batch_size)
    ]

    pending_batches = {}
    for pname in p_passes:
        pending_batches[pname] = [
            batch for batch in batches
            if any(pname not in records.get(cid, {}).get("passes_done", []) for cid in batch)
        ]

    return {
        "passes": p_passes,
        "batch_size": batch_size,
        "pending_batches": pending_batches,
    }


def _chunk_range_label(chunk_ids):
    nums = []
    for cid in chunk_ids:
        m = re.search(r'(\d+)$', cid)
        if not m:
            return ', '.join(chunk_ids)
        nums.append(int(m.group(1)))
    if len(nums) == 1:
        return str(nums[0])
    if nums == list(range(nums[0], nums[-1] + 1)):
        return f"{nums[0]}-{nums[-1]}"
    return ', '.join(str(n) for n in nums)


def _batch_glossary_section(temp_dir, chunk_ids, source_paths):
    glossary_path = os.path.join(temp_dir, 'glossary.json')
    if not os.path.exists(glossary_path):
        return []
    glossary = glossary_mod.load_glossary(glossary_path)
    seen = {}
    for cid, spath in zip(chunk_ids, source_paths):
        for term in glossary_mod.select_terms_for_chunk(glossary, _read(spath), chunk_id=cid):
            tid = term.get('id', term.get('source'))
            seen.setdefault(tid, term)
    terms = sorted(seen.values(), key=lambda t: (-t.get('frequency', 0), t.get('source', '')))
    table = glossary_mod.format_terms_for_prompt(terms)
    if not table:
        return []
    return ["## Glossary terms in these chunks\n\n" + table]


def polish_task(temp_dir, chunk_names, pass_name, init=False):
    p_passes = polish_pass_names(temp_dir)
    if pass_name not in p_passes:
        raise ValueError(f"{pass_name!r} is not one of this book's polish passes: {p_passes}")
    if not chunk_names:
        raise ValueError("At least one chunk is required")

    chunk_ids = [glossary_mod.chunk_id_from_name(c) for c in chunk_names]
    source_paths = []
    file_lines = []
    for cid in chunk_ids:
        source_name = f"{cid}.md"
        source_path = os.path.join(temp_dir, source_name)
        output_path = os.path.join(temp_dir, f"output_{source_name}")
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source chunk not found: {source_path}")
        if not os.path.exists(output_path):
            raise FileNotFoundError(f"Nothing to polish, no translation at {output_path}")
        notes_path = os.path.join(temp_dir, NOTES_DIR, source_name)
        log_path = os.path.join(temp_dir, ADAPTATIONS_DIR, source_name)
        source_paths.append(source_path)
        file_lines.append(
            f"- `{cid}`:\n"
            f"  - Translation to edit in place: `{output_path}`\n"
            f"  - Source file, for reference: `{source_path}`\n"
            f"  - Adaptations log (only if needed): `{log_path}`\n"
            f"  - Notes file (only if needed): `{notes_path}`"
        )

    range_label = _chunk_range_label(chunk_ids)
    core_prompt = (
        f"Check the translated chunks {range_label} for translation issues again, "
        "including but not limited to: unadapted translation, unnatural phrasing, "
        "things unknown to target language speaking audience. Suggest corrections. "
        "Fix the issues, choose the best one if you have multiple choices."
    )

    sections = [
        f"# Task: polish the {target_language(temp_dir)} translation of chunks {range_label} "
        f"({pass_name} pass)\n\n"
        f"{core_prompt}\n\n"
        "## Files in this batch\n\n" + '\n'.join(file_lines),
    ]

    if init:
        sections.append(_prompt('polish.md', temp_dir))
        brief = _optional(temp_dir, BRIEF_FILE)
        if brief:
            sections.append("## Book brief\n\n" + re.sub(r'^# .*\n+', '', brief, count=1))
        sections += _instructions_section(temp_dir)
    else:
        sections.append(
            "Continue in the same editorial session, using the context from the chunks and "
            "passes you have already reviewed. Edit the `output_chunk*.md` files in place, "
            "keeping paragraph breaks, Markdown structure, and glossary renderings intact. "
            "Reply to the coordinator with a single line: `ok, <N> changes`, `ok, no changes`, "
            "or `failed: <reason>`."
        )

    sections += _batch_glossary_section(temp_dir, chunk_ids, source_paths)

    adapted = adaptations(temp_dir)
    if adapted:
        listing = '\n'.join(f"- {source} => {rendering}" for source, rendering in adapted)
        sections.append(
            "## Adaptations already used in this book\n\n"
            "Things from the source's everyday world that other parts of the book have "
            "already adapted for the reader. Use the same rendering for the same thing.\n\n"
            + listing
        )

    return '\n\n'.join(sections)


# --------------------------------------------------------------------------
# glossary extraction
# --------------------------------------------------------------------------

def extract_plan(temp_dir, batch_size=EXTRACT_BATCH_SIZE):
    """Divide the book into extraction batches of consecutive chunks. The plan
    is stored on first use so an interrupted run resumes with the same batches."""
    plan_path = os.path.join(temp_dir, BATCH_PLAN_FILE)
    if os.path.exists(plan_path):
        with open(plan_path, 'r', encoding='utf-8') as f:
            batches = json.load(f)
    else:
        groups = [[]]
        size = 0
        for name in chunk_files(temp_dir):
            chunk_size = text_size(_read(os.path.join(temp_dir, name)))
            if groups[-1] and size + chunk_size > batch_size:
                groups.append([])
                size = 0
            groups[-1].append(name)
            size += chunk_size
        width = max(2, len(str(len(groups))))
        batches = [
            {"id": f"{i:0{width}d}", "chunks": group,
             "output_file": f"glossary_batch_{i:0{width}d}.json"}
            for i, group in enumerate(groups, 1) if group
        ]
        with open(plan_path, 'w', encoding='utf-8') as f:
            json.dump(batches, f, ensure_ascii=False, indent=2)
            f.write('\n')

    pending = [
        b["id"] for b in batches
        if not os.path.exists(os.path.join(temp_dir, b["output_file"]))
    ]
    return {"batch_count": len(batches), "pending_batch_ids": pending}


def _batch(temp_dir, batch_id):
    extract_plan(temp_dir)
    with open(os.path.join(temp_dir, BATCH_PLAN_FILE), 'r', encoding='utf-8') as f:
        for batch in json.load(f):
            if batch["id"] == str(batch_id):
                return batch
    raise ValueError(f"Unknown extraction batch {batch_id!r}")


def extract_task(temp_dir, batch_id):
    batch = _batch(temp_dir, batch_id)
    files = '\n'.join(f"- `{os.path.join(temp_dir, name)}`" for name in batch["chunks"])
    sections = [
        f"# Task: extract glossary terms, batch {batch['id']}\n\n"
        f"Chunk files to read:\n{files}\n\n"
        f"Output file: `{os.path.join(temp_dir, batch['output_file'])}`",
        _prompt('extract.md', temp_dir),
    ]
    sections += _instructions_section(temp_dir)
    return '\n\n'.join(sections)


# --------------------------------------------------------------------------
# brief
# --------------------------------------------------------------------------

def brief_samples(temp_dir, count=BRIEF_SAMPLE_COUNT):
    """The opening chunk plus chunks spread evenly through the rest of the book."""
    files = chunk_files(temp_dir)
    if len(files) <= count:
        return files
    picks = {0}
    for i in range(1, count):
        picks.add(round(i * (len(files) - 1) / count))
    return [files[i] for i in sorted(picks)]


def brief_task(temp_dir):
    config = read_config(temp_dir)
    files = '\n'.join(f"- `{os.path.join(temp_dir, name)}`" for name in brief_samples(temp_dir))
    head = [
        "# Task: write the book brief\n",
        f"Sample chunks to read:\n{files}\n",
    ]
    review_path = os.path.join(temp_dir, glossary_mod.REVIEW_FILE)
    if os.path.exists(review_path):
        head.append(f"Glossary review file: `{review_path}`\n")
    if config.get('original_title'):
        head.append(f"Original title: {config['original_title']}\n")
    head.append(f"Output file: `{os.path.join(temp_dir, BRIEF_FILE)}`")
    sections = ['\n'.join(head), _prompt('brief.md', temp_dir)]
    sections += _instructions_section(temp_dir)
    return '\n\n'.join(sections)


# --------------------------------------------------------------------------
# pilot and notes
# --------------------------------------------------------------------------

def pilot_chunk_ids(temp_dir, pilot_size=PILOT_SIZE):
    """The opening chunks of the book, about pilot_size of text."""
    ids = []
    size = 0
    for name in chunk_files(temp_dir):
        ids.append(glossary_mod.chunk_id_from_name(name))
        size += text_size(_read(os.path.join(temp_dir, name)))
        if size >= pilot_size:
            break
    return ids


def collect_notes(temp_dir):
    notes_dir = Path(temp_dir) / NOTES_DIR
    parts = []
    if notes_dir.is_dir():
        for path in sorted(notes_dir.glob('chunk*.md')):
            text = path.read_text(encoding='utf-8').strip()
            if text:
                parts.append(f"## {path.stem}\n\n{text}")
    return '\n\n'.join(parts)


def main():
    parser = argparse.ArgumentParser(description="Print the instructions for one sub-agent task")
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_translate = sub.add_parser('translate', help="Instructions for translating one chunk")
    p_translate.add_argument('temp_dir')
    p_translate.add_argument('chunk', help="chunk0001 or chunk0001.md")
    p_translate.add_argument('--repair', action='store_true',
                             help="Fix the existing translation using the current qa.py findings")

    p_revise = sub.add_parser('revise', help="Instructions for one revision pass on one chunk")
    p_revise.add_argument('temp_dir')
    p_revise.add_argument('chunk', help="chunk0001 or chunk0001.md")
    p_revise.add_argument('--pass', dest='pass_name', required=True,
                          help="Pass name, as listed by pass-plan")

    p_pass_plan = sub.add_parser(
        'pass-plan', help="List the book's revision passes and the chunks each still has to do")
    p_pass_plan.add_argument('temp_dir')

    p_polish_plan = sub.add_parser(
        'polish-plan',
        help="List the polish passes and the multi-chunk batches pending each pass",
    )
    p_polish_plan.add_argument('temp_dir')
    p_polish_plan.add_argument(
        '--batch-size',
        type=int,
        default=DEFAULT_POLISH_BATCH_SIZE,
        help=f"Chunks per batch (default: {DEFAULT_POLISH_BATCH_SIZE})",
    )

    p_polish = sub.add_parser(
        'polish',
        help="Instructions for polishing a batch of chunks in a persistent sub-agent session",
    )
    p_polish.add_argument('temp_dir')
    p_polish.add_argument('chunks', nargs='+', help="chunk0001 chunk0002 chunk0003")
    p_polish.add_argument('--pass', dest='pass_name', required=True,
                          help="Polish pass name, as listed by polish-plan")
    p_polish.add_argument('--init', action='store_true',
                          help="Include full editorial rules, brief, and instructions "
                               "(use for the first batch in the persistent session)")

    p_plan = sub.add_parser('extract-plan', help="List glossary extraction batches as JSON")
    p_plan.add_argument('temp_dir')
    p_plan.add_argument('--batch-size', type=int, default=EXTRACT_BATCH_SIZE,
                        help=f"Source text per batch (default: {EXTRACT_BATCH_SIZE}); "
                             "ignored once a plan is stored")

    p_extract = sub.add_parser('extract', help="Instructions for one glossary extraction batch")
    p_extract.add_argument('temp_dir')
    p_extract.add_argument('batch_id')

    p_brief = sub.add_parser('brief', help="Instructions for writing the book brief")
    p_brief.add_argument('temp_dir')

    p_pilot = sub.add_parser('pilot', help="List the chunks translated first, as JSON")
    p_pilot.add_argument('temp_dir')
    p_pilot.add_argument('--size', type=int, default=PILOT_SIZE,
                         help=f"Amount of source text in the pilot (default: {PILOT_SIZE})")

    p_notes = sub.add_parser('notes', help="Print the notes translators left for the user")
    p_notes.add_argument('temp_dir')

    args = parser.parse_args()
    temp_dir = os.path.abspath(args.temp_dir)

    try:
        if args.cmd == 'translate':
            print(translate_task(temp_dir, args.chunk, repair=args.repair))
        elif args.cmd == 'revise':
            print(revise_task(temp_dir, args.chunk, args.pass_name))
        elif args.cmd == 'pass-plan':
            print(json.dumps(pass_plan(temp_dir), indent=2))
        elif args.cmd == 'polish-plan':
            print(json.dumps(polish_plan(temp_dir, batch_size=args.batch_size), indent=2))
        elif args.cmd == 'polish':
            print(polish_task(
                temp_dir, args.chunks, args.pass_name, init=args.init))
        elif args.cmd == 'extract-plan':
            print(json.dumps(extract_plan(temp_dir, args.batch_size), indent=2))
        elif args.cmd == 'extract':
            print(extract_task(temp_dir, args.batch_id))
        elif args.cmd == 'brief':
            print(brief_task(temp_dir))
        elif args.cmd == 'pilot':
            print(json.dumps({"pilot_chunk_ids": pilot_chunk_ids(temp_dir, args.size)}, indent=2))
        elif args.cmd == 'notes':
            notes = collect_notes(temp_dir)
            print(notes if notes else "No notes.")
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
