# AGENTS.md

## Project

book-translate is an agent skill for Codex, Claude Code, and OpenClaw that translates books (DOCX/EPUB) into any language using parallel subagents. Published on ClawHub as `book-translate` and on GitHub as `lexkrstn/book-translate`.

## Structure

- `SKILL.md` — Skill definition, the orchestration logic that Codex / Claude Code / OpenClaw follows
- `scripts/convert.py` — DOCX/EPUB/Markdown → Markdown chunks (via Calibre HTMLZ); structure-aware splitting at about 20k characters, `--rechunk` to re-split
- `scripts/manifest.py` — SHA-256 chunk tracking and merge validation
- `scripts/glossary.py` — Term-consistency glossary: batch merging, review view (`glossary_review.md`), `set`/`add`/`drop` edits, per-chunk term tables
- `scripts/task.py` — Prints the complete instructions for one sub-agent task (translate, repair, revise, extract, brief); also the extraction batch plan, pilot chunks, revision-pass plan, shared adaptations list, and translators' notes
- `scripts/qa.py` — Deterministic checks of each translated chunk against its source (length, paragraphs, untranslated text, structure, glossary adherence)
- `scripts/tidy.py` — Removes redundant backslash escapes from translated chunks; run by `qa.py check`
- `scripts/chunk_context.py` — Read-only previous/next chunk excerpts, used by `task.py`
- `scripts/run_state.py` — Selective re-translation planner and run_state.json recorder; tracks glossary terms, the brief/instructions each chunk was translated under, and the revision passes each chunk has had
- `prompts/` — Sub-agent instructions (`translate.md`, `repair.md`, `extract.md`, `brief.md`, `revise.md`) and one `pass_<name>.md` per revision pass; `{{TARGET_LANGUAGE}}` is filled in by `task.py`
- `references/` — Material SKILL.md points to on demand (`spot-fixes.md`, `glossary.md`)
- `scripts/merge_and_build.py` — Merge translated chunks → HTML/DOCX/EPUB
- `scripts/calibre_html_publish.py` — Calibre format conversion wrapper
- `scripts/template.html`, `scripts/template_ebook.html` — HTML templates

## Testing changes

Use a small file for quick checks, or the checked-in baseline book for the repository's full-pipeline test.

Quick smoke test:

```bash
python3 scripts/convert.py /path/to/small.epub --olang zh
# then run translation via the skill
python3 scripts/merge_and_build.py --temp-dir <name>_temp --title "test"
```

Full baseline test:

```bash
mkdir -p tests/.artifacts
cd tests/.artifacts
python3 ../../scripts/convert.py ../baselines/sleepy-hollow/sleepy-hollow.epub --olang zh
# then run translation via the skill
python3 ../../scripts/merge_and_build.py --temp-dir sleepy-hollow_temp --title "test"
```

Verify: all output_chunk*.md files exist, manifest validation passes, output formats generate.

## Conventions

- Only `chunk*.md` naming — no `page*` legacy support
- Pipeline output artifacts use the canonical names `book.html`, `book_doc.html`, `book.docx`, `book.epub`. Internal scripts and skip/cache logic depend on these names; if title-based filenames are added later they must be optional aliases/copies, not silent replacements
- SKILL.md frontmatter must stay single-line per field (OpenClaw parser requirement)
- Script paths in SKILL.md use `{baseDir}` not hardcoded paths
- Subagent instructions in SKILL.md must be platform-neutral (work on Codex, Claude Code, OpenClaw)
- Checked-in baseline inputs live under `tests/baselines/<book-id>/`; generated full-pipeline outputs live under `tests/.artifacts/`
- Releases follow `.claude/commands/release.md` — three commands in order: `git push origin main`, `git tag vX.Y.Z && git push --tags`, `npx clawhub@latest publish ./ --version X.Y.Z`. Do not skip the git tag; it's the only version anchor in the repo

## Do not

- Do not reintroduce `page*` file support — it was intentionally removed
- Do not hardcode per-runtime skill paths (`~/.agents/skills/`, `~/.claude/skills/`) in SKILL.md — use `{baseDir}`
- Do not put platform-specific tool names (Agent, sessions_spawn) in `allowed-tools` as the only option — keep the whitelist cross-platform
- Do not add mtime-based incremental rebuild for HTML/format generation — the current skip logic is intentionally simple (existence check). Metadata/template changes require manual cleanup.

## Cursor Cloud specific instructions

### Environment

- Python 3.12+ is pre-installed; no version manager needed.
- System dependencies (Calibre, Pandoc) and pip packages (pypandoc, beautifulsoup4) are installed by the update script.
- Unit tests depend only on the Python stdlib (no pip packages or external binaries needed; `python3 -m unittest discover` runs as-is).

### Running tests

- **Unit tests (CI-equivalent):** `python3 -m unittest discover -s tests -p 'test_*.py' -v` — runs from repo root, no setup needed.
- **Compile check:** `python3 -m compileall scripts tests`

### Full pipeline integration test

Run from `tests/.artifacts/` to keep generated files out of the repo root:

```bash
mkdir -p tests/.artifacts && cd tests/.artifacts
python3 ../../scripts/convert.py ../baselines/sleepy-hollow/sleepy-hollow.epub --olang zh
# Create mock output_chunk*.md files (copy source chunks) since actual translation requires LLM subagents
for f in sleepy-hollow_temp/chunk*.md; do cp "$f" "sleepy-hollow_temp/output_$(basename $f)"; done
python3 ../../scripts/merge_and_build.py --temp-dir sleepy-hollow_temp --title "test"
```

### Known issues

- Ubuntu's Calibre 7.6.0 package has an EPUB generation bug (bytes/str mismatch in `container.py`). DOCX and PDF generation work fine. This is a distro packaging issue, not a codebase bug.
- `pypandoc` installs its CLI script to `~/.local/bin` which may not be on PATH, but the Python library import works regardless.
