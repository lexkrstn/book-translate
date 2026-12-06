#!/usr/bin/env python3
"""
tidy.py - Remove conversion leftovers from translated chunks.

Pandoc escapes punctuation defensively when it writes the source Markdown
(`\\.`, `\\"`, `\\-`, `\\)`), and translators copy those escapes into the
translation, where most of them guard against nothing. This script removes the
backslashes that are certainly redundant and leaves every one that may matter.

What it never touches: escapes of `*`, `_`, `[`, `]`, `~`, `^`, `$`, `|`, `<`
and the backtick, which are usually load-bearing (a censored `f\\*\\*k` would
otherwise open bold text); escapes at the start of a line that stop it turning
into a list, heading or quote; code; HTML tags; link targets.

The result renders exactly as before. Running it twice changes nothing.
"""

import argparse
import json
import os
import re
import sys

from manifest import load_manifest, read_output_text


# Characters whose escape is redundant except in the contexts checked below.
_CANDIDATES = '"\'.()-+#>!'
_ESCAPE_RE = re.compile(r'\\(.)')
# Spans of a line that are left exactly as they are.
_PROTECTED_RE = re.compile(r'`[^`]*`|<[^>\n]+>|\]\([^)\n]*\)')
_FENCE_RE = re.compile(r'^\s*(```|~~~)')
_LIST_ENUMERATOR_RE = re.compile(r'\s*(?:\\?\()?(?:\d+|[A-Za-z]|[ivxlcIVXLC]+)')


def _escape_matters(char, before, after):
    """True if removing the backslash before `char` could change how the line
    is parsed. `before` and `after` are the line's text around the escape."""
    at_line_start = not before.strip()
    if char == '.':
        return bool(re.fullmatch(r'\s*\d+', before))            # 1\. is not a list item
    if char == ')':
        return bool(_LIST_ENUMERATOR_RE.fullmatch(before))      # 1\) and a\) likewise
    if char == '(':
        return at_line_start or before.endswith(']')            # \(1) list, [text]\(not a link)
    if char in '-+':
        if at_line_start:
            return True                                         # bullet, or a --- rule
        return char == '-' and (before.endswith('-') or after[:1] == '-' or after[:2] == '\\-')
    if char in '#>':
        return at_line_start                                    # heading, block quote
    if char == '!':
        return after.startswith('[')                            # \![not an image]
    return False                                                # quotes


def _tidy_line(line, is_last_in_paragraph):
    protected = [m.span() for m in _PROTECTED_RE.finditer(line)]

    def replace(match):
        if any(start <= match.start() < end for start, end in protected):
            return match.group(0)
        char = match.group(1)
        if char not in _CANDIDATES:
            return match.group(0)
        if _escape_matters(char, line[:match.start()], line[match.end():]):
            return match.group(0)
        return char

    line = _ESCAPE_RE.sub(replace, line)
    # A backslash that ends a paragraph asks for a line break before nothing.
    if is_last_in_paragraph and re.search(r'(?<!\\)\\$', line):
        line = line[:-1].rstrip()
    return line


def tidy_text(text):
    """Return `text` with redundant backslash escapes removed."""
    lines = text.split('\n')
    result = []
    in_fence = False
    for index, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            result.append(line)
            continue
        if in_fence or line.startswith(('    ', '\t')):
            result.append(line)
            continue
        next_line = lines[index + 1] if index + 1 < len(lines) else ''
        result.append(_tidy_line(line, is_last_in_paragraph=not next_line.strip()))
    return '\n'.join(result)


def tidy_file(path):
    """Tidy one file in place. Returns True if it changed."""
    text = read_output_text(path)
    if text is None:
        return False
    tidied = tidy_text(text)
    if tidied == text:
        return False
    with open(path, 'w', encoding='utf-8') as f:
        f.write(tidied)
    return True


def tidy_outputs(temp_dir, chunk_ids=None):
    """Tidy output_chunk*.md files. Returns the ids of the chunks that changed."""
    if chunk_ids:
        ids = [os.path.basename(c)[:-3] if c.endswith('.md') else c for c in chunk_ids]
    else:
        manifest = load_manifest(temp_dir)
        if manifest:
            ids = [c["id"] for c in sorted(manifest["chunks"], key=lambda c: c.get("order", 0))]
        else:
            ids = sorted(
                name[:-3] for name in os.listdir(temp_dir) if re.fullmatch(r'chunk\d+\.md', name)
            )
    changed = []
    for chunk_id in ids:
        path = os.path.join(temp_dir, f'output_{chunk_id}.md')
        if os.path.exists(path) and tidy_file(path):
            changed.append(chunk_id)
    return changed


def main():
    parser = argparse.ArgumentParser(description="Remove redundant escapes from translated chunks")
    parser.add_argument('temp_dir')
    parser.add_argument('chunk_ids', nargs='*',
                        help="Chunks to tidy (default: every translated chunk)")
    args = parser.parse_args()
    try:
        changed = tidy_outputs(args.temp_dir, args.chunk_ids)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"tidied_chunk_ids": changed}, indent=2))


if __name__ == "__main__":
    main()
