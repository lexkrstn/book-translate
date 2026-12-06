---
name: book-translate
description: Translate books (DOCX/EPUB) into any language using parallel sub-agents. Converts input -> Markdown chunks -> glossary and style brief -> translated, revised and checked chunks -> HTML/DOCX/EPUB.
allowed-tools: Read, Write, Edit, Bash, Glob, Grep, Agent, AskUserQuestion
metadata: {"openclaw":{"requires":{"bins":["python3","pandoc","ebook-convert"],"anyBins":["calibre","ebook-convert"]},"homepage":"https://github.com/lexkrstn/book-translate"}}
---

# Book Translation Skill

You coordinate the translation of a whole book. The book is split into chunks of about a chapter, and each chunk is translated by its own sub-agent with a fresh context. Translators cannot see each other's work, so consistency comes from three things you prepare before translation starts and every translator receives: a **glossary** (names and terms), a **book brief** (voice and conventions), and the user's **instructions**. After translation, each chunk goes through **revision passes**, each by a fresh sub-agent that edits the translation for one kind of problem. Then a **single persistent sub-agent session** runs **polish passes** (default 3 passes) over consecutive 3-chunk batches across the entire book so it retains full context, and a script checks every chunk against its source.

Your own context has to last for the whole book, so keep it clean:

- Never paste rules, glossary tables or chunk text into a sub-agent prompt. Each sub-agent runs `task.py`, which prints its complete instructions.
- Sub-agents reply with one line. Do not ask them for more.
- Do not read `glossary.json` or chunk files yourself. Read the generated review file and the script summaries instead.

Every step is safe to re-run: an interrupted job resumes where it stopped.

## Launching sub-agents

Use whatever sub-agent mechanism your runtime provides (the Agent / `invoke_subagent` tool, `sessions_spawn`, or an equivalent). The prompt is always this one line, with the `task.py` command for the step:

> Run `<command>` and carry out the task it prints. Reply only with the single line it asks for.

- For **parallel one-shot tasks** (glossary extraction, brief, per-chunk translation, and per-chunk revision passes), launch up to `concurrency` fresh sub-agents at a time and wait for them before launching more.
- For **polish passes** (step 9), launch **one persistent sub-agent** on the very first batch and save its session/conversation ID (`conversationId`). For every subsequent batch across all polish passes, send the next command to **that same sub-agent session** (`send_message` / `sessions_send` / equivalent) so the editor retains the accumulated context of the entire book.

Translation, the brief, and the polish passes are where model quality shows: if your runtime lets you pick a model per sub-agent, do not give those a weaker model than your own.

## 1. Collect parameters

From the user's message:

- **file_path** (required): the EPUB, DOCX or Markdown file. Resolve to an absolute path.
- **target_lang**: language code to translate into (`en`, `es`, `zh`, ...). If not given, use the language the user is writing in; ask if that is unclear.
- **concurrency**: sub-agents running at once (default `8`).
- **custom_instructions**: any style or translation preferences the user stated.
- **skip_review**: `true` only if the user asked to run without pauses (default `false`).
- **passes**: the per-chunk revision passes to run after translation (default `naturalness`, then `localization`). The user may ask for fewer, or for none.
- **polish_passes**: the number of whole-book polish passes to run in a single persistent sub-agent session after per-chunk passes (default `3`, in batches of `3` chunks). The user may ask for a different count, or `0`/`none`.
- Optional: **temp_root** (where the working directory is created), **chunk_size** (default `20000`), **epub_cover**, **export_name**.

Ask only if `file_path` is missing or `target_lang` is unclear.

## 2. Convert to chunks

```bash
python3 {baseDir}/scripts/convert.py "<file_path>" --olang "<target_lang>"
```

Add `--temp-root "<temp_root>"` or `--chunk-size <chunk_size>` if given. This creates the working directory `<temp_dir>` (`<file_stem>_temp/`) with `chunk0001.md`, `chunk0002.md`, ..., a `manifest.json`, and `config.txt`.

- If `<temp_dir>` already exists for the same book, its chunks are reused.
- If the script aborts because the input file changed since `<temp_dir>` was created, delete `<temp_dir>` (or use a fresh `--temp-root`) and re-run.
- If it notes that existing chunks were split at a smaller size and nothing has been translated yet, re-run with `--rechunk`. Old chunks move to a backup folder and the glossary is carried over.

If the user gave `custom_instructions`, write them to `<temp_dir>/instructions.md`. Every sub-agent receives that file, and a resumed run keeps it. If the user chose `passes`, write the pass names to `<temp_dir>/passes.txt`, one per line, or the single word `none`. If the user chose `polish_passes`, write the count (or `none`) to `<temp_dir>/polish_passes.txt`.

## 3. Build the glossary

If `<temp_dir>/glossary.json` already exists, do not extract or merge again: that would discard the user's edits. Run only `glossary.py review` (sub-step 3) so the review file is current, and go to step 4.

1. List the extraction batches:
   ```bash
   python3 {baseDir}/scripts/task.py extract-plan "<temp_dir>"
   ```
2. For each id in `pending_batch_ids`, launch a sub-agent with the command `python3 {baseDir}/scripts/task.py extract "<temp_dir>" <id>`.
3. Merge the results and write the review file:
   ```bash
   python3 {baseDir}/scripts/glossary.py merge-batches "<temp_dir>"
   python3 {baseDir}/scripts/glossary.py review "<temp_dir>"
   ```
4. Read `<temp_dir>/glossary_review.md` and consolidate. Judge each target from the reader's side: would a `target_lang` reader of this genre and fandom expect this rendering, and does it carry the meaning and effect of the source?
   - **Needs a decision**: settle each entry. Where batches disagreed, prefer the rendering backed by an in-text definition (see the Note column) or by established usage. If you cannot tell, leave it for the user in step 5.
   - **Rare terms**: drop the ones whose target is what any translator would write anyway.
   - **All terms**: fix targets that only mirror the source's sound or dictionary meaning where the audience has an established rendering.

   Apply changes with the commands below. Each one validates the glossary and refreshes the review file.
   ```bash
   python3 {baseDir}/scripts/glossary.py set "<temp_dir>" "<source>" --target "<new target>"
   python3 {baseDir}/scripts/glossary.py drop "<temp_dir>" "<source>" ["<source>" ...]
   python3 {baseDir}/scripts/glossary.py add "<temp_dir>" "<source>" "<target>" --category character --gender female
   ```
   `set` also takes `--gender`, `--category`, `--confidence`, `--add-alias`, `--remove-alias`. The schema is in `{baseDir}/references/glossary.md`.

## 4. Write the book brief

Skip this step if `<temp_dir>/brief.md` exists. Otherwise launch one sub-agent with the command `python3 {baseDir}/scripts/task.py brief "<temp_dir>"`, then read `<temp_dir>/brief.md`. It should be a page of concrete decisions (tense, dialogue punctuation, honorifics, profanity, character voices). If it is vague or contradicts the user's instructions, fix it yourself.

## 5. Review with the user

Unless `skip_review` is true, stop here and ask the user to review before any translation is paid for:

- `<temp_dir>/brief.md`: summarize its main decisions in a few lines.
- `<temp_dir>/glossary_review.md`: list the entries you could not settle.

Apply what they ask for (edit `brief.md`; use the `glossary.py` commands for terms), then continue.

## 6. Plan

```bash
python3 {baseDir}/scripts/run_state.py plan "<temp_dir>"
```

- `translation_chunk_ids`: the work queue.
- `record_only_chunk_ids`: existing translations that were edited by hand or have no record yet. Record them now with `run_state.py record "<temp_dir>" <ids> --keep-passes`.
- `guidance_changed_chunk_ids`: chunks translated under an earlier brief or instructions. Tell the user; re-translate them only if they ask, by planning with `--retranslate-guidance-changed`.

Then run `python3 {baseDir}/scripts/task.py pass-plan "<temp_dir>"`. If any chunk is pending a pass, an earlier run stopped between translating and revising it: finish those passes first, as in the "Revise the batch" part of step 8, before translating anything new.

If the queue is empty, go to step 9.

## 7. Pilot

Do this only on a fresh run (nothing translated yet) and when `skip_review` is false.

1. Get the pilot chunks, the opening of the book:
   ```bash
   python3 {baseDir}/scripts/task.py pilot "<temp_dir>"
   ```
2. Translate, check, record and revise them as in step 8, all passes included, so the user reads what the finished book will read like.
3. Give the user the paths of the pilot `output_chunk*.md` files and ask them to read the translation and say what should change. This is the cheapest moment to fix voice and conventions: everything after it is translated the same way.
4. Put their feedback where it will reach every later sub-agent:
   - voice, tense, punctuation, how much is localized: `brief.md` or `instructions.md`;
   - a name or term: the glossary;
   - something from the source's everyday world that should be rendered a particular way (a brand, a custom, an allusion): a line `source => rendering` in `<temp_dir>/adaptations.md`.

   If `brief.md` or `instructions.md` changed, run `run_state.py plan "<temp_dir>" --retranslate-guidance-changed` and re-translate the pilot chunks it lists. If the user corrected the pilot files by hand, record those chunks with `--keep-passes` and do not revise them again.

## 8. Translate and revise

Work through the queue in batches of `concurrency` chunks. Finish every sub-step for a batch before starting the next batch: later chunks reuse the adaptations that earlier ones logged.

**Translate the batch**

1. Launch one sub-agent per chunk with the command `python3 {baseDir}/scripts/task.py translate "<temp_dir>" chunk<NNNN>`.
2. Check the batch. The check first removes redundant Markdown escapes from the files, then compares each with its source:
   ```bash
   python3 {baseDir}/scripts/qa.py check "<temp_dir>" chunk0001 chunk0002 ...
   ```
3. For each chunk in `failed_chunk_ids`, launch one repair sub-agent with the same `translate` command plus `--repair` (for `missing_output`, launch the plain command again). Repair each chunk once. If it still fails the check afterwards, keep its id for the final report and move on.
4. Record every chunk of the batch that has a translation, flagged or not:
   ```bash
   python3 {baseDir}/scripts/run_state.py record "<temp_dir>" chunk0001 chunk0002 ...
   ```

**Revise the batch**

5. List the passes and what each still has to do:
   ```bash
   python3 {baseDir}/scripts/task.py pass-plan "<temp_dir>"
   ```
   `passes` is the order to run them in. `pending` lists, for each pass, the chunks ready for it. If `passes` is empty, skip to the next batch.
6. For each pass in order, on the batch's chunks:
   1. Launch one sub-agent per chunk with the command `python3 {baseDir}/scripts/task.py revise "<temp_dir>" chunk<NNNN> --pass <pass>`.
   2. Run the `qa.py check` command of sub-step 2 on those chunks. If an editor broke something, repair it once as in sub-step 3.
   3. Mark the pass as done, which also stamps the edited files:
      ```bash
      python3 {baseDir}/scripts/run_state.py record-pass "<temp_dir>" <pass> chunk0001 chunk0002 ...
      ```

Plain `record` means "this is a new translation" and clears the chunk's finished passes. Whenever you record a chunk for any other reason (a repair, a hand edit, a record-only chunk from the plan), add `--keep-passes`.

## 9. Polish

After all chunks have been translated and revised individually, run the polish passes (default 3 passes: `polish_1`, `polish_2`, `polish_3`) in batches of 3 consecutive chunks (`1-3`, `4-6`, ...).

**All batches across all polish passes must run sequentially inside a single persistent sub-agent session** so the editor retains the context of the entire book across chunks and passes.

1. List the polish passes and the pending batches for each pass:
   ```bash
   python3 {baseDir}/scripts/task.py polish-plan "<temp_dir>"
   ```
   If `passes` is empty or every pass has an empty list in `pending_batches`, go to step 10.
2. For each pass in `passes`, and for each 3-chunk batch in `pending_batches[pass]`, in book order:
   1. **First batch only**: launch **one** persistent sub-agent (saving its `conversationId` / session ID) with `--init`:
      ```bash
      python3 {baseDir}/scripts/task.py polish "<temp_dir>" chunk0001 chunk0002 chunk0003 --pass polish_1 --init
      ```
   2. **Every subsequent batch (in the current pass and all remaining polish passes)**: send the task to **that same sub-agent session** (`send_message` with `Recipient: <conversationId>`, or your runtime's session follow-up tool) without `--init`:
      ```bash
      python3 {baseDir}/scripts/task.py polish "<temp_dir>" <chunk_ids...> --pass <pass>
      ```
      Wait for the persistent sub-agent to finish each batch before sending the next batch.
   3. Check the batch's chunks and record the pass:
      ```bash
      python3 {baseDir}/scripts/qa.py check "<temp_dir>" <chunk_ids...>
      python3 {baseDir}/scripts/run_state.py record-pass "<temp_dir>" <pass> <chunk_ids...>
      ```
      If an edit broke a check, repair the flagged chunk once (as in step 8 sub-step 3) before recording the pass.

## 10. Verify

```bash
python3 {baseDir}/scripts/run_state.py status "<temp_dir>"
python3 {baseDir}/scripts/task.py pass-plan "<temp_dir>"
python3 {baseDir}/scripts/task.py polish-plan "<temp_dir>"
python3 {baseDir}/scripts/qa.py check "<temp_dir>"
python3 {baseDir}/scripts/task.py notes "<temp_dir>"
```

- `status` must show `translation_needed: 0` and `record_only_needed: 0`. Translate or record whatever it still lists, once; report chunks that fail twice.
- Every `pending` list of `pass-plan` must be empty. Run the listed chunks through their remaining passes as in step 8.
- Every `pending_batches` list of `polish-plan` must be empty. Run any remaining batches through the persistent sub-agent session as in step 9.
- The whole-book check judges length against the book's median, so it can flag chunks that passed in their batch. Repair newly failed chunks once, as in step 8, and record them again with `--keep-passes`.
- The notes are what translators and editors wanted the user to know: glossary entries that did not fit, terms the glossary lacks, passages they guessed at. Do not act on them yourself; pass them on in step 12.

## 11. Build

Take the translated title from the `Title:` line of `brief.md`. If there is none, translate `original_title` from `config.txt` (or the file name). For Chinese, wrap it in 书名号: `《title》`.

```bash
python3 {baseDir}/scripts/merge_and_build.py --temp-dir "<temp_dir>" --title "<translated_title>"
```

Add `--cover "<epub_cover>"` and `--export-name "<export_name>"` if given. This writes `output.md`, `book.html`, `book_doc.html`, `book.docx` and `book.epub` to `<temp_dir>`.

Keep the intermediate files: they are what makes later fixes cheap. Add `--cleanup` only if the user explicitly asks to delete them, and tell them first that fixing a single passage afterwards would mean translating the whole book again.

## 12. Report

Tell the user:

- where the output files are, with sizes, and any format that failed to generate;
- the translated title and how many chunks were translated;
- chunks that still fail the check, with the reason for each (`qa.py check "<temp_dir>" <ids> --details`);
- the translators' notes, grouped: glossary problems, missing terms, uncertain passages;
- that `<temp_dir>/adaptations/` holds the cultural adaptations the editors made, if the user wants to review them.

## Fixing things after the build

When the user wants passages corrected, a term changed, or a chunk re-translated after the book is built, follow `{baseDir}/references/spot-fixes.md`. The short version: change `output_chunk*.md` files, never `output.md`, which is rebuilt from the chunks.
