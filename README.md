# Book Translate

An agent skill for Codex, Claude Code, and OpenClaw that translates whole books (EPUB, DOCX, or Markdown) into any language.

Forked from [deusyu/translate-book](https://github.com/deusyu/translate-book) by Rainman (MIT License).

Translating a whole book in one chat runs out of context, and the agent starts dropping or summarizing text. This skill splits the book into chapter-sized parts and gives each part to its own sub-agent, several at a time. To keep names and voice consistent across parts, it first builds a glossary and a style brief for the whole book, and every translator follows them.

---

## How It Works

1. **Prepare.** The agent splits the book into parts, collects names and recurring terms into a glossary, and writes a one-page style brief: tense, dialogue punctuation, honorifics, register, character voices.
2. **You review.** It pauses so you can check the brief and settle any terms it was unsure about, before any translation is paid for.
3. **Pilot.** It translates the opening (about 30,000 characters) and shows it to you, so you can adjust tone or terminology before the rest of the book runs.
4. **Translate.** The rest is translated in parallel. Every part is checked against its source for dropped passages, untranslated text, broken formatting and ignored glossary terms, and sent back once for repair if something is wrong.
5. **Revise.** Fresh editors go over each part, one concern at a time: phrasing that reads like a translation, and references a reader of the target language won't recognize (for example, "a Kamaz truck" becomes "a dump truck"). Then a single editor reads the whole book in order and polishes it with full context.
6. **Build.** The parts are merged into EPUB, DOCX and HTML.

An interrupted run picks up where it stopped.

---

## Requirements

- **Agent runtime** — Codex, Claude Code, or OpenClaw
- **Python 3.12+** with `pypandoc`, `beautifulsoup4` and `markdown`:
  ```bash
  pip install pypandoc beautifulsoup4 markdown
  ```
- **Calibre** — `ebook-convert` on `PATH` or installed in `/Applications/calibre.app` ([download](https://calibre-ebook.com/))
- **Pandoc** ([download](https://pandoc.org/))

---

## Install

#### Codex

```bash
npx skills add lexkrstn/book-translate -a codex -g
```

Or clone manually into `~/.agents/skills/book-translate`.

#### Claude Code

```bash
npx skills add lexkrstn/book-translate -a claude-code -g
```

Or clone manually into `~/.claude/skills/book-translate`.

#### OpenClaw

```bash
openclaw skills install @lexkrstn/book-translate
```

---

## Usage

Give the agent the path to your `.epub`, `.docx`, or `.md` file, the target language, and any style preferences:

```text
Translate /path/to/book.epub into English. Keep honorifics and use British spelling.
```

In Claude Code you can also start it with `/book-translate`, and in Codex with `$book-translate`.

You can also ask, in plain words, for:

- **No pauses** — skip the review and the pilot and run start to finish.
- **Parallelism** — how many parts are translated at once (default 8).
- **Revision passes** — fewer passes, or none (default: natural phrasing, then localization).
- **Polish passes** — how many whole-book polish passes to run, or none (default 3).
- **A cover image** for the EPUB.
- **A file name** for the finished books (default `book.epub`, `book.docx`, `book.html`).
- **A different location** for the working folder.

**PDFs:** convert the PDF to Markdown first with a layout-aware tool such as [MinerU](https://github.com/opendatalab/MinerU) or [Marker](https://github.com/VikParuchuri/marker), then give the agent the `.md` file.

---

## Output

Everything is written to `<book_name>_temp/`:

| File | What it is |
|------|------------|
| `book.epub` | Translated e-book |
| `book.docx` | Word document |
| `book.html` | Web version with a floating table of contents |
| `brief.md` | The style decisions the translation followed |
| `glossary_review.md` | How every name and term was translated |
| `notes/` | Translators' notes on ambiguous passages |

Keep this folder after the build. It holds the translated parts, which are what make later fixes cheap.

---

## Fixing Things After the Build

Ask the agent. For example:

- **"Change 'Ivan' to 'John' throughout."** Only the parts that use the name are re-translated.
- **"Re-translate chapter 3."**
- **"Render 'dacha' as 'country house' from now on."** Later translations follow it. Parts already finished are not changed, so the agent fixes those by hand.
- **"Make the narration more formal."** The agent updates the brief and tells you which parts were translated under the old one. They are re-translated only if you ask.

To edit a passage yourself, change its part file (`output_chunkNNNN.md`) in the working folder, then ask the agent to rebuild. Don't edit `output.md` or the finished books: every build regenerates them from the parts. See [references/spot-fixes.md](references/spot-fixes.md) for details.

---

## Development

Project layout, conventions and tests are in [CLAUDE.md](CLAUDE.md) ([AGENTS.md](AGENTS.md) for Codex).

## Feedback

Please open a detailed [GitHub issue](https://github.com/lexkrstn/book-translate/issues) rather than a pull request, including current vs. expected behavior, input format and tool versions (OS, Python, Calibre, Pandoc), minimal reproduction steps, and relevant logs or QA output.

## License

[MIT](LICENSE)
