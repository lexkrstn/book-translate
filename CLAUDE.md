# CLAUDE.md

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

## Prerequisites

- **Python 3.12+** — the version CI runs.
- **Unit tests need nothing else.** Every third-party import in `scripts/` is guarded
  (`try/except ImportError` or function-local), so the suite runs on a bare stdlib.
- **The full pipeline additionally needs** Calibre (`ebook-convert`) and Pandoc binaries,
  plus the `pypandoc`, `beautifulsoup4`, and `markdown` packages. Missing pieces degrade
  individual output formats rather than failing the run.

## Testing changes

Unit tests (what CI runs — fast, no setup):

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 -m compileall scripts tests
```

Then test with a small EPUB to verify the full pipeline:

```bash
python3 scripts/convert.py /path/to/small.epub --olang zh
# then run translation via the skill
python3 scripts/merge_and_build.py --temp-dir <name>_temp --title "test"
```

Verify: all output_chunk*.md files exist, `python3 scripts/qa.py check <name>_temp` reports no failed chunks, manifest validation passes, output formats generate.

## Conventions

- Only `chunk*.md` naming — no `page*` legacy support
- Pipeline output artifacts use the canonical names `book.html`, `book_doc.html`, `book.docx`, `book.epub`. Internal scripts and skip/cache logic depend on these names; if title-based filenames are added later they must be optional aliases/copies, not silent replacements
- SKILL.md frontmatter must stay single-line per field (OpenClaw parser requirement)
- Script paths in SKILL.md use `{baseDir}` not hardcoded paths
- Subagent instructions in SKILL.md must be platform-neutral (work on Codex, Claude Code, OpenClaw)
- Sub-agent instructions live in `prompts/`, not in SKILL.md. The orchestrator launches every sub-agent with a one-line prompt that runs `scripts/task.py`; do not move rules back into SKILL.md or into the launch prompt
- SKILL.md is read in full on every run: keep it to the orchestration steps and put reference material in `references/`
- A revision pass is one file, `prompts/pass_<name>.md`, describing one kind of problem; `prompts/revise.md` holds what all passes share. Add a pass by adding a file and listing it in `DEFAULT_PASSES` (task.py) or a book's `passes.txt`. Keep each pass to one concern: a pass that looks for everything finds less
- `tidy.py` may only remove an escape whose removal cannot change how Markdown parses the line. Every new rule needs a test for the context where the escape must stay
- `qa.py` checks are heuristics. A new check needs a test for a faithful translation that must pass as well as one for the defect it catches
- Checked-in baseline inputs live under `tests/baselines/<book-id>/`; generated full-pipeline outputs live under `tests/.artifacts/`
- Releases follow `.claude/commands/release.md` — three commands in order: `git push origin main`, `git tag vX.Y.Z && git push --tags`, `npx clawhub@latest publish ./ --version X.Y.Z`. Do not skip the git tag; it's the only version anchor in the repo

## Do not

- Do not reintroduce `page*` file support — it was intentionally removed
- Do not hardcode `~/.claude/skills/` paths in SKILL.md — use `{baseDir}`
- Do not put platform-specific tool names (Agent, sessions_spawn) in `allowed-tools` as the only option — keep the whitelist cross-platform
- Do not add mtime-based incremental rebuild for HTML/format generation — the current skip logic is intentionally simple (existence check). Metadata/template changes require manual cleanup.
