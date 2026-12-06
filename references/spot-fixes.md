# Fixing things after the build

Fix the affected chunks, not `output.md`: whenever a chunk changes, the build re-merges `output.md` from the chunks and discards edits made there.

## 1. Find the chunk

Search `<temp_dir>/output_chunk*.md` for the passage.

## 2. Edit it or have it re-translated

### Edit

Edit `output_chunk<NNNN>.md` directly. Recording an edited chunk stamps it as matching the current source and glossary, so first check what the planner still expects from it:

```bash
python3 {baseDir}/scripts/run_state.py plan "<temp_dir>"
```

If the chunk appears in `chunks[]` with action `translate`, recording would hide that. Handle it by reason:

- `glossary_term_hash_changed` (its `detail` lists the term ids) or `glossary_term_selection_changed`: bring those terms in line with `glossary.py print-terms-for-chunk "<temp_dir>" "chunk<NNNN>.md"` in the same edit.
- `manifest_source_hash_changed`: the source chunk was edited after splitting. Re-run the `convert.py` command from step 2 of the skill first, so it keeps the existing chunks and writes their new hashes to `manifest.json`. Otherwise the merge stops with "Source changed since splitting" even after re-translating. Plan again: the chunk is then queued with `source_hash_changed_since_record`.
- `source_hash_changed_since_record` or any other reason: re-translate the chunk instead of editing it.

Then check and record the edited chunk. `--keep-passes` matters: without it the chunk counts as a new translation and is sent through the revision passes again, over the user's edit.

```bash
python3 {baseDir}/scripts/qa.py check "<temp_dir>" chunk<NNNN> --details
python3 {baseDir}/scripts/run_state.py record "<temp_dir>" chunk<NNNN> --keep-passes
```

### Re-translate

Delete `output_chunk<NNNN>.md` and run steps 6 and 8 of the skill again. The new translation goes through the revision passes like any other.

The planner re-checks the whole book, so `translation_chunk_ids` can also list chunks the user did not mention, typically ones whose glossary terms changed after they were translated (`glossary_term_selection_changed` or `glossary_term_hash_changed` in `chunks[].reasons`). Translate only the chunks the user asked for. If the plan lists others, show the user those chunk ids with their reasons and ask before re-translating them.

## 3. Changing a term across the book

Change the glossary with `glossary.py set` (or `add` / `drop`), then run the plan. Every chunk that uses the term is queued, and nothing else. Tell the user how many chunks that is before translating them.

## 4. Changing how something from the source's world is rendered

Add or change a line `source => rendering` in `<temp_dir>/adaptations.md`. That file outranks the editors' own logs in `adaptations/`, and every later translator and editor sees it. Chunks already finished are not changed: search `output_chunk*.md` for the old rendering and edit those chunks as described above.

## 5. Changing the brief or instructions

Edit `brief.md` or `instructions.md`. The plan then lists every chunk translated under the old version in `guidance_changed_chunk_ids` but does not queue them, because a small wording change should not re-translate a whole book. Ask the user whether to re-translate; if yes, plan with `--retranslate-guidance-changed`.

## 6. Rebuild

Re-run the step 11 build command with the same flags. It re-merges because a chunk is newer than `output.md`, then regenerates the HTML and the other formats.
