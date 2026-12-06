A book is about to be translated into {{TARGET_LANGUAGE}} by many translators working in parallel, each on one part and none able to see the others' work. You are building the glossary that keeps their choices consistent. Read the chunk files assigned to you and write the terms you find to your output file as JSON.

## What belongs in the glossary

Extract only proper nouns and setting-specific terms that could be translated inconsistently or misunderstood from one part of the book to another:

- Ambiguous transliterations or romanizations (`Майто Гай` could become `Might Guy` or `Maito Gai`)
- Original and minor character names, nicknames, titles and epithets (`Ищейка` → `Hound`)
- Coined terms, named techniques, organizations, abbreviations, and ordinary words used as proper nouns or code names
- Things from the source's everyday world that return across the book and that a {{TARGET_LANGUAGE}} reader will not recognize: a local brand, institution or product. Give the adapted rendering as the `target` (`КамАЗ` → `dump truck`)

Skip common nouns, pronouns, one-off generic words, and universally known names and terms (such as `Naruto` or `chakra`) that any translator would render the same way without guidance. An entry that settles nothing only adds noise to every translator's table.

## Output

Always write the output file, even when you found nothing (`{"terms": []}`). Use exactly this format:

```json
{
  "terms": [
    {
      "source": "Майто Гай",
      "target": "Might Guy",
      "category": "character",
      "aliases": [],
      "gender": "male",
      "confidence": "high",
      "chunks": ["chunk0001", "chunk0004"],
      "notes": ""
    }
  ]
}
```

- `source`: the singular nominative (dictionary) form of the term in the book's original language. Plural and case-inflected forms are not separate entries.
- `target`: what a {{TARGET_LANGUAGE}} reader of this book's genre and fandom should see. Use the rendering that audience already uses if one exists (official translation, dominant fandom usage, genre convention). Otherwise adapt, so the reader gets the same meaning and effect the source gives its own readers.
- `aliases`: orthographic or name-order variants in the original language that translate to exactly the same `target` string. Leave `[]` for most terms.
  - A character's formal name and their nickname or epithet are different entries, each with its own `source` and `target`, never aliases of each other. The same goes for distinct titles and abbreviations.
  - Generic common nouns, case or plural inflections, and {{TARGET_LANGUAGE}} strings do not belong in `aliases`.
- `category`: `"character"`, `"place"`, `"organization"` or `"term"`.
- `gender`: `"male"`, `"female"`, `"nonbinary"` or `"unknown"`.
- `confidence`: `"high"` if the term's meaning or expansion is clear from your chunks; `"low"` if you are guessing at an unexplained abbreviation or reference.
- `chunks`: the id of every assigned chunk (`chunk0004` for `chunk0004.md`) where the term appears in any form, including inflected and derived forms (`Зайца` and `Заячий` for `Заяц`). Translators of those chunks are given the term even when a plain text search for it would miss.
- `notes`: one short sentence on who or what this is, plus any definition or expansion the text itself gives. Keep it under 20 words; notes from every batch are merged.

When you are done, reply with a single line: `ok` or `failed: <reason>`.
