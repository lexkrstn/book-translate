#!/usr/bin/env python3
"""
run_state.py - Selective re-translation state for book-translate.

The state file records what glossary and source/output hashes were used for
each translated chunk. Future runs can then decide which chunks need actual
re-translation after glossary or source changes, and which existing outputs
only need their state recorded.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import glossary as glossary_mod
from manifest import file_hash, load_manifest, read_output_text


RUN_STATE_VERSION = 1
RUN_STATE_FILE = "run_state.json"

# Book-wide guidance every translator reads. A chunk translated under different
# guidance is reported by `plan`, and re-translated only on request.
GUIDANCE_FILES = ("brief.md", "instructions.md")


def _run_state_path(temp_dir):
    return os.path.join(temp_dir, RUN_STATE_FILE)


def _empty_state():
    return {"version": RUN_STATE_VERSION, "chunks": {}}


def load_run_state(temp_dir):
    path = _run_state_path(temp_dir)
    if not os.path.exists(path):
        return _empty_state()
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if data.get("version") != RUN_STATE_VERSION:
        raise ValueError(
            f"run_state.json version mismatch: expected {RUN_STATE_VERSION}, "
            f"got {data.get('version')!r}"
        )
    chunks = data.get("chunks")
    if not isinstance(chunks, dict):
        raise ValueError("run_state.json field 'chunks' must be an object")
    return data


def save_run_state(temp_dir, state):
    path = _run_state_path(temp_dir)
    os.makedirs(temp_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.run_state.', suffix='.json', dir=temp_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _chunk_entries_from_manifest(temp_dir):
    manifest = load_manifest(temp_dir)
    if manifest:
        entries = []
        for chunk in sorted(manifest.get("chunks", []), key=lambda c: c.get("order", 0)):
            entries.append({
                "id": chunk["id"],
                "source_file": chunk["source_file"],
                "output_file": chunk["output_file"],
                "manifest_source_hash": chunk.get("source_hash", ""),
                "order": chunk.get("order", 0),
            })
        return entries

    temp_path = Path(temp_dir)
    source_files = sorted(
        p for p in temp_path.glob('chunk*.md')
        if not p.name.startswith('output_')
    )
    return [
        {
            "id": p.stem,
            "source_file": p.name,
            "output_file": f"output_{p.name}",
            "manifest_source_hash": "",
            "order": i,
        }
        for i, p in enumerate(source_files, 1)
    ]


def _load_glossary(temp_dir):
    path = os.path.join(temp_dir, 'glossary.json')
    if not os.path.exists(path):
        return None, "", [], {}
    glossary = glossary_mod.load_glossary(path)
    glossary_hash = glossary_mod.glossary_hash(glossary)
    terms = glossary.get('terms', [])
    term_by_id = {t.get('id', t.get('source')): t for t in terms}
    return glossary, glossary_hash, terms, term_by_id


def _selected_terms_for_chunk(glossary, source_path):
    if glossary is None or not os.path.exists(source_path):
        return []
    text = Path(source_path).read_text(encoding='utf-8')
    return glossary_mod.select_terms_for_chunk(glossary, text, chunk_id=source_path)


def _term_ids_and_hashes(terms):
    ids = []
    hashes = {}
    for term in terms:
        term_id = term.get('id', term.get('source'))
        ids.append(term_id)
        hashes[term_id] = glossary_mod.term_hash(term)
    return ids, hashes


def guidance_hash(temp_dir):
    """SHA-256 over the book-wide guidance files, or "" when none exist."""
    h = hashlib.sha256()
    found = False
    for name in GUIDANCE_FILES:
        path = os.path.join(temp_dir, name)
        if os.path.exists(path):
            found = True
            h.update(name.encode('utf-8') + b'\0')
            with open(path, 'rb') as f:
                h.update(f.read())
    return h.hexdigest() if found else ""


def _now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def build_chunk_record(temp_dir, chunk_id):
    entries = {entry["id"]: entry for entry in _chunk_entries_from_manifest(temp_dir)}
    if chunk_id not in entries:
        raise ValueError(f"Unknown chunk id {chunk_id!r}")

    entry = entries[chunk_id]
    source_path = os.path.join(temp_dir, entry["source_file"])
    output_path = os.path.join(temp_dir, entry["output_file"])
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Source chunk not found: {source_path}")
    if not os.path.exists(output_path):
        raise FileNotFoundError(f"Output chunk not found: {output_path}")
    if os.path.getsize(output_path) == 0:
        raise ValueError(f"Output chunk is empty: {output_path}")
    output_text = read_output_text(output_path)
    if output_text is None:
        raise ValueError(f"Output chunk is not readable UTF-8 text: {output_path}")
    if not output_text.strip():
        raise ValueError(f"Output chunk is blank (whitespace-only): {output_path}")

    glossary, glossary_hash, _, _ = _load_glossary(temp_dir)
    selected_terms = _selected_terms_for_chunk(glossary, source_path)
    entity_ids, entity_hashes = _term_ids_and_hashes(selected_terms)

    return {
        "source_file": entry["source_file"],
        "output_file": entry["output_file"],
        "source_hash": file_hash(source_path),
        "output_hash": file_hash(output_path),
        "glossary_version_used": glossary_hash,
        "guidance_hash_used": guidance_hash(temp_dir),
        "entity_ids_used": entity_ids,
        "entity_hashes_used": entity_hashes,
        "updated_at": _now_utc(),
    }


def record_chunks(temp_dir, chunk_ids, keep_passes=False):
    """Record translated chunks. A fresh translation has had no revision pass,
    so `passes_done` starts empty; keep_passes carries the list over for a
    chunk whose existing translation was only edited or repaired."""
    state = load_run_state(temp_dir)
    recorded = []
    for chunk_id in chunk_ids:
        record = build_chunk_record(temp_dir, chunk_id)
        previous = state["chunks"].get(chunk_id) or {}
        record["passes_done"] = list(previous.get("passes_done", [])) if keep_passes else []
        state["chunks"][chunk_id] = record
        recorded.append(chunk_id)
    save_run_state(temp_dir, state)
    return recorded


def record_pass(temp_dir, pass_name, chunk_ids):
    """Mark a revision pass as done for chunks that are already recorded, and
    stamp the output hash the pass left behind. Glossary and source hashes are
    not re-stamped, so a pending glossary change still shows up in `plan`."""
    state = load_run_state(temp_dir)
    entries = {entry["id"]: entry for entry in _chunk_entries_from_manifest(temp_dir)}
    recorded = []
    for chunk_id in chunk_ids:
        record = state["chunks"].get(chunk_id)
        if record is None or chunk_id not in entries:
            raise ValueError(f"{chunk_id} has no translation record; record it before a pass")
        output_path = os.path.join(temp_dir, entries[chunk_id]["output_file"])
        output_text = read_output_text(output_path) if os.path.exists(output_path) else None
        if not output_text or not output_text.strip():
            raise ValueError(f"Output chunk is missing or blank: {output_path}")
        passes = list(record.get("passes_done", []))
        if pass_name not in passes:
            passes.append(pass_name)
        record["passes_done"] = passes
        record["output_hash"] = file_hash(output_path)
        record["updated_at"] = _now_utc()
        recorded.append(chunk_id)
    save_run_state(temp_dir, state)
    return recorded


def pending_passes(temp_dir, pass_names):
    """For each pass, the recorded chunks it should run on next: chunks that
    have a translation, have had every earlier pass, and have not had this one."""
    state = load_run_state(temp_dir)
    pending = {name: [] for name in pass_names}
    for entry in _chunk_entries_from_manifest(temp_dir):
        record = state["chunks"].get(entry["id"])
        if record is None or not os.path.exists(os.path.join(temp_dir, entry["output_file"])):
            continue
        done = record.get("passes_done", [])
        for name in pass_names:
            if name not in done:
                pending[name].append(entry["id"])
                break
    return pending


def _reason(item, code, detail=None):
    if detail is None:
        item["reasons"].append(code)
    else:
        item["reasons"].append({"code": code, "detail": detail})


def plan(temp_dir, retranslate_untracked=False, retranslate_guidance_changed=False):
    state = load_run_state(temp_dir)
    glossary, glossary_hash, _, _ = _load_glossary(temp_dir)
    current_guidance_hash = guidance_hash(temp_dir)

    result = {
        "temp_dir": temp_dir,
        "glossary_hash": glossary_hash,
        "translation_chunk_ids": [],
        "record_only_chunk_ids": [],
        "unchanged_chunk_ids": [],
        "guidance_changed_chunk_ids": [],
        "chunks": [],
        "decision_rules": [
            "missing_output_or_empty_output",
            "blank_or_unreadable_output",
            "manifest_source_hash_changed",
            "untracked_existing_output",
            "source_hash_changed_since_record",
            "glossary_term_selection_or_term_hash_changed",
        ],
        "record_update_rules": [
            "output_hash_changed_since_record",
        ],
    }

    entries = _chunk_entries_from_manifest(temp_dir)
    records = state.get("chunks", {})

    for entry in entries:
        chunk_id = entry["id"]
        source_path = os.path.join(temp_dir, entry["source_file"])
        output_path = os.path.join(temp_dir, entry["output_file"])
        item = {
            "chunk_id": chunk_id,
            "source_file": entry["source_file"],
            "output_file": entry["output_file"],
            "action": "unchanged",
            "reasons": [],
        }

        if not os.path.exists(output_path):
            item["action"] = "translate"
            _reason(item, "missing_output")
        elif os.path.getsize(output_path) == 0:
            item["action"] = "translate"
            _reason(item, "empty_output")
        else:
            output_text = read_output_text(output_path)
            if output_text is None:
                item["action"] = "translate"
                _reason(item, "unreadable_output")
            elif not output_text.strip():
                item["action"] = "translate"
                _reason(item, "blank_output")

        current_source_hash = file_hash(source_path) if os.path.exists(source_path) else ""
        manifest_source_hash = entry.get("manifest_source_hash", "")
        if item["action"] == "unchanged" and manifest_source_hash:
            if current_source_hash != manifest_source_hash:
                item["action"] = "translate"
                _reason(item, "manifest_source_hash_changed")

        record = records.get(chunk_id)
        if item["action"] == "unchanged" and record is None:
            if retranslate_untracked:
                item["action"] = "translate"
                _reason(item, "untracked_existing_output")
            else:
                item["action"] = "record"
                _reason(item, "untracked_existing_output")

        if item["action"] == "unchanged" and record is not None:
            if record.get("source_hash") != current_source_hash:
                item["action"] = "translate"
                _reason(item, "source_hash_changed_since_record")

        if item["action"] == "unchanged" and record is not None:
            selected_terms = _selected_terms_for_chunk(glossary, source_path)
            current_entity_ids, current_entity_hashes = _term_ids_and_hashes(selected_terms)
            recorded_entity_ids = record.get("entity_ids_used", [])
            recorded_entity_hashes = record.get("entity_hashes_used", {})

            if current_entity_ids != recorded_entity_ids:
                item["action"] = "translate"
                _reason(item, "glossary_term_selection_changed")
            else:
                changed_ids = [
                    term_id for term_id in current_entity_ids
                    if current_entity_hashes.get(term_id) != recorded_entity_hashes.get(term_id)
                ]
                if changed_ids:
                    item["action"] = "translate"
                    _reason(item, "glossary_term_hash_changed", changed_ids)

        # Records written before guidance was tracked have no hash: leave them.
        if (item["action"] == "unchanged" and record is not None
                and "guidance_hash_used" in record
                and record["guidance_hash_used"] != current_guidance_hash):
            result["guidance_changed_chunk_ids"].append(chunk_id)
            if retranslate_guidance_changed:
                item["action"] = "translate"
                _reason(item, "guidance_changed")

        if item["action"] == "unchanged" and record is not None:
            current_output_hash = file_hash(output_path) if os.path.exists(output_path) else ""
            if record.get("output_hash") != current_output_hash:
                item["action"] = "record"
                _reason(item, "output_hash_changed_since_record")

        if item["action"] == "translate":
            result["translation_chunk_ids"].append(chunk_id)
        elif item["action"] == "record":
            result["record_only_chunk_ids"].append(chunk_id)
        else:
            result["unchanged_chunk_ids"].append(chunk_id)
        result["chunks"].append(item)

    return result


def status(temp_dir):
    state = load_run_state(temp_dir)
    entries = _chunk_entries_from_manifest(temp_dir)
    planned = plan(temp_dir)
    return {
        "temp_dir": temp_dir,
        "tracked_chunks": len(state.get("chunks", {})),
        "source_chunks": len(entries),
        "translation_needed": len(planned["translation_chunk_ids"]),
        "translation_chunk_ids": planned["translation_chunk_ids"],
        "record_only_needed": len(planned["record_only_chunk_ids"]),
        "record_only_chunk_ids": planned["record_only_chunk_ids"],
        "unchanged": len(planned["unchanged_chunk_ids"]),
        "guidance_changed": len(planned["guidance_changed_chunk_ids"]),
    }


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description="Track selective re-translation state")
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_plan = sub.add_parser('plan', help="Decide which chunks need translation or state recording")
    p_plan.add_argument('temp_dir')
    p_plan.add_argument(
        '--retranslate-untracked',
        action='store_true',
        help="Treat existing outputs without run_state records as needing translation",
    )

    p_plan.add_argument(
        '--retranslate-guidance-changed',
        action='store_true',
        help="Also queue chunks translated under a different brief.md / instructions.md",
    )

    p_record = sub.add_parser('record', help="Record one or more completed output chunks")
    p_record.add_argument('temp_dir')
    p_record.add_argument('chunk_ids', nargs='+')
    p_record.add_argument(
        '--keep-passes',
        action='store_true',
        help="Keep the chunk's finished revision passes: use when an existing translation "
             "was edited or repaired, not when it was translated anew",
    )

    p_record_pass = sub.add_parser('record-pass', help="Mark a revision pass as done for chunks")
    p_record_pass.add_argument('temp_dir')
    p_record_pass.add_argument('pass_name')
    p_record_pass.add_argument('chunk_ids', nargs='+')

    p_record_all = sub.add_parser('record-all', help="Record every complete output chunk")
    p_record_all.add_argument('temp_dir')

    p_status = sub.add_parser('status', help="Show run_state progress summary")
    p_status.add_argument('temp_dir')

    args = parser.parse_args()

    try:
        if args.cmd == 'plan':
            _print_json(plan(
                args.temp_dir,
                retranslate_untracked=args.retranslate_untracked,
                retranslate_guidance_changed=args.retranslate_guidance_changed,
            ))
        elif args.cmd == 'record':
            _print_json({"recorded_chunk_ids": record_chunks(
                args.temp_dir, args.chunk_ids, keep_passes=args.keep_passes)})
        elif args.cmd == 'record-pass':
            _print_json({"recorded_chunk_ids": record_pass(
                args.temp_dir, args.pass_name, args.chunk_ids)})
        elif args.cmd == 'record-all':
            plan_data = plan(args.temp_dir)
            eligible = [
                item["chunk_id"] for item in plan_data["chunks"]
                if item["action"] in ("record", "unchanged")
            ]
            _print_json({"recorded_chunk_ids": record_chunks(
                args.temp_dir, eligible, keep_passes=True)})
        elif args.cmd == 'status':
            _print_json(status(args.temp_dir))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
