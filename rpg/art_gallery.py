"""Interactive terminal art preview for an author project's image entries."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.message import Message
from textual.widgets import Button, Footer, OptionList, Static

from .authoring import art_options, art_source
from .terminal_art import ART_STYLES, TerminalArt, convert_image
from .tui import art_render


class StylePreview(Vertical):
    DEFAULT_CSS = """
    StylePreview { height: 1fr; min-height: 0; }
    #gallery { height: 1fr; }
    #styles { width: 24; max-width: 40%; height: 1fr; border-right: solid #49644c; }
    #preview-area { width: 1fr; height: 1fr; padding: 0 1; }
    #style-description { height: auto; color: #a5c3a8; padding-bottom: 1; }
    #preview-scroll { height: 1fr; }
    #preview-picture { height: auto; }
    .preview-actions { height: 3; padding: 0 1; }
    .preview-actions Button { width: auto; margin-right: 1; }
    """

    class StyleChosen(Message):
        def __init__(self, style: str):
            super().__init__()
            self.style = style

    def __init__(self, artworks=None, current=None):
        super().__init__()
        self.artworks: dict[str, TerminalArt] = artworks or {}
        self.style_ids = list(self.artworks)
        self.current = current
        self.selected = current
        self.ascii_only = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="gallery"):
            yield OptionList(id="styles")
            with Vertical(id="preview-area"):
                yield Static(id="style-description")
                with ScrollableContainer(id="preview-scroll"):
                    yield Static(id="preview-picture")
        with Horizontal(classes="preview-actions"):
            yield Button("Use this style", id="use-style", variant="primary")
            yield Button("View ASCII fallback", id="toggle-ascii")

    def on_mount(self):
        self.load(self.artworks, self.current)

    def load(self, artworks, current, *, hint="Choose an image to preview its terminal styles."):
        self.artworks, self.current, self.selected = artworks, current, current
        self.style_ids = list(artworks)
        menu = self.query_one("#styles", OptionList)
        menu.set_options([Text(ART_STYLES[style][0] + ("  •" if style == current else ""))
                          for style in self.style_ids])
        for button in self.query(Button):
            button.disabled = current is None
        if current is None:
            self.query_one("#style-description", Static).update(hint)
            self.query_one("#preview-picture", Static).update("")
        else:
            menu.highlighted = self.style_ids.index(current)
            self.show_preview()

    def show_preview(self):
        picture = self.query_one("#preview-picture", Static)
        art = self.artworks[self.selected]
        width = len(art.ascii_rows[0])
        picture.styles.width = width
        picture.update(art_render(art, width, color=not self.ascii_only))
        self.query_one("#style-description", Static).update(Text(ART_STYLES[self.selected][1]))

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted):
        if event.option_index != event.option_list.highlighted or event.option_index >= len(self.style_ids):
            return
        self.selected = self.style_ids[event.option_index]
        self.show_preview()

    @on(Button.Pressed)
    def handle_preview_button(self, event):
        event.stop()
        if event.button.id == "use-style":
            self.post_message(self.StyleChosen(self.selected))
        if event.button.id == "toggle-ascii":
            self.ascii_only = not self.ascii_only
            event.button.label = "View chosen style" if self.ascii_only else "View ASCII fallback"
            self.show_preview()


class ArtGallery(App[str | None]):
    BINDINGS = [
        Binding("ctrl+s", "use_style", "Use style", priority=True),
        Binding("escape", "cancel", "Cancel", priority=True),
    ]
    CSS = """
    Screen { background: #111813; color: #e2e5d9; }
    #art-title { padding: 0 1; height: auto; color: #e4bd73; background: #25372a; }
    Footer { background: #25372a; }
    """

    def __init__(self, asset: str, artworks: dict[str, TerminalArt], current: str):
        super().__init__()
        self.asset = asset
        self.preview = StylePreview(artworks, current)

    @property
    def selected(self):
        return self.preview.selected

    def compose(self) -> ComposeResult:
        yield Static(Text(f"Art preview  /  {self.asset}"), id="art-title")
        yield self.preview
        yield Footer()

    def on_mount(self):
        self.query_one("#styles", OptionList).focus()

    @on(StylePreview.StyleChosen)
    def action_use_style(self):
        self.exit(self.selected)

    def action_cancel(self):
        self.exit()


def build_previews(root: Path, entry: dict):
    source = art_source(root, entry)
    options = art_options(entry)
    current = options.pop("style", "color" if options.get("mode") == "color" else "classic")
    if current not in ART_STYLES:
        raise ValueError(f"Unknown saved art style {current!r}.")
    return {style: convert_image(source, **options, style=style) for style in ART_STYLES}, current


def preview_project(path: Path, asset_id: str, *, record_revision=False):
    path = path.resolve()
    original = path.read_bytes()
    project = json.loads(original.decode("utf-8"))
    entries = [entry for entry in project.get("art", []) if entry.get("id") == asset_id]
    if len(entries) != 1:
        raise ValueError(f"Expected one art entry named {asset_id!r}.")
    entry = entries[0]
    previews, current = build_previews(path.parent, entry)
    chosen = ArtGallery(asset_id, previews, current).run()
    if chosen is None:
        return
    if record_revision:
        from .author_revisions import check_locks, commit_revision, validate_project

        if chosen == current:
            return
        entry["style"] = chosen
        check_locks(json.loads(original), project)
        validate_project(project, path.parent)
        version = commit_revision(path, original, project)
        print(f"Saved {ART_STYLES[chosen][0]} for {asset_id} as version {version}.")
        return
    entry["style"] = chosen
    save_project_style(path, original, project)
    print(f"Saved {ART_STYLES[chosen][0]} for {asset_id}. Bake the project to use it in the game.")


def save_project_style(path: Path, original: bytes, project: dict):
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp", delete=False,
                            mode="w", encoding="utf-8", newline="\n") as handle:
        temporary = Path(handle.name)
        handle.write(json.dumps(project, ensure_ascii=False, indent=2) + "\n")
    try:
        if path.read_bytes() != original:
            raise ValueError("The project changed while previewing. Reopen the gallery to apply the style.")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
