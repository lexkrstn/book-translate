import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import qa  # noqa: E402
import tidy  # noqa: E402
from manifest import create_manifest  # noqa: E402


class TidyTextTests(unittest.TestCase):
    def assertTidies(self, before, after):
        self.assertEqual(tidy.tidy_text(before), after)
        self.assertEqual(tidy.tidy_text(after), after, "tidy must be idempotent")

    def assertUntouched(self, text):
        self.assertEqual(tidy.tidy_text(text), text)

    def test_redundant_escapes_are_removed(self):
        self.assertTidies(r'He said \"no\" \(twice\) and left\.', 'He said "no" (twice) and left.')
        self.assertTidies(r"It\'s a well\-known trick\!", "It's a well-known trick!")
        self.assertTidies(r"Level 5 \> level 4, issue \#3, 2 \+ 2", "Level 5 > level 4, issue #3, 2 + 2")

    def test_escapes_that_guard_emphasis_and_brackets_stay(self):
        self.assertUntouched(r"being f\*\*ked over")
        self.assertUntouched(r"snake\_case and \[Current HP - 1 HP\]")
        self.assertUntouched(r"about \~5 meters, costs \$5, a \| b, 2 \< 3")

    def test_line_start_escapes_that_prevent_blocks_stay(self):
        self.assertUntouched(r"\- Not a list item.")
        self.assertUntouched(r"\# Not a heading")
        self.assertUntouched(r"\> Not a quote")
        self.assertUntouched(r"\+ Not a list item either")
        self.assertUntouched(r"1\. Not an ordered list")
        self.assertUntouched(r"1\) Nor this")
        self.assertUntouched(r"a\) Nor this")
        self.assertUntouched(r"\(1\) Nor this")

    def test_escapes_that_prevent_inline_syntax_stay(self):
        self.assertUntouched(r"\![not an image](x.png)")
        self.assertUntouched(r"[text]\(not a link)")
        self.assertUntouched(r"a \-\- b and c \--- d")

    def test_code_html_and_link_targets_are_left_alone(self):
        self.assertUntouched('```\n' + r'print(\"hi\")' + '\n```')
        self.assertUntouched(r"Use `re.escape(\".\")` here")
        self.assertUntouched(r'<img alt="a \"quoted\" word" src="a.png" />')
        self.assertUntouched(r"[link](http://example.com/a\(b\))")
        self.assertUntouched("    " + r'indented \"code\"')

    def test_backslash_ending_a_paragraph_is_dropped(self):
        self.assertTidies("Last line of a paragraph.\\\n\nNext paragraph.",
                          "Last line of a paragraph.\n\nNext paragraph.")
        self.assertTidies("The end.\\", "The end.")
        # In the middle of a paragraph it is a deliberate line break.
        self.assertUntouched("First line\\\nsecond line.")
        self.assertUntouched("A literal backslash pair \\\\\n\nNext.")


class TidyOutputsTests(unittest.TestCase):
    def _workspace(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        temp_dir = Path(tmp.name)
        for i in (1, 2):
            (temp_dir / f"chunk000{i}.md").write_text("Исходный текст.", encoding="utf-8")
        (temp_dir / "output_chunk0001.md").write_text(r"He said \"no\".", encoding="utf-8")
        (temp_dir / "output_chunk0002.md").write_text("Already clean.", encoding="utf-8")
        (temp_dir / "input.md").write_text("x", encoding="utf-8")
        create_manifest(str(temp_dir), ["chunk0001.md", "chunk0002.md"], str(temp_dir / "input.md"))
        return temp_dir

    def test_only_changed_chunks_are_reported_and_sources_are_never_touched(self):
        temp_dir = self._workspace()
        (temp_dir / "chunk0001.md").write_text(r"Он сказал \"нет\".", encoding="utf-8")
        self.assertEqual(tidy.tidy_outputs(str(temp_dir)), ["chunk0001"])
        self.assertEqual((temp_dir / "output_chunk0001.md").read_text(encoding="utf-8"), 'He said "no".')
        self.assertEqual((temp_dir / "chunk0001.md").read_text(encoding="utf-8"), r"Он сказал \"нет\".")
        self.assertEqual(tidy.tidy_outputs(str(temp_dir)), [])

    def test_qa_check_tidies_first_unless_told_not_to(self):
        temp_dir = self._workspace()
        report = qa.check(str(temp_dir), ["chunk0001"], tidy=False)
        self.assertEqual(report["tidied_chunk_ids"], [])
        self.assertIn(r"\"", (temp_dir / "output_chunk0001.md").read_text(encoding="utf-8"))
        report = qa.check(str(temp_dir), ["chunk0001"])
        self.assertEqual(report["tidied_chunk_ids"], ["chunk0001"])
        self.assertNotIn("\\", (temp_dir / "output_chunk0001.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
