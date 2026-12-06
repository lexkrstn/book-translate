import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import task  # noqa: E402
from manifest import create_manifest  # noqa: E402


GLOSSARY = {
    "version": 2,
    "terms": [
        {"id": "Tai", "source": "Tai", "target": "太一", "category": "person",
         "aliases": [], "gender": "male", "confidence": "high", "frequency": 3,
         "evidence_refs": [], "notes": ""},
        {"id": "Kyoto", "source": "Kyoto", "target": "京都", "category": "place",
         "aliases": [], "gender": "unknown", "confidence": "high", "frequency": 1,
         "evidence_refs": [], "notes": ""},
    ],
    "high_frequency_top_n": 0,
    "applied_meta_hashes": {},
}


class TaskTests(unittest.TestCase):
    def _workspace(self, chunk_count=3, chunk_text=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        temp_dir = Path(tmp.name)
        names = []
        for i in range(1, chunk_count + 1):
            name = f"chunk{i:04d}.md"
            names.append(name)
            text = chunk_text or f"Tai walked on, part {i}.\n\nThe road was long."
            (temp_dir / name).write_text(text, encoding="utf-8")
        (temp_dir / "input.md").write_text("x", encoding="utf-8")
        (temp_dir / "config.txt").write_text(
            "output_lang=zh\noriginal_title=The Road\n", encoding="utf-8")
        (temp_dir / "glossary.json").write_text(
            json.dumps(GLOSSARY, ensure_ascii=False), encoding="utf-8")
        create_manifest(str(temp_dir), names, str(temp_dir / "input.md"))
        return temp_dir

    def test_language_name(self):
        self.assertEqual(task.language_name("en"), "English")
        self.assertEqual(task.language_name("pt-BR"), "Portuguese (pt-BR)")
        self.assertEqual(task.language_name("tlh"), "tlh")

    def test_translate_task_is_self_contained(self):
        temp_dir = self._workspace()
        (temp_dir / "brief.md").write_text(
            "# Book brief\n\n- Title: 路\n\n## Narration\nThird person, past tense.\n",
            encoding="utf-8")
        (temp_dir / "instructions.md").write_text("Keep honorifics.\n", encoding="utf-8")

        prompt = task.translate_task(str(temp_dir), "chunk0002.md")

        self.assertIn("translate chunk0002 into Chinese", prompt)
        self.assertIn(str(temp_dir / "chunk0002.md"), prompt)
        self.assertIn(str(temp_dir / "output_chunk0002.md"), prompt)
        self.assertIn(str(temp_dir / "notes" / "chunk0002.md"), prompt)
        self.assertNotIn("{{", prompt)
        self.assertIn("Third person, past tense.", prompt)
        self.assertIn("Keep honorifics.", prompt)
        self.assertIn("| Tai |  | 太一 | male |", prompt)
        self.assertNotIn("Kyoto", prompt)
        self.assertIn("chunk0001.md", prompt)
        self.assertIn("chunk0003.md", prompt)

    def test_translate_task_shows_previous_translation_when_it_exists(self):
        temp_dir = self._workspace()
        (temp_dir / "output_chunk0001.md").write_text("太一继续走着。", encoding="utf-8")
        prompt = task.translate_task(str(temp_dir), "chunk0002")
        self.assertIn("太一继续走着。", prompt)
        self.assertNotIn("太一继续走着。", task.translate_task(str(temp_dir), "chunk0003"))

    def test_translate_task_without_brief_or_glossary(self):
        temp_dir = self._workspace(chunk_count=1)
        (temp_dir / "glossary.json").unlink()
        prompt = task.translate_task(str(temp_dir), "chunk0001")
        self.assertNotIn("## Book brief", prompt)
        self.assertNotIn("## Glossary terms", prompt)
        self.assertNotIn("## Neighbouring text", prompt)

    def test_repair_task_lists_current_findings(self):
        temp_dir = self._workspace()
        (temp_dir / "output_chunk0002.md").write_text(
            "```\n太一继续走着。\n\n路很长。\n```", encoding="utf-8")
        prompt = task.translate_task(str(temp_dir), "chunk0002", repair=True)
        self.assertIn("already translated and needs fixing", prompt)
        self.assertIn("wrapped_in_code_fence", prompt)

    def test_repair_without_output_is_an_error(self):
        temp_dir = self._workspace()
        with self.assertRaises(FileNotFoundError):
            task.translate_task(str(temp_dir), "chunk0002", repair=True)

    def test_extract_plan_groups_consecutive_chunks_and_resumes(self):
        temp_dir = self._workspace(chunk_count=5, chunk_text="a" * 400)

        plan = task.extract_plan(str(temp_dir), batch_size=1000)

        self.assertEqual(plan, {"batch_count": 3, "pending_batch_ids": ["01", "02", "03"]})
        stored = json.loads((temp_dir / task.BATCH_PLAN_FILE).read_text(encoding="utf-8"))
        self.assertEqual([b["chunks"] for b in stored], [
            ["chunk0001.md", "chunk0002.md"],
            ["chunk0003.md", "chunk0004.md"],
            ["chunk0005.md"],
        ])

        (temp_dir / "glossary_batch_02.json").write_text('{"terms": []}', encoding="utf-8")
        # A different batch size must not reshuffle a stored plan.
        resumed = task.extract_plan(str(temp_dir), batch_size=5000)
        self.assertEqual(resumed, {"batch_count": 3, "pending_batch_ids": ["01", "03"]})

    def test_extract_task_names_files_and_output(self):
        temp_dir = self._workspace(chunk_count=5, chunk_text="a" * 400)
        task.extract_plan(str(temp_dir), batch_size=1000)
        prompt = task.extract_task(str(temp_dir), "02")
        self.assertIn(str(temp_dir / "chunk0003.md"), prompt)
        self.assertIn(str(temp_dir / "chunk0004.md"), prompt)
        self.assertNotIn(str(temp_dir / "chunk0005.md"), prompt)
        self.assertIn(str(temp_dir / "glossary_batch_02.json"), prompt)
        self.assertNotIn("{{", prompt)
        with self.assertRaises(ValueError):
            task.extract_task(str(temp_dir), "09")

    def test_brief_task_samples_the_opening_and_the_rest(self):
        temp_dir = self._workspace(chunk_count=20)
        samples = task.brief_samples(str(temp_dir))
        self.assertEqual(len(samples), 4)
        self.assertEqual(samples[0], "chunk0001.md")
        self.assertEqual(samples, sorted(samples))
        prompt = task.brief_task(str(temp_dir))
        self.assertIn(str(temp_dir / "brief.md"), prompt)
        self.assertIn("Original title: The Road", prompt)
        self.assertNotIn("{{", prompt)

    def test_pilot_covers_the_opening_of_the_book(self):
        temp_dir = self._workspace(chunk_count=5, chunk_text="a" * 400)
        self.assertEqual(task.pilot_chunk_ids(str(temp_dir), pilot_size=1000),
                         ["chunk0001", "chunk0002", "chunk0003"])
        self.assertEqual(len(task.pilot_chunk_ids(str(temp_dir), pilot_size=10 ** 6)), 5)

    def test_notes_are_collected_in_chunk_order(self):
        temp_dir = self._workspace()
        self.assertEqual(task.collect_notes(str(temp_dir)), "")
        (temp_dir / "notes").mkdir()
        (temp_dir / "notes" / "chunk0003.md").write_text("Third.\n", encoding="utf-8")
        (temp_dir / "notes" / "chunk0001.md").write_text("First.\n", encoding="utf-8")
        (temp_dir / "notes" / "chunk0002.md").write_text("  \n", encoding="utf-8")
        self.assertEqual(task.collect_notes(str(temp_dir)),
                         "## chunk0001\n\nFirst.\n\n## chunk0003\n\nThird.")


class RevisionPassTests(TaskTests):
    # Only the helpers of TaskTests are wanted here, not its tests.
    locals().update({name: None for name in dir(TaskTests) if name.startswith("test_")})

    def _translated_workspace(self):
        temp_dir = self._workspace()
        for i in (1, 2):
            (temp_dir / f"output_chunk000{i}.md").write_text("太一继续走着。\n\n路很长。", encoding="utf-8")
        task.run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
        return temp_dir

    def test_default_passes_and_override_file(self):
        temp_dir = self._workspace()
        self.assertEqual(task.pass_names(str(temp_dir)), ["naturalness", "localization"])
        (temp_dir / "passes.txt").write_text("# only this one\nlocalization\n", encoding="utf-8")
        self.assertEqual(task.pass_names(str(temp_dir)), ["localization"])
        (temp_dir / "passes.txt").write_text("none\n", encoding="utf-8")
        self.assertEqual(task.pass_names(str(temp_dir)), [])
        (temp_dir / "passes.txt").write_text("sparkle\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            task.pass_names(str(temp_dir))

    def test_pass_plan_walks_each_chunk_through_the_passes_in_order(self):
        temp_dir = self._translated_workspace()
        plan = task.pass_plan(str(temp_dir))
        self.assertEqual(plan["passes"], ["naturalness", "localization"])
        # chunk0003 has no translation yet, so no pass wants it.
        self.assertEqual(plan["pending"],
                         {"naturalness": ["chunk0001", "chunk0002"], "localization": []})

        task.run_state.record_pass(str(temp_dir), "naturalness", ["chunk0001"])
        self.assertEqual(task.pass_plan(str(temp_dir))["pending"],
                         {"naturalness": ["chunk0002"], "localization": ["chunk0001"]})

        task.run_state.record_pass(str(temp_dir), "localization", ["chunk0001"])
        self.assertEqual(task.pass_plan(str(temp_dir))["pending"],
                         {"naturalness": ["chunk0002"], "localization": []})

    def test_revise_task_is_self_contained(self):
        temp_dir = self._translated_workspace()
        (temp_dir / "brief.md").write_text("# Book brief\n\nPast tense.\n", encoding="utf-8")
        prompt = task.revise_task(str(temp_dir), "chunk0002.md", "localization")
        self.assertIn("revise the Chinese translation of chunk0002 (localization pass)", prompt)
        self.assertIn(str(temp_dir / "output_chunk0002.md"), prompt)
        self.assertIn(str(temp_dir / "chunk0002.md"), prompt)
        self.assertIn(str(temp_dir / "adaptations" / "chunk0002.md"), prompt)
        self.assertIn("Past tense.", prompt)
        self.assertIn("| Tai |  | 太一 | male |", prompt)
        self.assertNotIn("{{", prompt)
        self.assertNotIn("{{", task.revise_task(str(temp_dir), "chunk0002", "naturalness"))

    def test_revise_task_needs_a_translation_and_a_known_pass(self):
        temp_dir = self._translated_workspace()
        with self.assertRaises(FileNotFoundError):
            task.revise_task(str(temp_dir), "chunk0003", "naturalness")
        with self.assertRaises(ValueError):
            task.revise_task(str(temp_dir), "chunk0001", "sparkle")

    def test_adaptations_merge_user_list_and_logs_first_one_wins(self):
        temp_dir = self._translated_workspace()
        self.assertEqual(task.adaptations(str(temp_dir)), [])
        (temp_dir / "adaptations").mkdir()
        (temp_dir / "adaptations" / "chunk0002.md").write_text(
            "КамАЗ => semi\nхрущёвка => walk-up apartment block\nnot an adaptation line\n",
            encoding="utf-8")
        (temp_dir / "adaptations" / "chunk0001.md").write_text(
            "- Камаз => big rig\n", encoding="utf-8")
        (temp_dir / "adaptations.md").write_text(
            "# Adaptations\n\nOne per line, as\n`source => rendering`. Details follow.\n\n"
            "КамАЗ => dump truck\n", encoding="utf-8")

        self.assertEqual(task.adaptations(str(temp_dir)), [
            ("КамАЗ", "dump truck"),
            ("хрущёвка", "walk-up apartment block"),
        ])
        for prompt in (task.translate_task(str(temp_dir), "chunk0003"),
                       task.revise_task(str(temp_dir), "chunk0001", "localization")):
            self.assertIn("- КамАЗ => dump truck", prompt)
            self.assertNotIn("big rig", prompt)

    def test_polish_pass_names_and_override(self):
        temp_dir = self._workspace()
        self.assertEqual(task.polish_pass_names(str(temp_dir)),
                         ["polish_1", "polish_2", "polish_3"])
        (temp_dir / "polish_passes.txt").write_text("2\n", encoding="utf-8")
        self.assertEqual(task.polish_pass_names(str(temp_dir)),
                         ["polish_1", "polish_2"])
        (temp_dir / "polish_passes.txt").write_text("none\n", encoding="utf-8")
        self.assertEqual(task.polish_pass_names(str(temp_dir)), [])
        (temp_dir / "polish_passes.txt").write_text("0\n", encoding="utf-8")
        self.assertEqual(task.polish_pass_names(str(temp_dir)), [])

    def test_polish_plan_groups_ready_chunks_into_batches_of_3(self):
        temp_dir = self._workspace(chunk_count=4)
        for i in range(1, 5):
            (temp_dir / f"output_chunk{i:04d}.md").write_text(
                "太一继续走着。\n\n路很长。", encoding="utf-8")
        all_ids = [f"chunk{i:04d}" for i in range(1, 5)]
        task.run_state.record_chunks(str(temp_dir), all_ids)
        for p in ("naturalness", "localization"):
            task.run_state.record_pass(str(temp_dir), p, all_ids)

        plan = task.polish_plan(str(temp_dir), batch_size=3)
        self.assertEqual(plan["passes"], ["polish_1", "polish_2", "polish_3"])
        expected_batches = [["chunk0001", "chunk0002", "chunk0003"], ["chunk0004"]]
        self.assertEqual(plan["pending_batches"]["polish_1"], expected_batches)
        self.assertEqual(plan["pending_batches"]["polish_2"], expected_batches)
        self.assertEqual(plan["pending_batches"]["polish_3"], expected_batches)

        task.run_state.record_pass(str(temp_dir), "polish_1",
                                   ["chunk0001", "chunk0002", "chunk0003"])
        plan = task.polish_plan(str(temp_dir), batch_size=3)
        self.assertEqual(plan["pending_batches"]["polish_1"], [["chunk0004"]])
        self.assertEqual(plan["pending_batches"]["polish_2"], expected_batches)

    def test_polish_task_includes_init_and_follow_up_modes(self):
        temp_dir = self._translated_workspace()
        (temp_dir / "output_chunk0003.md").write_text("太一继续走着。\n\n路很长。", encoding="utf-8")
        (temp_dir / "brief.md").write_text("# Book brief\n\nPast tense.\n", encoding="utf-8")
        (temp_dir / "instructions.md").write_text("Keep honorifics.\n", encoding="utf-8")

        init_prompt = task.polish_task(
            str(temp_dir),
            ["chunk0001", "chunk0002", "chunk0003"],
            "polish_1",
            init=True,
        )
        self.assertIn("Check the translated chunks 1-3 for translation issues again", init_prompt)
        self.assertIn("unadapted translation, unnatural phrasing, things unknown to target language speaking audience", init_prompt)
        self.assertIn("Suggest corrections. Fix the issues, choose the best one if you have multiple choices.", init_prompt)
        self.assertIn("single persistent session", init_prompt)
        self.assertIn("Past tense.", init_prompt)
        self.assertIn("Keep honorifics.", init_prompt)
        self.assertIn("| Tai |  | 太一 | male |", init_prompt)
        self.assertNotIn("{{", init_prompt)

        follow_prompt = task.polish_task(
            str(temp_dir),
            ["chunk0001", "chunk0002", "chunk0003"],
            "polish_2",
            init=False,
        )
        self.assertIn("Check the translated chunks 1-3 for translation issues again", follow_prompt)
        self.assertIn("Continue in the same editorial session", follow_prompt)
        self.assertNotIn("Past tense.", follow_prompt)
        self.assertNotIn("{{", follow_prompt)

if __name__ == "__main__":
    unittest.main()
