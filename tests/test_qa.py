import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import qa  # noqa: E402
from manifest import create_manifest  # noqa: E402


def codes(issues):
    return sorted(issue["code"] for issue in issues)


def paragraphs(sentence, count):
    return "\n\n".join(f"{sentence} {i}." for i in range(count))


RU = "Это обычный абзац русского текста, в котором что-то происходит"
EN = "This is an ordinary paragraph of English text in which things happen"


class CheckTextsTests(unittest.TestCase):
    def test_faithful_translation_passes(self):
        self.assertEqual(qa.check_texts(paragraphs(RU, 40), paragraphs(EN, 40), "en"), [])

    def test_dropped_paragraphs_fail(self):
        issues = qa.check_texts(paragraphs(RU, 40), paragraphs(EN, 30), "en")
        self.assertIn("paragraphs_missing", codes(issues))

    def test_small_paragraph_difference_is_tolerated(self):
        issues = qa.check_texts(paragraphs(RU, 40), paragraphs(EN, 39), "en")
        self.assertNotIn("paragraphs_missing", codes(issues))

    def test_summarised_translation_is_too_short(self):
        short = "\n\n".join(f"Short {i}." for i in range(40))
        issues = qa.check_texts(paragraphs(RU, 40), short, "en")
        self.assertIn("too_short", codes(issues))

    def test_length_is_judged_against_book_median_when_known(self):
        source = paragraphs(RU, 40)
        output = paragraphs(EN, 40)
        ratio = qa.length_ratio(source, output)
        self.assertEqual(qa._check_length(ratio, median_ratio=ratio), [])
        self.assertEqual(codes(qa._check_length(ratio, median_ratio=ratio * 2)), ["too_short"])
        self.assertEqual(codes(qa._check_length(ratio, median_ratio=ratio / 2)), ["too_long"])

    def test_tiny_chunk_is_exempt_from_length_checks(self):
        self.assertIsNone(qa.length_ratio("# Название", "# Title"))

    def test_source_language_left_in_output_fails(self):
        output = paragraphs(EN, 39) + "\n\n" + RU + " и продолжается ещё одно предложение."
        issues = qa.check_texts(paragraphs(RU, 40), output, "en")
        self.assertIn("untranslated_text", codes(issues))

    def test_a_kept_foreign_word_is_not_untranslated_text(self):
        output = paragraphs(EN, 39) + "\n\nShe called him a баран and left."
        issues = qa.check_texts(paragraphs(RU, 40), output, "en")
        self.assertNotIn("untranslated_text", codes(issues))

    def test_same_script_pair_skips_the_untranslated_check(self):
        issues = qa.check_texts(paragraphs(EN, 40), paragraphs(EN, 40), "fr")
        self.assertNotIn("untranslated_text", codes(issues))

    def test_cjk_source_left_in_latin_output_fails(self):
        source = "\n\n".join("这是一个普通的中文段落，里面发生了一些事情。" * 4 for _ in range(30))
        output = paragraphs(EN, 29) + "\n\n这是一个普通的中文段落，里面发生了一些事情。"
        self.assertIn("untranslated_text", codes(qa.check_texts(source, output, "en")))

    def test_preamble_and_code_fence_fail(self):
        source = paragraphs(RU, 40)
        self.assertIn("preamble", codes(qa.check_texts(
            source, "Here is the translation:\n\n" + paragraphs(EN, 40), "en")))
        self.assertIn("wrapped_in_code_fence", codes(qa.check_texts(
            source, "```markdown\n" + paragraphs(EN, 40) + "\n```", "en")))

    def test_heading_image_and_footnote_changes_fail(self):
        source = "# Глава 1\n\nТекст.[^1]\n\n![рис](images/a.png)\n\n[^1]: Сноска."
        good = "# Chapter 1\n\nText.[^1]\n\n![fig](images/a.png)\n\n[^1]: Note."
        self.assertEqual(qa.check_texts(source, good, "en"), [])
        bad = "## Chapter 1\n\nText.\n\n![fig](images/b.png)\n\nNote."
        self.assertEqual(
            codes(qa.check_texts(source, bad, "en")),
            ["footnote_labels_differ", "headings_differ", "image_refs_differ"],
        )


class GlossaryAdherenceTests(unittest.TestCase):
    GLOSSARY = {"terms": [
        {"source": "Ловушка душ", "target": "Soul Trap", "category": "term", "aliases": []},
    ]}

    def _issues(self, mentions, output):
        source = " ".join(["Ловушка душ сработала."] * mentions)
        return qa._check_glossary(self.GLOSSARY, source, output)

    def test_missing_target_of_a_repeated_term_fails(self):
        issues = self._issues(3, "The Soul Snare went off. " * 3)
        self.assertEqual([(i["code"], i["severity"]) for i in issues],
                         [("glossary_term_missing", "fail")])

    def test_two_mentions_only_warn_and_one_is_ignored(self):
        self.assertEqual(self._issues(2, "The snare went off.")[0]["severity"], "warn")
        self.assertEqual(self._issues(1, "It went off."), [])

    def test_inflected_and_recased_targets_count_as_present(self):
        self.assertEqual(self._issues(3, "Both soul traps went off."), [])

    def test_target_found_handles_articles_alternatives_and_inflection(self):
        self.assertTrue(qa.target_found("the Valley", "Across this valley lay a town."))
        self.assertTrue(qa.target_found("Hound / Bloodhound", "The Bloodhound growled."))
        self.assertTrue(qa.target_found("Ловец душ", "Он увидел Ловца душ."))
        self.assertTrue(qa.target_found("曼哈顿", "他住在曼哈顿。"))
        self.assertFalse(qa.target_found("Soul Trap", "The snare went off."))

    def test_chunk_scoped_terms_skip_unrelated_chunks_while_unscoped_still_apply(self):
        glossary = {"terms": [
            {"source": "Один", "target": "Odin", "category": "character",
             "aliases": [], "chunks": ["chunk0013"]},
            {"source": "Ловушка душ", "target": "Soul Trap", "category": "term",
             "aliases": [], "chunks": []},
        ]}
        source = "Один шаг. Один удар. Один выстрел."
        self.assertEqual(qa._check_glossary(glossary, source, "One step. One blow. One shot.",
                                            chunk_id="chunk0026"), [])
        self.assertEqual(
            [(i["code"], i["severity"]) for i in qa._check_glossary(
                glossary, source, "One step. One blow. One shot.", chunk_id="chunk0013"
            )],
            [("glossary_term_missing", "fail")],
        )
        unscoped_src = "Ловушка душ сработала. " * 3
        self.assertEqual(
            [(i["code"], i["severity"]) for i in qa._check_glossary(
                glossary, unscoped_src, "The snare went off. " * 3, chunk_id="chunk0026"
            )],
            [("glossary_term_missing", "fail")],
        )


class CheckCommandTests(unittest.TestCase):
    def _workspace(self, outputs):
        tmp = tempfile.TemporaryDirectory()
        temp_dir = Path(tmp.name)
        names = []
        for i in range(1, 4):
            name = f"chunk{i:04d}.md"
            names.append(name)
            (temp_dir / name).write_text(paragraphs(RU, 40), encoding="utf-8")
        for name, text in outputs.items():
            (temp_dir / f"output_{name}.md").write_text(text, encoding="utf-8")
        (temp_dir / "input.md").write_text("x", encoding="utf-8")
        (temp_dir / "config.txt").write_text("output_lang=en\n", encoding="utf-8")
        create_manifest(str(temp_dir), names, str(temp_dir / "input.md"))
        return tmp, temp_dir

    def test_default_run_checks_only_translated_chunks(self):
        tmp, temp_dir = self._workspace({
            "chunk0001": paragraphs(EN, 40),
            "chunk0002": paragraphs(EN, 20),
        })
        with tmp:
            report = qa.check(str(temp_dir))
        self.assertEqual(report["checked"], 2)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed_chunk_ids"], ["chunk0002"])

    def test_named_chunk_without_output_is_reported(self):
        tmp, temp_dir = self._workspace({})
        with tmp:
            report = qa.check(str(temp_dir), ["chunk0003.md"])
        self.assertEqual(report["failed_chunk_ids"], ["chunk0003"])
        self.assertEqual(codes(report["issues"]["chunk0003"]), ["missing_output"])

    def test_unknown_chunk_is_an_error(self):
        tmp, temp_dir = self._workspace({})
        with tmp, self.assertRaises(ValueError):
            qa.check(str(temp_dir), ["chunk0099"])

    def test_report_is_json_serialisable(self):
        tmp, temp_dir = self._workspace({"chunk0001": paragraphs(EN, 40)})
        with tmp:
            json.dumps(qa.check(str(temp_dir)))


if __name__ == "__main__":
    unittest.main()
