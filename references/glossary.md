# Glossary reference

`<temp_dir>/glossary.json` holds the canonical rendering of every name and term that could drift between translators. It can be edited by hand or with `glossary.py set`, `add` and `drop`. `glossary_review.md` is a generated, read-only view of it.

## Schema

```json
{
  "version": 2,
  "terms": [
    {
      "id": "Майто Гай",
      "source": "Майто Гай",
      "target": "Might Guy",
      "category": "character",
      "aliases": [],
      "gender": "male",
      "confidence": "high",
      "frequency": 42,
      "evidence_refs": ["glossary_batch_01.json", "glossary_batch_02.json"],
      "chunks": ["chunk0001", "chunk0004", "chunk0012"],
      "notes": ""
    }
  ]
}
```

- `id`: unique identifier, normally the same as `source`.
- `source`: the term in the book's original language, in its dictionary form.
- `target`: the canonical translation.
- `aliases`: other forms in the original language that translate to exactly the same `target`. Every `source` and alias must be unique across the glossary. The translator recognizes inflected and derived forms on its own, so keep an alias only for a form it would not recognize as the same term. A nickname and a formal name are separate entries, not aliases.
- `category`: `character`, `place`, `organization` or `term`.
- `gender`: `male`, `female`, `nonbinary` or `unknown`.
- `confidence`: `high`, `medium` or `low`. Low-confidence entries are listed first in the review file.
- `frequency`, `evidence_refs`: maintained by `glossary.py`.
- `chunks`: chunks where extraction saw the term.
- `notes`: who or what the entity is, and any definition the text gives.

## Which terms a translator sees

A translator is given a term if its `source` or an alias is found in the chunk text (case-insensitively, with tolerance for Cyrillic inflection), or if the chunk is listed in the term's `chunks`. The second rule covers forms a text search misses, such as stem changes and derived words.

## How edits propagate

`run_state.py` records, for every translated chunk, which terms it was given and a hash of each. After a glossary edit, `run_state.py plan` queues exactly the chunks whose terms changed. Editing `notes`, `confidence` or `frequency` does not queue anything; editing `target`, `aliases`, `category` or `gender` does.

## Rebuilding

Step 3 of the skill is skipped while `glossary.json` exists, which protects hand edits. Deleting it rebuilds the glossary by re-merging the `glossary_batch_*.json` files; delete those and `glossary_batches.json` as well to run extraction again.

## Commands

```bash
python3 scripts/glossary.py merge-batches <temp_dir>      # batches -> glossary.json
python3 scripts/glossary.py review <temp_dir>             # write glossary_review.md
python3 scripts/glossary.py set <temp_dir> <source> [--target T] [--gender G] [--category C]
                                                          # [--confidence X] [--notes N]
                                                          # [--add-alias A] [--remove-alias A]
python3 scripts/glossary.py add <temp_dir> <source> <target> [--category C] [--gender G] [--alias A]
python3 scripts/glossary.py drop <temp_dir> <source> [<source> ...]
python3 scripts/glossary.py count-frequencies <temp_dir>  # after editing the JSON by hand
python3 scripts/glossary.py print-terms-for-chunk <temp_dir> chunk0001.md
```
