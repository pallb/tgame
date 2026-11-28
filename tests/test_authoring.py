import copy
import json
import unittest
from importlib.util import find_spec
from pathlib import Path

from rpg.authoring import compile_project, load_project
from rpg.engine import Command


class AuthoringTest(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).resolve().parents[1] / "authoring_examples" / "lantern_at_low_tide.json"
        self.fixture = fixture
        self.project = json.loads(fixture.read_text(encoding="utf-8"))
        self.project.pop("art", None)

    def test_compiles_new_pack_and_author_playtests(self):
        self.project["locations"][0]["author_note"] = "Private location note."
        self.project["actions"][0]["author_note"] = "Private action note."
        build = compile_project(self.project)
        self.assertNotIn("author_note", build.data["locations"]["quay"])
        self.assertNotIn("author_note", build.data["rules"][0])
        self.assertEqual(set(build.routes), {"shortest", "witness", "puzzle"})
        self.assertEqual(len(build.pack.locations), 3)
        self.assertEqual(len(build.pack.characters()), 2)
        self.assertNotIn("brief", build.data)
        self.assertNotIn("playtests", build.data)
        self.assertEqual(build.pack.evidence(build.pack.start_state()), [])
        for name, route in build.routes.items():
            with self.subTest(route=name):
                state = build.pack.start_state()
                for command in route:
                    result = build.pack.step(state, command)
                    self.assertTrue(result.accepted, result.message)
                    state = result.state
                self.assertTrue({"resolved", "bell_call", "signal_log"} <= state.flags)
        self.assertIn(Command("solve", "wave star shell"), build.routes["puzzle"])
        self.assertIn(Command("show", "oren"), build.routes["witness"])

    def test_invalid_references_and_puzzles(self):
        invalid_puzzle = copy.deepcopy(self.project)
        invalid_puzzle["puzzles"][0]["sequence"] = ["wave", "wrong", "shell"]
        with self.assertRaisesRegex(ValueError, "Incompatible symbol puzzle"):
            compile_project(invalid_puzzle)
        self.project["locations"][0]["exits"].append("missing_room")
        with self.assertRaisesRegex(ValueError, "unknown location"):
            compile_project(self.project)

    def test_detects_circular_gate_and_unreachable_clue(self):
        self.project["gates"][0]["requires"] = "signal_log"
        with self.assertRaisesRegex(ValueError, "Unreachable mandatory clues: signal_log.*possible circular gates"):
            compile_project(self.project)

    def test_playtest_must_complete_the_mystery(self):
        self.project["playtests"]["witness"].pop()
        with self.assertRaisesRegex(ValueError, "did not finish"):
            compile_project(self.project)

    def test_compiler_preserves_investigation_fields(self):
        self.project["locations"][0].update(map=[0, 0], map_label="Quay")
        self.project["clues"][1]["links"] = {"signal_log": "supports"}
        self.project["actions"][1]["accepts_evidence"] = ["tide_chart"]
        self.project["actions"][1]["after"] = {"bell_call": "Oren heard the bell too and unlocks the door."}
        pack = compile_project(self.project).pack
        state = pack.start_state()
        for command in (Command("talk", "lysa"), Command("inspect", "tide_chart"), Command("move", "signal_hut")):
            turn = pack.step(state, command)
            self.assertTrue(turn.accepted)
            state = turn.state
        self.assertEqual(pack.locations["quay"]["map_label"], "Quay")
        self.assertEqual(pack.facts["tide_chart"].links, (("signal_log", "supports"),))
        self.assertEqual(pack.related_evidence(state, pack.facts["tide_chart"]), [])
        result = pack.step(state, Command("present", "oren tide_chart"))
        self.assertTrue(result.accepted)
        self.assertEqual(result.state.presentations[-1].evidence, "tide_chart")
        self.assertIn("heard the bell too", result.message)

    def test_compiler_preserves_dialogue_topics_and_question_aliases(self):
        from rpg.dialogue import available_replies, match_question

        character = self.project["characters"][0]
        character["opening_aliases"] = ["bell"]
        character["topics"] = {
            "warning": {
                "question": "Were you worried?",
                "aliases": ["What's wrong?"],
                "reply": "I thought we might be in for trouble.",
                "requires_flags": ["bell_call"],
            }
        }
        pack = compile_project(self.project).pack
        npc = character["id"]
        state = pack.start_state()
        turn = pack.step(state, Command("talk", npc))
        before = available_replies(pack, state, npc, turn.message)
        after = available_replies(pack, turn.state, npc, turn.message)
        self.assertEqual(match_question(npc, "Bell?", before, pack), "introduce")
        self.assertIsNone(match_question(npc, "What’s wrong?", before, pack))
        self.assertEqual(match_question(npc, "What’s wrong?", after, pack), "topic_warning")

    def test_timeline_variant_uses_each_card_once_and_has_own_save_identity(self):
        build = compile_project(self.project, variant="timeline")
        self.assertNotEqual(build.pack.id, self.project["id"])
        self.assertEqual(build.pack.puzzle_views["signal_hut"]["title"], "Harbor warning timeline")
        self.assertIn(Command("solve", "surge blackout bell"), build.routes["puzzle"])
        self.project["puzzle_variants"]["timeline"]["puzzles"][0]["sequence"] = ["surge", "surge", "bell"]
        with self.assertRaisesRegex(ValueError, "Incompatible timeline"):
            compile_project(self.project, variant="timeline")

    @unittest.skipUnless(find_spec("PIL"), "Pillow is optional for text-only authoring")
    def test_images_bake_with_ascii_fallback_and_no_source_paths(self):
        project = json.loads(self.fixture.read_bytes())
        art = {entry["id"]: entry for entry in project["art"]}
        art["quay_at_dusk"]["style"] = "color"
        art["oren_portrait"]["style"] = "classic"
        build = compile_project(project, root=self.fixture.parent)
        self.assertEqual(build.data["portraits"]["lysa"], "lysa_portrait")
        self.assertEqual(len(build.pack.scenes["quay"].ascii_rows), art["quay_at_dusk"]["height"])
        self.assertTrue(build.pack.scenes["quay"].palette)
        self.assertFalse(build.pack.portraits["oren"].palette)
        self.assertNotIn(".png", json.dumps(build.data))
        self.assertFalse(load_project(self.fixture, no_art=True).pack.scenes)
        art["oren_portrait"]["source"] = None
        partial = compile_project(project, root=self.fixture.parent)
        self.assertIn("lysa", partial.pack.portraits)
        self.assertNotIn("oren", partial.pack.portraits)
        self.assertNotIn("oren_portrait", partial.data["assets"])
