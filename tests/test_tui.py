import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from threading import Event

from rpg.engine import Pack
from rpg.saves import Save


@unittest.skipUnless(find_spec("textual"), "Textual dependencies are optional")
class AdventureTest(unittest.IsolatedAsyncioTestCase):
    def new_game(self, pack=None, **options):
        from rpg.tui import Adventure

        path = Path(__file__).resolve().parents[1] / "packs" / "ashenfell.json"
        save = Save(Path(":memory:"))
        self.addCleanup(save.close)
        return Adventure(pack or Pack.load(path), save, **options)

    async def test_startup_animates_and_holds_for_five_seconds(self):
        from textual.widgets import Static

        from rpg.splash import Startup

        started = Event()
        release = Event()
        chosen = Event()

        class Provider:
            def preload(self):
                started.set()
                release.wait(12)

            def choose(self, question, replies):
                chosen.set()
                return "introduce"

        game = self.new_game(provider=Provider())
        async with game.run_test() as pilot:
            try:
                self.assertIsInstance(game.screen, Startup)
                first = str(game.screen.query_one("#startup-progress", Static).content)
                await pilot.pause(0.6)
                self.assertTrue(started.is_set())
                self.assertNotEqual(first, str(game.screen.query_one("#startup-progress", Static).content))
                await pilot.pause(4.0)
                self.assertIsInstance(game.screen, Startup)
                await pilot.pause(1.0)
                self.assertNotIsInstance(game.screen, Startup)
                game.ask("garrick Did you see horses?")
                await pilot.pause()
                self.assertFalse(chosen.is_set())
                release.set()
                await game.dialogue_worker.wait()
                self.assertTrue(chosen.is_set())
                self.assertEqual(game.state.turn, 1)
            finally:
                release.set()

    async def test_invalid_model_reply_falls_back_without_sending_locked_dialogue(self):
        class Provider:
            def choose(self, question, replies):
                self.question = question
                self.replies = replies
                return "transfer_key"

        provider = Provider()
        game = self.new_game(provider=provider, show_startup=False)
        async with game.run_test() as pilot:
            game.ask("garrick Where is the merchant?")
            await game.dialogue_worker.wait()
            await pilot.pause()
            self.assertEqual(provider.question, "Where is the merchant?")
            self.assertEqual(set(provider.replies), {"introduce", "unsure", "topic_help"})
            self.assertEqual(game.state.flags, {"horses"})
            self.assertEqual(game.state.inventory, set())
            self.assertEqual(game.state.turn, 1)

    async def test_verified_voice_changes_saved_text_and_preserves_authored_turn(self):
        class Provider:
            def choose(self, question, replies, *, prompt):
                return "introduce"

            def rewrite(self, question, evidence, npc, voice, protected, facts, sources):
                self.evidence = evidence
                self.facts = facts
                self.sources = sources
                return "Horses down by the river last night. Heard them myself."

        provider = Provider()
        game = self.new_game(provider=provider, character_voice=True, show_startup=False)
        async with game.run_test():
            game.ask("garrick What did you hear?")
            await game.dialogue_worker.wait()
            self.assertIn("I heard horses near the river", provider.evidence)
            self.assertIn("When: last night", provider.facts[0])
            self.assertEqual([(entry.id, entry.certainty) for entry in provider.sources], [("horses", "firsthand")])
            self.assertEqual(game.state.flags, {"horses"})
            self.assertFalse(game.state.inventory)
            self.assertTrue(game.save.recent_events(game.state.turn)[0][2].startswith("Garrick: Horses down"))

    async def test_lockbox_topic_does_not_add_merchant_testimony(self):
        class Provider:
            def choose(self, question, replies, *, prompt):
                self.replies = replies
                return "topic_lockbox"

            def rewrite(self, question, evidence, npc, voice, protected, facts, sources):
                return evidence

        from rpg.engine import Command

        provider = Provider()
        game = self.new_game(provider=provider, character_voice=True, show_startup=False)
        async with game.run_test():
            game.apply_command(Command("move", "river"))
            game.ask("mara Is there a lockbox here?")
            await game.dialogue_worker.wait()
            self.assertNotIn("topic_cellar_key", provider.replies)
            self.assertIn("topic_locked_door", provider.replies)
            self.assertNotIn("topic_open_door", provider.replies)
            self.assertEqual(game.state.turn, 1)
            self.assertNotIn("closed_road", game.state.flags)

    async def test_talk_opens_conversation_and_followup_reuses_context(self):
        from textual.widgets import Input

        from rpg.tui import Conversation

        class Provider:
            def choose(self, question, replies, *, prompt, previous=None):
                self.calls.append((question, previous))
                return "introduce" if previous is None else "unsure"

            def rewrite(self, question, evidence, npc, voice, protected, facts, sources):
                return evidence

            calls = []

        provider = Provider()
        game = self.new_game(provider=provider, character_voice=True, show_startup=False)
        async with game.run_test(size=(90, 28)) as pilot:
            game.query_one("#command", Input).value = "talk garrick"
            await pilot.press("enter")
            self.assertIsInstance(game.screen, Conversation)
            self.assertEqual(game.state.turn, 0)
            await pilot.click("#topics", offset=(3, 1))
            await game.dialogue_worker.wait()
            self.assertEqual(game.state.flags, {"horses"})
            game.screen.query_one("#question", Input).value = "How many were there?"
            await pilot.press("enter")
            await game.dialogue_worker.wait()
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(provider.calls[0][0], "How many were there?")
            self.assertEqual(provider.calls[0][1]["question"], "What did you hear by the river?")
            self.assertEqual(game.state.turn, 1)
            await pilot.press("escape")
            self.assertNotIsInstance(game.screen, Conversation)
            await pilot.click("#local-actions", offset=(3, 2))
            self.assertIsInstance(game.screen, Conversation)
            self.assertTrue(any("How many were there?" in line.plain for line in game.screen.history))

    async def test_scripted_topic_click_and_transcript_reflow(self):
        from rich.text import Text
        from textual.widgets import Input, OptionList, Static

        from rpg.engine import Command
        from rpg.terminal_art import TerminalArt

        game = self.new_game(show_startup=False)
        game.pack.portraits["garrick"] = TerminalArt("Portrait of Garrick", ("  **  ",) * 10)
        async with game.run_test(size=(80, 24)) as pilot:
            game.dispatch(Command("chat", "garrick"))
            await pilot.pause()
            topics = game.screen.query_one("#topics", OptionList)
            self.assertEqual(topics.option_count, 2)
            self.assertGreaterEqual(topics.size.height, 2)
            topics.highlighted = 1
            topics.focus()
            await pilot.press("enter")
            transcript = game.screen.query_one("#transcript", Static)
            self.assertIn("show the merchant trusted me", transcript.content.plain)
            self.assertFalse(game.state.flags)
            self.assertTrue(game.screen.query_one("#question", Input).has_focus)

            game.screen.write(Text("A long reply with more than one line of text. " * 8))
            await pilot.pause()
            wide_height = transcript.size.height
            self.assertGreater(wide_height, 3)
            await pilot.resize_terminal(58, 22)
            await pilot.pause()
            self.assertGreater(transcript.size.height, wide_height)
            exchanges = game.screen.query_one("#exchanges")
            self.assertLessEqual(exchanges.virtual_size.width, exchanges.scrollable_content_region.width)

    async def test_evidence_board_labels_guess_and_opens_local_witness_question(self):
        from textual.widgets import Button, Input, RichLog

        from rpg.engine import Command
        from rpg.tui import Conversation, EvidenceBoard

        game = self.new_game(provider=object(), character_voice=True, show_startup=False)
        async with game.run_test(size=(80, 24)) as pilot:
            game.apply_command(Command("move", "river"))
            game.apply_command(Command("talk", "mara"))
            game.apply_command(Command("move", "inn"))
            await pilot.press("f3")
            self.assertIsInstance(game.screen, EvidenceBoard)
            board = game.screen.query_one("#clues", RichLog)
            text = " ".join(line.text for line in board.lines)
            self.assertIn("Testimony · Guess", text)
            self.assertIn("Source  Mara", text)
            self.assertIn("River Landing", text)
            self.assertTrue(game.screen.query_one("#evidence-ask", Button).disabled)
            await pilot.press("escape")
            game.apply_command(Command("move", "river"))
            before = game.state
            await pilot.press("f3")
            await pilot.click("#evidence-ask")
            self.assertIsInstance(game.screen, Conversation)
            self.assertEqual(game.screen.npc, "mara")
            self.assertEqual(game.screen.query_one("#question", Input).value,
                             "Which road do you think the merchant took?")
            self.assertEqual(game.state, before)

    async def test_scripted_conversation_shows_evidence_and_board_follows_link(self):
        from textual.widgets import RichLog, Static

        from rpg.engine import Command
        from rpg.tui import Conversation, EvidenceBoard, PresentEvidence

        game = self.new_game(show_startup=False)
        async with game.run_test(size=(90, 28)) as pilot:
            for verb, target in [
                ("move", "river"), ("talk", "mara"), ("move", "watch"),
                ("inspect", "log"), ("move", "river"),
            ]:
                game.apply_command(Command(verb, target))
            game.dispatch(Command("chat", "mara"))
            await pilot.pause()
            self.assertIsInstance(game.screen, Conversation)
            await pilot.click("#show-evidence")
            self.assertIsInstance(game.screen, PresentEvidence)
            await pilot.press("enter")
            self.assertIn("mara_retraction", game.state.flags)
            self.assertIn("The patrol log", str(game.screen.query_one("#witness-memory", Static).content))
            await pilot.press("escape", "f3")
            self.assertIsInstance(game.screen, EvidenceBoard)
            await pilot.click("#evidence-compare", offset=(4, 1))
            await pilot.pause()
            board = game.screen.query_one("#clues", RichLog)
            self.assertIn("North gate patrol log", " ".join(line.text for line in board.lines))

    async def test_character_board_groups_discovered_clues_by_person(self):
        from textual.widgets import Button, OptionList, RichLog

        from rpg.engine import Command
        from rpg.tui import CharacterBoard, Conversation

        game = self.new_game(provider=object(), character_voice=True, show_startup=False)
        async with game.run_test(size=(80, 24)) as pilot:
            game.apply_command(Command("inspect", "letter"))
            game.apply_command(Command("move", "river"))
            game.apply_command(Command("talk", "mara"))
            before = game.state
            await pilot.press("f6")
            self.assertIsInstance(game.screen, CharacterBoard)
            board = game.screen.query_one("#character-details", RichLog)
            text = " ".join(line.text for line in board.lines)
            self.assertIn("The Crooked Lantern", text)
            self.assertIn("The burned letter", text)
            self.assertNotIn("Horses by the river", text)
            self.assertTrue(game.screen.query_one("#character-talk", Button).disabled)
            game.screen.query_one("#character-list", OptionList).focus()
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            text = " ".join(line.text for line in board.lines)
            self.assertIn("River Landing · Here now", text)
            self.assertIn("The north-road theory · Guess", text)
            self.assertNotIn("The burned letter", text)
            await pilot.click("#character-talk")
            self.assertIsInstance(game.screen, Conversation)
            self.assertEqual(game.screen.npc, "mara")
            self.assertEqual(game.state, before)

    async def test_can_cancel_dialogue_and_open_map_while_model_waits(self):
        release = Event()
        started = Event()

        class Provider:
            def choose(self, question, replies):
                started.set()
                release.wait(5)
                return "introduce"

        game = self.new_game(provider=Provider(), show_startup=False)
        async with game.run_test() as pilot:
            try:
                game.ask("garrick Did you see horses?")
                await pilot.press("f2")
                self.assertTrue(started.is_set())
                self.assertEqual(game.screen.__class__.__name__, "TravelMap")
                await pilot.press("escape", "escape")
                self.assertTrue(game.dialogue_worker.is_cancelled)
                self.assertEqual(game.state.turn, 0)
            finally:
                release.set()

    async def test_map_generates_a_graph_without_coordinates(self):
        from textual.containers import ScrollableContainer
        from textual.widgets import Static

        from rpg.tui import TravelMap

        path = Path(__file__).resolve().parents[1] / "packs" / "ashenfell.json"
        pack = Pack.load(path)
        pack = replace(pack, locations={
            key: {field: value for field, value in location.items() if field not in {"map", "map_label"}}
            for key, location in pack.locations.items()
        })
        game = self.new_game(pack, show_startup=False)
        async with game.run_test(size=(40, 18)) as pilot:
            await pilot.press("f2")
            graph = game.screen.query_one("#spatial-map", Static).content.plain
            self.assertIn("[@ " + pack.locations["inn"]["name"] + "]", graph.splitlines()[0])
            self.assertTrue(any("? River Landing" in row and "? Village Forge" in row
                                for row in graph.splitlines()))
            self.assertIn("? " + pack.locations["cellar"]["name"], graph.splitlines()[-1])
            self.assertIn("─", graph)
            self.assertIn("│", graph)
            self.assertNotIn("×", graph)

            viewport = game.screen.query_one("#map-scroll", ScrollableContainer)
            self.assertIs(game.screen.focused, viewport)
            await pilot.press("right", "down")
            self.assertGreater(viewport.scroll_target_x, 0)
            self.assertGreater(viewport.scroll_target_y, 0)

            async def click_location(key):
                screen = game.screen
                self.assertIsInstance(screen, TravelMap)
                region = screen.nodes[key]
                scroll = screen.query_one("#map-scroll", ScrollableContainer)
                scroll.scroll_to_region(region, animate=False, immediate=True)
                await pilot.pause()
                await pilot.click("#spatial-map", offset=(region.x + 1, region.y))

            await click_location("cellar")
            self.assertEqual(game.state.location, "inn")
            self.assertIn("can't reach", str(game.screen.query_one("#map-feedback", Static).content))
            await click_location("river")
            self.assertEqual(game.state.location, "river")
            await pilot.press("f2")
            graph = game.screen.query_one("#spatial-map", Static).content.plain
            self.assertIn("● " + pack.locations["inn"]["name"], graph)
            self.assertIn("@ " + pack.locations["river"]["name"], graph)
            self.assertIn("×", graph)
            await click_location("cellar")
            self.assertEqual(game.state.location, "river")
            self.assertIn("locked", str(game.screen.query_one("#map-feedback", Static).content))
            await pilot.press("tab", "shift+tab", "enter")
            self.assertEqual(game.state.location, "inn")

    async def test_keyboard_puzzle_route_and_evidence(self):
        from textual.widgets import Input, RichLog, Static

        from rpg.tui import EvidenceBoard, GameComplete, Lockbox, TravelMap

        game = self.new_game(show_startup=False)

        async with game.run_test(size=(64, 22)) as pilot:
            async def submit(text):
                field = game.query_one(Input)
                field.focus()
                field.value = text
                await pilot.press("enter")

            await pilot.press("m", "o", "v", "right")
            self.assertEqual(game.query_one(Input).value, "move river")
            await pilot.click("#views", offset=(3, 1))
            self.assertIsInstance(game.screen, TravelMap)
            await pilot.pause()
            landing = game.screen.nodes["river"]
            await pilot.click("#spatial-map", offset=(landing.x + 2, landing.y))
            self.assertEqual(game.state.location, "river")
            await pilot.press("f2")
            spatial = str(game.screen.query_one("#spatial-map", Static).content)
            self.assertIn("@ Landing", spatial)
            self.assertIn("● Inn", spatial)
            self.assertIn("×", spatial)
            await pilot.press("escape")
            await submit("talk mara")
            await pilot.press("up")
            self.assertEqual(game.query_one(Input).value, "talk mara")
            await submit("report mara")
            self.assertNotIsInstance(game.screen, GameComplete)

            await submit("try lockbox")
            self.assertIsInstance(game.screen, Lockbox)
            before = game.state
            await pilot.press("home", "enter", "enter", "enter", "f5")
            self.assertIsInstance(game.screen, Lockbox)
            self.assertIn("combination didn't match", str(game.screen.query_one("#lock-feedback", Static).content))
            self.assertEqual(game.state, before)
            await pilot.click("#reset-lock")
            await pilot.press("end", "enter", "up", "enter", "home", "enter", "f5")
            self.assertEqual(game.state.inventory, {"spare_key"})

            await submit("open cellar")
            await submit("move cellar")
            await submit("inspect ledger")
            await pilot.press("f3")
            self.assertIsInstance(game.screen, EvidenceBoard)
            board = game.screen.query_one(RichLog)
            lines = " ".join(line.text for line in board.lines)
            self.assertIn("Testimony", lines)
            await pilot.press("down")
            lines = " ".join(line.text for line in board.lines)
            self.assertIn("Documented evidence", lines)
            self.assertIn("Merchant's ledger", lines)
            await pilot.press("escape")
            await submit("move river")
            await submit("report mara")
            self.assertIn(game.pack.goal, game.state.flags)
            self.assertEqual(game.save.load_or_start(game.pack), game.state)
            self.assertIsInstance(game.screen, GameComplete)
            self.assertEqual(str(game.screen.query_one("#completion-title", Static).content), "GAME COMPLETE")
            self.assertIn("Mara reads the ledger", str(game.screen.query_one("#completion-message", Static).content))
            await pilot.click("#close-completion")
            self.assertNotIsInstance(game.screen, GameComplete)
            self.assertIn("Game complete", str(game.query_one("#status", Static).content))
            await pilot.press("f3")
            self.assertIsInstance(game.screen, EvidenceBoard)

    @unittest.skipUnless(find_spec("PIL"), "Pillow is optional for text-only authoring")
    async def test_authored_art_and_timeline_render_in_the_game(self):
        from textual.widgets import OptionList, RichLog, Static

        from rpg.authoring import load_project
        from rpg.engine import Command
        from rpg.tui import Adventure, Conversation, Lockbox

        project = Path(__file__).resolve().parents[1] / "authoring_examples/lantern_at_low_tide.json"
        pack = load_project(project, variant="timeline").pack
        save = Save(Path(":memory:"))
        self.addCleanup(save.close)
        game = Adventure(pack, save, provider=object(), show_startup=False)
        async with game.run_test(size=(66, 23)) as pilot:
            story = game.query_one("#story", RichLog)
            self.assertGreaterEqual(len(story.lines), len(pack.scenes["quay"].ascii_rows))
            game.dispatch(Command("talk", "lysa"))
            await pilot.pause()
            self.assertIsInstance(game.screen, Conversation)
            self.assertIsNotNone(game.screen.query_one("#portrait", Static).content)
            await pilot.press("escape")
            game.apply_command(Command("move", "signal_hut"))
            game.dispatch(Command("try", "timeline"))
            await pilot.pause()
            self.assertIsInstance(game.screen, Lockbox)
            self.assertEqual(game.screen.view["title"], "Harbor warning timeline")
            self.assertEqual(game.screen.query_one(OptionList).option_count, 3)
            await pilot.press("end", "enter", "up", "enter", "home", "enter", "f5")
            self.assertIn("box_open", game.state.flags)
            self.assertNotIsInstance(game.screen, Lockbox)
