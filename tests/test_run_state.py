import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import run_state  # noqa: E402
from manifest import create_manifest  # noqa: E402


def glossary_doc(target="太一", aliases=None):
    return {
        "version": 2,
        "terms": [
            {
                "id": "Tai",
                "source": "Tai",
                "target": target,
                "category": "person",
                "aliases": aliases or [],
                "gender": "unknown",
                "confidence": "medium",
                "frequency": 1,
                "evidence_refs": [],
                "notes": "",
            }
        ],
        "high_frequency_top_n": 0,
        "applied_meta_hashes": {},
    }


class RunStateTests(unittest.TestCase):
    def _write(self, path, content):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(content, encoding="utf-8")

    def _workspace(self):
        tmp = tempfile.TemporaryDirectory()
        temp_dir = Path(tmp.name)
        self._write(temp_dir / "input.md", "Tai went home.\n")
        self._write(temp_dir / "chunk0001.md", "Tai went home.\n")
        self._write(temp_dir / "chunk0002.md", "No glossary hit.\n")
        self._write(temp_dir / "output_chunk0001.md", "太一回家了。\n")
        self._write(temp_dir / "output_chunk0002.md", "没有术语。\n")
        create_manifest(
            str(temp_dir),
            ["chunk0001.md", "chunk0002.md"],
            str(temp_dir / "input.md"),
        )
        self._write(temp_dir / "glossary.json", json.dumps(glossary_doc(), ensure_ascii=False))
        return tmp, temp_dir

    def test_untracked_outputs_are_record_only_by_default(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            plan = run_state.plan(str(temp_dir))

        self.assertEqual(plan["translation_chunk_ids"], [])
        self.assertEqual(plan["record_only_chunk_ids"], ["chunk0001", "chunk0002"])

    def test_retranslate_untracked_flag_marks_existing_outputs_for_translation(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            plan = run_state.plan(str(temp_dir), retranslate_untracked=True)

        self.assertEqual(plan["translation_chunk_ids"], ["chunk0001", "chunk0002"])

    def test_record_then_plan_is_unchanged(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            plan = run_state.plan(str(temp_dir))

        self.assertEqual(plan["translation_chunk_ids"], [])
        self.assertEqual(plan["record_only_chunk_ids"], [])
        self.assertEqual(plan["unchanged_chunk_ids"], ["chunk0001", "chunk0002"])

    def test_missing_output_needs_translation(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            os.remove(temp_dir / "output_chunk0002.md")
            plan = run_state.plan(str(temp_dir))

        self.assertIn("chunk0002", plan["translation_chunk_ids"])

    def test_blank_output_needs_translation(self):
        # Whitespace-only output has bytes on disk but no usable translation;
        # planning must treat it like a missing output, not record it.
        tmp, temp_dir = self._workspace()
        with tmp:
            self._write(temp_dir / "output_chunk0002.md", "\n   \n\t\n")
            plan = run_state.plan(str(temp_dir))
            reasons = {
                item["chunk_id"]: item["reasons"] for item in plan["chunks"]
            }

        self.assertIn("chunk0002", plan["translation_chunk_ids"])
        self.assertIn("blank_output", reasons["chunk0002"])

    def test_record_rejects_blank_output(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            self._write(temp_dir / "output_chunk0001.md", "   \n")
            with self.assertRaises(ValueError):
                run_state.record_chunks(str(temp_dir), ["chunk0001"])

    def test_source_hash_change_needs_translation_after_record(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            self._write(temp_dir / "chunk0001.md", "Tai changed.\n")
            plan = run_state.plan(str(temp_dir))

        self.assertIn("chunk0001", plan["translation_chunk_ids"])

    def test_glossary_target_change_needs_translation_for_affected_chunk_only(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            self._write(
                temp_dir / "glossary.json",
                json.dumps(glossary_doc(target="泰"), ensure_ascii=False),
            )
            plan = run_state.plan(str(temp_dir))

        self.assertIn("chunk0001", plan["translation_chunk_ids"])
        self.assertNotIn("chunk0002", plan["translation_chunk_ids"])

    def test_alias_change_on_selected_term_needs_translation(self):
        # chunk0001 contains the source "Tai", so the term is already selected
        # before AND after the alias edit — selection alone cannot detect the
        # change. The injected term table's 别名 column changed, so term_hash
        # must flag the chunk for re-translation.
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            self._write(
                temp_dir / "glossary.json",
                json.dumps(glossary_doc(aliases=["Taig"]), ensure_ascii=False),
            )
            plan = run_state.plan(str(temp_dir))
            reasons = {
                item["chunk_id"]: item["reasons"] for item in plan["chunks"]
            }

        self.assertIn("chunk0001", plan["translation_chunk_ids"])
        self.assertNotIn("chunk0002", plan["translation_chunk_ids"])
        self.assertTrue(
            any(
                isinstance(r, dict) and r.get("code") == "glossary_term_hash_changed"
                for r in reasons["chunk0001"]
            ),
            msg=f"expected glossary_term_hash_changed, got {reasons['chunk0001']}",
        )

    def test_new_alias_that_hits_chunk_changes_term_selection(self):
        tmp = tempfile.TemporaryDirectory()
        with tmp:
            temp_dir = Path(tmp.name)
            self._write(temp_dir / "input.md", "Taig appears.\n")
            self._write(temp_dir / "chunk0001.md", "Taig appears.\n")
            self._write(temp_dir / "output_chunk0001.md", "泰格出现。\n")
            create_manifest(str(temp_dir), ["chunk0001.md"], str(temp_dir / "input.md"))
            self._write(temp_dir / "glossary.json", json.dumps(glossary_doc(), ensure_ascii=False))
            run_state.record_chunks(str(temp_dir), ["chunk0001"])

            self._write(
                temp_dir / "glossary.json",
                json.dumps(glossary_doc(aliases=["Taig"]), ensure_ascii=False),
            )
            plan = run_state.plan(str(temp_dir))

        self.assertEqual(plan["translation_chunk_ids"], ["chunk0001"])

    def test_output_hash_change_is_record_only(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001"])
            self._write(temp_dir / "output_chunk0001.md", "手工编辑。\n")
            plan = run_state.plan(str(temp_dir))

        self.assertIn("chunk0001", plan["record_only_chunk_ids"])
        self.assertNotIn("chunk0001", plan["translation_chunk_ids"])

    def test_record_writes_required_fields(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001"])
            data = run_state.load_run_state(str(temp_dir))
            record = data["chunks"]["chunk0001"]

        self.assertIn("glossary_version_used", record)
        self.assertEqual(record["entity_ids_used"], ["Tai"])
        self.assertIn("output_hash", record)

    def test_status_reports_translation_and_record_only_chunk_ids(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            os.remove(temp_dir / "output_chunk0002.md")
            st = run_state.status(str(temp_dir))

        self.assertEqual(st["source_chunks"], 2)
        self.assertEqual(st["translation_chunk_ids"], ["chunk0002"])
        self.assertEqual(st["record_only_chunk_ids"], ["chunk0001"])


class GuidanceTrackingTests(unittest.TestCase):
    _write = RunStateTests._write
    _workspace = RunStateTests._workspace

    def _recorded_workspace(self):
        tmp, temp_dir = self._workspace()
        self._write(temp_dir / "brief.md", "Narration: past tense.\n")
        run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
        return tmp, temp_dir

    def test_unchanged_guidance_reports_nothing(self):
        tmp, temp_dir = self._recorded_workspace()
        with tmp:
            plan = run_state.plan(str(temp_dir))
        self.assertEqual(plan["guidance_changed_chunk_ids"], [])
        self.assertEqual(plan["unchanged_chunk_ids"], ["chunk0001", "chunk0002"])

    def test_changed_brief_is_reported_but_not_queued_by_default(self):
        tmp, temp_dir = self._recorded_workspace()
        with tmp:
            self._write(temp_dir / "brief.md", "Narration: present tense.\n")
            plan = run_state.plan(str(temp_dir))
            status = run_state.status(str(temp_dir))
        self.assertEqual(plan["guidance_changed_chunk_ids"], ["chunk0001", "chunk0002"])
        self.assertEqual(plan["translation_chunk_ids"], [])
        self.assertEqual(status["guidance_changed"], 2)

    def test_changed_guidance_is_queued_on_request(self):
        tmp, temp_dir = self._recorded_workspace()
        with tmp:
            self._write(temp_dir / "instructions.md", "Keep honorifics.\n")
            plan = run_state.plan(str(temp_dir), retranslate_guidance_changed=True)
        self.assertEqual(plan["translation_chunk_ids"], ["chunk0001", "chunk0002"])
        reasons = [item["reasons"] for item in plan["chunks"]]
        self.assertEqual(reasons, [["guidance_changed"], ["guidance_changed"]])

    def test_records_from_before_guidance_tracking_are_left_alone(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            state = run_state.load_run_state(str(temp_dir))
            for record in state["chunks"].values():
                del record["guidance_hash_used"]
            run_state.save_run_state(str(temp_dir), state)
            self._write(temp_dir / "brief.md", "New brief.\n")
            plan = run_state.plan(str(temp_dir), retranslate_guidance_changed=True)
        self.assertEqual(plan["guidance_changed_chunk_ids"], [])
        self.assertEqual(plan["translation_chunk_ids"], [])

class PassTrackingTests(unittest.TestCase):
    _write = RunStateTests._write
    _workspace = RunStateTests._workspace
    PASSES = ["naturalness", "localization"]

    def test_fresh_record_has_no_passes_and_pass_is_recorded(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            self.assertEqual(run_state.pending_passes(str(temp_dir), self.PASSES),
                             {"naturalness": ["chunk0001", "chunk0002"], "localization": []})

            self._write(temp_dir / "output_chunk0001.md", "太一回到了家。\n")
            run_state.record_pass(str(temp_dir), "naturalness", ["chunk0001"])
            record = run_state.load_run_state(str(temp_dir))["chunks"]["chunk0001"]
            plan = run_state.plan(str(temp_dir))

        self.assertEqual(record["passes_done"], ["naturalness"])
        # The edit made by the pass is stamped, so the chunk is not "changed".
        self.assertEqual(plan["unchanged_chunk_ids"], ["chunk0001", "chunk0002"])

    def test_retranslation_resets_passes_but_an_edit_can_keep_them(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001"])
            run_state.record_pass(str(temp_dir), "naturalness", ["chunk0001"])

            run_state.record_chunks(str(temp_dir), ["chunk0001"], keep_passes=True)
            kept = run_state.load_run_state(str(temp_dir))["chunks"]["chunk0001"]["passes_done"]
            run_state.record_chunks(str(temp_dir), ["chunk0001"])
            reset = run_state.load_run_state(str(temp_dir))["chunks"]["chunk0001"]["passes_done"]

        self.assertEqual(kept, ["naturalness"])
        self.assertEqual(reset, [])

    def test_record_pass_needs_a_recorded_translation(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            with self.assertRaises(ValueError):
                run_state.record_pass(str(temp_dir), "naturalness", ["chunk0001"])

    def test_pass_does_not_hide_a_pending_glossary_change(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001", "chunk0002"])
            self._write(temp_dir / "glossary.json",
                        json.dumps(glossary_doc(target="泰"), ensure_ascii=False))
            run_state.record_pass(str(temp_dir), "naturalness", ["chunk0001"])
            plan = run_state.plan(str(temp_dir))
        self.assertEqual(plan["translation_chunk_ids"], ["chunk0001"])

    def test_records_from_before_pass_tracking_count_as_no_passes(self):
        tmp, temp_dir = self._workspace()
        with tmp:
            run_state.record_chunks(str(temp_dir), ["chunk0001"])
            state = run_state.load_run_state(str(temp_dir))
            del state["chunks"]["chunk0001"]["passes_done"]
            run_state.save_run_state(str(temp_dir), state)
            pending = run_state.pending_passes(str(temp_dir), self.PASSES)
        self.assertEqual(pending, {"naturalness": ["chunk0001"], "localization": []})

if __name__ == "__main__":
    unittest.main()
