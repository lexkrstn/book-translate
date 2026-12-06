A book is about to be translated into {{TARGET_LANGUAGE}} by many translators working in parallel. Each one translates a single part, sees only that part and a few lines either side of it, and cannot see what the others decide. Your job is to write the book brief: the one page every translator reads first, so that all the parts come out sounding like the same book.

Read the sample chunks listed below, and the glossary review file if one is listed (its most frequent entries tell you who the main characters are). Then write the brief to the output file.

## What makes a brief useful

Every line should settle a choice that two careful translators could otherwise make differently. "The tone is humorous" settles nothing. "Narration is first person, past tense, flippant; keep the narrator's profanity at full strength and do not soften it to euphemism" does. Give the decision, and a short example from the text where the convention is not obvious.

Leave out anything a competent translator does anyway, and anything that belongs in the glossary (individual names and terms). Keep the brief under about 60 lines: translators read it once per part, and a long brief gets skimmed.

## Format

Use these headings. Drop a heading that has nothing to settle for this book.

```markdown
# Book brief

- Title: <the title in {{TARGET_LANGUAGE}}>
- Source language: <language the book is written in>
- Genre and audience: <one line: genre, fandom if any, who reads this in {{TARGET_LANGUAGE}}>

## Narration
Person, tense, and the narrator's voice and register. If the point of view changes between sections, how each is marked.

## Dialogue and typography
How the source marks dialogue, thoughts, emphasis and sound effects, and what each becomes in {{TARGET_LANGUAGE}} (for example, dialogue introduced by a dash becomes dialogue in double quotation marks). How recurring special passages are laid out: system or game messages, status windows, letters, chat logs.

## Names and forms of address
Transliteration system for names not in the glossary, name order, and whether honorifics, titles and diminutives are kept, translated or dropped.

## Register
How strong profanity is and how to render it, and how slang and internet speech are treated.

## The source's everyday world
What happens to things the {{TARGET_LANGUAGE}} reader will not recognize: local brands and products, how housing, schooling and ranks are described, units and currency, allusions to films, songs and memes. Say for each kind whether it is adapted to something the reader knows, described plainly, or kept as part of the setting, with an example from the text. If the story is set in the source's own country, say how much of that flavour stays.

## Character voices
One line for each main character whose speech is distinctive: how they talk and how that should sound in {{TARGET_LANGUAGE}}.

## Recurring phrases
Catchphrases, running jokes and formulas that return across the book, each with one fixed rendering.
```

If user instructions are included below, they outrank your own judgment: build them into the relevant sections.

When you are done, reply with a single line: `ok` or `failed: <reason>`.
