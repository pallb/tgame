import json
from dataclasses import dataclass, replace
from pathlib import Path

from .terminal_art import TerminalArt


CERTAINTY_LABELS = {
    "guess": "Guess",
    "firsthand": "Firsthand account",
    "reported": "Reported account",
    "recorded": "Documented evidence",
}


@dataclass(frozen=True)
class Evidence:
    id: str
    title: str
    kind: str
    text: str
    certainty: str | None
    source: str | None
    location: str | None
    witness: str | None
    question: str | None
    subjects: frozenset[str]
    links: tuple[tuple[str, str], ...]

    @property
    def certainty_label(self) -> str:
        return CERTAINTY_LABELS.get(self.certainty, "Certainty unspecified")


@dataclass(frozen=True)
class Command:
    verb: str
    target: str


@dataclass(frozen=True)
class Character:
    id: str
    name: str
    locations: tuple[str, ...]


@dataclass(frozen=True)
class Presentation:
    npc: str
    evidence: str
    turn: int


@dataclass(frozen=True)
class State:
    location: str
    flags: frozenset[str] = frozenset()
    inventory: frozenset[str] = frozenset()
    turn: int = 0
    presentations: tuple[Presentation, ...] = ()


@dataclass(frozen=True)
class Turn:
    state: State
    message: str
    accepted: bool


@dataclass(frozen=True)
class Rule:
    location: str
    command: Command
    message: str
    requires: frozenset[str]
    needs_items: frozenset[str]
    needs_any_item: frozenset[str]
    sets: frozenset[str]
    gives: frozenset[str]
    consumes: frozenset[str]
    once: str | None
    blocked: str
    accepts_evidence: frozenset[str]
    after: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Pack:
    id: str
    version: int
    title: str
    start: str
    goal: str
    locations: dict
    facts: dict[str, Evidence]
    items: dict
    rules: dict[tuple[str, Command], Rule]
    gates: dict[tuple[str, str], str]
    puzzle_symbols: dict[str, tuple[str, ...]]
    dialogue_style: dict
    puzzle_views: dict[str, dict]
    portraits: dict[str, TerminalArt]
    scenes: dict[str, TerminalArt]

    @classmethod
    def load(cls, path: Path) -> "Pack":
        return cls.from_data(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def from_data(cls, data: dict) -> "Pack":
        if data["schema"] != 1:
            raise ValueError("Unsupported pack schema")
        locations = data["locations"]
        facts = {}
        for key, entry in data["facts"].items():
            certainty = entry.get("certainty")
            location = entry.get("location")
            witness = entry.get("witness")
            question = entry.get("question")
            if certainty is not None and certainty not in CERTAINTY_LABELS:
                raise ValueError(f"Unknown certainty for evidence {key}")
            if location is not None and location not in locations:
                raise ValueError(f"Unknown source location for evidence {key}")
            if (witness or question) and not (witness and question and location):
                raise ValueError(f"Evidence {key} needs a witness, question and source location to link a conversation")
            facts[key] = Evidence(key, entry.get("title", key.replace("_", " ").capitalize()),
                                  entry["kind"], entry["text"], certainty, entry.get("source"),
                                  location, witness, question, frozenset(entry.get("subjects", [])),
                                  tuple(entry.get("links", {}).items()))
        items = data["items"]
        flags = set(data["flags"]) | facts.keys()
        if data["start"] not in locations or data["goal"] not in flags:
            raise ValueError("Invalid start or goal")
        map_points = set()
        for location in locations.values():
            if set(location["exits"]) - locations.keys():
                raise ValueError("Exit references an unknown location")
            if "map" in location:
                point = location["map"]
                if (not isinstance(point, list) or len(point) != 2
                        or any(type(value) is not int or value < 0 for value in point)
                        or tuple(point) in map_points):
                    raise ValueError("Map coordinates must be unique pairs of nonnegative integers")
                map_points.add(tuple(point))
        gates = {}
        for gate in data.get("gates", []):
            source, destination = edge = gate["from"], gate["to"]
            flag = gate["requires"]
            if (edge in gates or source not in locations
                    or destination not in locations[source]["exits"] or flag not in flags):
                raise ValueError(f"Invalid or duplicate gate {edge}")
            gates[edge] = flag
        rules = {}
        granted_items = set()
        for entry in data["rules"]:
            rule = Rule(
                location=entry["location"],
                command=Command(entry["verb"], entry["target"]),
                message=entry["message"],
                **{field: frozenset(entry.get(field, [])) for field in
                   ("requires", "needs_items", "needs_any_item", "sets", "gives", "consumes")},
                once=entry.get("once"),
                blocked=entry.get("blocked", "You can't do that yet."),
                accepts_evidence=frozenset(entry.get("accepts_evidence", [])),
                after=tuple(entry.get("after", {}).items()),
            )
            key = rule.location, rule.command
            if key in rules or rule.location not in locations or rule.command.verb == "move":
                raise ValueError(f"Invalid or duplicate rule {key}")
            if (rule.requires | rule.sets) - flags:
                raise ValueError(f"Unknown flag in rule {key}")
            if any(flag not in flags for flag, _ in rule.after):
                raise ValueError(f"Unknown conditional reply flag in rule {key}")
            if rule.accepts_evidence and (rule.command.verb != "show" or rule.accepts_evidence - facts.keys()):
                raise ValueError(f"Invalid evidence presentation rule {key}")
            if (rule.needs_items | rule.needs_any_item | rule.gives | rule.consumes) - items.keys():
                raise ValueError(f"Unknown item in rule {key}")
            if rule.once is not None and rule.once not in rule.sets:
                raise ValueError(f"One-time rule must set its own marker {key}")
            if rule.gives and (rule.once is None or granted_items & rule.gives or any(
                items[item]["source"] != rule.command.target for item in rule.gives
            )):
                raise ValueError(f"Item grants require a one-time rule at the item's source {key}")
            granted_items.update(rule.gives)
            rules[key] = rule
        for evidence in facts.values():
            if evidence.witness and (evidence.location, Command("talk", evidence.witness)) not in rules:
                raise ValueError(f"No conversation at the source of evidence {evidence.id}")
        characters = {command.target for _, command in rules if command.verb == "talk"}
        for evidence in facts.values():
            if not evidence.subjects <= characters:
                raise ValueError(f"Unknown character in evidence {evidence.id}")
            if any(target not in facts or target == evidence.id
                   or relation not in ("supports", "challenges", "related", "unresolved")
                   for target, relation in evidence.links):
                raise ValueError(f"Invalid evidence link in {evidence.id}")
        assets = {key: TerminalArt.from_data(value) for key, value in data.get("assets", {}).items()}
        portraits = {npc: assets[key] for npc, key in data.get("portraits", {}).items()}
        scenes = {location: assets[key] for location, key in data.get("scenes", {}).items()}
        if portraits.keys() - characters or scenes.keys() - locations.keys():
            raise ValueError("Terminal art refers to an unknown character or location.")
        return cls(data["id"], data["version"], data["title"], data["start"],
                   data["goal"], locations, facts, items, rules, gates,
                   {location: tuple(symbols) for location, symbols in data.get("puzzle_symbols", {}).items()},
                   data.get("dialogue_style", {}), data.get("puzzle_views", {}), portraits, scenes)

    def start_state(self) -> State:
        return State(self.start)

    def map_connections(self, visited: frozenset[str] | None = None) -> dict[str, tuple[str, ...]]:
        """List every location and its exits, optionally filtering to revealed routes."""
        return {
            source: tuple(destination for destination in location["exits"]
                          if visited is None or source in visited or destination in visited)
            for source, location in self.locations.items()
        }

    def journal(self, state: State) -> list[str]:
        return [f"{entry.kind}: {entry.text}" for entry in self.evidence(state)]

    def evidence(self, state: State) -> list[Evidence]:
        return [fact for key, fact in self.facts.items() if key in state.flags]

    def characters(self) -> list[Character]:
        locations_by_npc: dict[str, list[str]] = {}
        for location, command in self.rules:
            if command.verb == "talk":
                locations_by_npc.setdefault(command.target, []).append(location)
        return [
            Character(npc, self.dialogue_style.get(npc, {}).get("name", npc.title()), tuple(locations))
            for npc, locations in locations_by_npc.items()
        ]

    def character_evidence(self, state: State, npc: str) -> list[Evidence]:
        return [entry for entry in self.evidence(state) if entry.witness == npc or npc in entry.subjects]

    def related_evidence(self, state: State, entry: Evidence) -> list[tuple[str, Evidence]]:
        if entry.id not in state.flags:
            return []
        return [(relation, self.facts[key]) for key, relation in entry.links if key in state.flags]

    def presentable(self, state: State, npc: str) -> list[Evidence]:
        rule = self.rules.get((state.location, Command("show", npc)))
        if rule is None or rule.once in state.flags:
            return []
        return [entry for entry in self.evidence(state) if entry.id in rule.accepts_evidence
                and self.step(state, Command("present", f"{npc} {entry.id}")).accepted]

    def step(self, state: State, command: Command) -> Turn:
        if command.verb == "move":
            if command.target not in self.locations[state.location]["exits"]:
                return Turn(state, "You can't reach that location from here.", False)
            gate = self.gates.get((state.location, command.target))
            if gate is not None and gate not in state.flags:
                return Turn(state, "The way is locked.", False)
            return Turn(replace(state, location=command.target, turn=state.turn + 1),
                        self.locations[command.target]["description"], True)

        presentation = None
        if command.verb == "present":
            npc, separator, evidence = command.target.partition(" ")
            if not separator or evidence not in self.facts or evidence not in state.flags:
                return Turn(state, "Choose a clue you have already discovered.", False)
            command = Command("show", npc)
            rule = self.rules.get((state.location, command))
            if rule is None or evidence not in rule.accepts_evidence:
                return Turn(state, "That person can't use this clue here.", False)
            presentation = Presentation(npc, evidence, state.turn + 1)

        rule = self.rules.get((state.location, command))
        if rule is None:
            if command.verb == "solve" and state.location in self.puzzle_symbols:
                message = self.puzzle_views.get(state.location, {}).get(
                    "wrong_order", "The lockbox stays shut. That combination didn't match."
                )
                return Turn(state, message, False)
            return Turn(state, "That action isn't available here.", False)
        if rule.once in state.flags:
            return Turn(state, "You've already done that.", False)
        if (not rule.requires <= state.flags
                or not (rule.needs_items | rule.consumes) <= state.inventory
                or (rule.needs_any_item and not rule.needs_any_item & state.inventory)
                or (rule.accepts_evidence and not rule.accepts_evidence & state.flags)):
            return Turn(state, rule.blocked, False)
        updated = replace(state, flags=state.flags | rule.sets,
                          inventory=(state.inventory - rule.consumes) | rule.gives, turn=state.turn + 1)
        if presentation is None and rule.accepts_evidence:
            evidence = min(rule.accepts_evidence & state.flags)
            presentation = Presentation(command.target, evidence, updated.turn)
        if presentation:
            updated = replace(updated, presentations=state.presentations + (presentation,))
        message = next((line for flag, line in rule.after if flag in state.flags), rule.message)
        return Turn(updated, message, True)
