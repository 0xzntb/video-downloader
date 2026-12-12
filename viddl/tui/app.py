"""The Viddl terminal app.

Four screens, in the order you meet them:

1. **Home** - paste a link (or arrive with one from the browser extension)
2. **Qualities** - pick a video quality or an audio format, with estimated sizes
3. **Download** - progress, speed and ETA, cancellable at any time
4. **Done** - the full path of the saved file

And one beside that order: **Recent** (F6), reached from the home screen,
listing what has been saved lately with a way to open it, copy its path or
take it again. Several links pasted at once open **Links** (F7) instead — a
list to read, add to and cut down before any of it is downloaded.

The home screen also offers the link the clipboard is already holding (F8).
It offers it and stops there: nothing is filled in, and nothing is looked up,
until the person says yes.

Everything is driveable with the mouse (click a quality, click a button) and
with the keyboard (arrows, Enter, Tab, Escape).
"""

from __future__ import annotations

import contextlib
import inspect
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, List, Optional, Tuple, cast
from urllib.parse import urlsplit

from rich.markup import escape
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.dom import DOMNode
from textual.getters import app as app_getter
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, ProgressBar, Static

from .. import APP_TITLE, __version__, appdata, errors, folderpick, search
from .. import clipboard as clipboard_mod
from .. import config as config_mod
from .. import cookies as cookies_mod
from .. import download as download_mod
from .. import engine as engine_mod
from .. import history as history_mod
from .. import notify as notify_mod
from .. import theme as theme_mod
from ..download import (
    DownloadCancelled,
    DownloadJob,
    ProbeCancelled,
    Progress,
    probe_playlist,
    probe_video,
)
from ..engine import Engine, Tool, ToolError
from ..extras import EXTRAS, Extras
from ..formats import MediaInfo, MediaOption, Playlist, PlaylistEntry
from ..network import NetworkOptions
from ..queue import QueueItem, QueueJob, QueueSummary
from ..util import human_duration, human_size, redact, safe_video_link, shorten
from . import title as title_mod
from .widgets import ChoiceList, ExtraToggle, ThemeRow

_ARP = "·"
LOGGER = logging.getLogger("viddl")

#: How long a look-up runs before the screen says so out loud and offers a way
#: out (R9). Five seconds is the point at which a screen that has not changed
#: looks stuck rather than busy.
_PROBE_HINT_SECONDS = 5.0

#: How often the elapsed seconds on screen are refreshed.
_PROBE_TICK_SECONDS = 0.5

#: The mark that moves while a look-up runs (U8). ASCII on purpose: the drawn
#: app follows the same rule as ``--plain`` about a console that cannot print a
#: character, and a braille spinner would be a row of empty boxes on one.
_SPINNER = ("|", "/", "-", "\\")

#: The furthest the bar may go while a download is still running (U8). A size
#: the site only estimated can be too small, and a bar that says 100% and then
#: falls back to 41% is the worst way to learn that. 100 is reached when the
#: download is actually finished, and not before.
_BAR_WHILE_DOWNLOADING = 99.0

#: What the link box's label says while the box is empty (U8): an example in
#: full, so the shape of an answer is on screen before anything is typed. It is
#: the same row as the instruction rather than a line of its own, because at 80
#: by 24 the home screen has no spare row and one was needed for this — the
#: instruction is still in the tagline above, which is why the row can be spent.
_EMPTY_LABEL = "No link yet — try https://www.youtube.com/watch?v=dQw4w9WgXcQ"
_LINK_LABEL = (
    "Paste a link (or several, separated by spaces) — or type a name to search for"
)

#: The example in the empty link box, and the short form for a narrow one. A
#: placeholder is drawn on one line and clipped without an ellipsis, so a full
#: address in a forty-four column window reads as a link with its end missing;
#: the short form says what goes in the box instead of showing half of it.
_LINK_PLACEHOLDER = "https://www.youtube.com/watch?v=…"
_NARROW_LINK_PLACEHOLDER = "Paste a link…"
#: Below thirty-six columns even that is clipped to "Paste a", so the box says
#: what it is for in the fewest cells that still read as an instruction.
_TINY_LINK_PLACEHOLDER = "Link…"

#: Below this many columns a screen lays its buttons and toggles out one under
#: the other. Measured on the qualities screen: eight buttons of their own
#: width need about eighty columns, and a row that does not fit is not wrapped
#: by Textual — it is simply cut off at the panel's edge.
NARROW_WIDTH = 60


def _update_engine(engine: Engine, **kwargs: Any) -> Tuple[Optional[Tool], Tool]:
    """Fetch the newest yt-dlp; the seam a test uses instead of the network (F3)."""
    return engine.update_ytdlp(**kwargs)


@dataclass
class Services:
    """Everything the UI needs from the outside world, swappable for tests."""

    engine: Engine
    probe: Callable[..., MediaInfo] = probe_video
    make_job: Callable[..., DownloadJob] = DownloadJob
    downloads_dir: Callable[[], Path] = appdata.downloads_dir
    #: Which browsers are on this computer, asked when the qualities screen is
    #: drawn (F1). Swappable, so a test says what is installed instead of
    #: depending on the machine running it.
    browsers: Callable[[], List[str]] = cookies_mod.installed_keys
    #: Lists a playlist's videos when the checklist screen opens (F2).
    fetch_playlist: Callable[..., Playlist] = probe_playlist
    #: Fetches the newest engine, returning what was there before and after
    #: (F3). Swappable so an update can be tested without downloading 3 MB.
    update_engine: Callable[..., Tuple[Optional[Tool], Tool]] = _update_engine
    #: What the recent list holds (F6). Swappable, so a test says what was
    #: downloaded instead of reading a file from the machine running it.
    recent: Callable[[], List[history_mod.Entry]] = history_mod.entries
    #: What is on the clipboard, asked once when the home screen opens (F8).
    #: Swappable for the same reason: a test says what was copied instead of
    #: reading the clipboard of the machine running it.
    clipboard: Callable[[], str] = clipboard_mod.read_text


@dataclass
class State:
    """What the user has done so far."""

    url: str = ""
    prefer_audio: bool = False
    #: The quality a remembered preference asks for, from the settings file or
    #: ``VIDDL_QUALITY`` (F13). Empty — every run that did not ask — means the
    #: best row, which is what the app did before there was a settings file.
    prefer_quality: str = ""
    #: Whether a finished download should say so even if the person looked away
    #: (F9). Off unless asked for; the progress screen can turn it on.
    notify: bool = False
    info: Optional[MediaInfo] = None
    option: Optional[MediaOption] = None
    job: Optional[DownloadJob] = None
    saved_path: Optional[Path] = None
    engine_note: str = ""
    engine_error: Optional[str] = None
    #: True once the engine is old enough that updating it is the likeliest fix
    #: for a link that stopped working (F3). It is what puts the "Update
    #: engine" button on screen, so the advice can be acted on where it is read.
    engine_stale: bool = False
    # Set once, at startup, from what appdata could not create (R7). It is a
    # warning rather than a stop: downloads can still work with an engine that
    # was already installed, and the folder may only be un-writable for now.
    folder_problem: str = ""
    #: The browser whose cookies the look-up and download may read (F1). Empty
    #: means none: nothing is read from a browser unless it was asked for.
    cookies_browser: str = ""
    #: The playlist being taken, once the user asked for more than its first
    #: video, and the videos they ticked (F2). Empty means one video.
    playlist: Optional[Playlist] = None
    playlist_entries: List[PlaylistEntry] = field(default_factory=list)
    queue: Optional[QueueJob] = None
    ffmpeg_available: bool = False
    # How big the one-time ffmpeg download would be, once the mirror has been
    # asked (R8). ``None`` means "not known" — never "zero".
    ffmpeg_size: Optional[int] = None
    ffmpeg_size_asked: bool = False
    #: What to add to the download besides the media (F5): nothing, until the
    #: row on the qualities screen is clicked. Kept here rather than on the
    #: screen so going to the playlist and back, or resuming a stopped
    #: download, keeps the same answer.
    extras: Extras = field(default_factory=Extras)
    #: Where the download archive lives, when this run asked for one (F6).
    #: ``None`` is every run that did not: skipping a download is a promise
    #: to keep, not a surprise to spring.
    archive: Optional[Path] = None
    #: How every download in this session uses the network (F11): a speed
    #: limit, a proxy, a fragment count, a throttle. All defaults unless the
    #: command line said otherwise — there is no settings screen to ask.
    network: NetworkOptions = field(default_factory=NetworkOptions)
    #: Record a live stream from its beginning rather than from now (F12).
    #: False is the default, because it is the one a site cannot always
    #: serve — the button on the qualities screen is how it is chosen, and
    #: the command line can set it up front.
    live_from_start: bool = False
    #: Several links collected on the links screen, in the order they will be
    #: taken (F7). One decision — the quality — is asked of the first of them
    #: and used for all; empty means the ordinary one-video flow.
    links: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SignIn:
    """A row that signs a download in, rather than downloading something (F1).

    The qualities list holds these beside the qualities because that is where
    the decision belongs — the row is what turns an unusable link into a usable
    one — but a row is not a quality: choosing it re-asks the site with the
    browser's cookies instead of starting a download.
    """

    browser: str
    label: str
    #: True for the row that turns cookies off again.
    stopping: bool = False


def _plain(value: Any) -> str:
    """Escape text that came from the user or the web.

    Static widgets read their content as Rich markup, so a video title or a
    file path containing square brackets — like the ``[id]`` every downloaded
    file has — would silently lose that part, or fail to render at all.
    """
    return escape(str(value))


def _launch(command: List[str] | str) -> Optional[str]:
    """Start a desktop program without waiting for it. Returns why, on failure.

    A list is the safer spelling everywhere: no shell, no quoting rules of our
    own. Windows Explorer is the exception — it parses the command line itself,
    see :func:`_reveal_in_folder` — so a ready-made string is accepted too.
    """
    import subprocess

    try:
        subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        return str(exc)
    return None


def _open_folder(path: Path) -> Optional[str]:
    """Open a folder in the desktop's file manager. Returns an error, if any."""
    import sys

    target = path if path.is_dir() else path.parent
    if sys.platform.startswith("win"):
        command = ["explorer", str(target)]
    elif sys.platform == "darwin":
        command = ["open", str(target)]
    else:
        command = ["xdg-open", str(target)]
    problem = _launch(command)
    return f"Could not open the folder automatically ({problem})." if problem else None


def _reveal_in_folder(path: Path) -> Optional[str]:
    """Open the folder *with the file picked out*, where the desktop can (U3).

    Windows and macOS both have a "show me this file" form — ``explorer
    /select,`` and ``open -R`` — so those select it. Linux has no portable
    equivalent (every file manager spells it differently), so the folder is
    opened instead, which is the half that works everywhere: the name is on
    screen and can be typed into the manager's own search.
    """
    import sys

    command: List[str] | str
    if sys.platform.startswith("win"):
        # Explorer reads its own command line, and it only honours ``/select,``
        # when the switch is outside the quotes. Handing the pieces to
        # subprocess separately makes it quote the whole token —
        # ``"/select,C:\Users\me\Downloads\A Video.mp4"`` — which Explorer
        # reads as a plain path and answers by opening Documents, i.e. not the
        # folder the video is in. So the quote goes around the path alone.
        command = f'explorer /select,"{path}"'
    elif sys.platform == "darwin":
        command = ["open", "-R", str(path)]
    else:
        command = ["xdg-open", str(path.parent)]
    problem = _launch(command)
    return f"Could not show the file in its folder ({problem})." if problem else None


def _play_file(path: Path) -> Optional[str]:
    """Open the saved file in whatever the desktop plays it with (U3).

    Only a path Viddl saved is ever passed here: the file on the other end is
    the download the person just waited for, not something a page chose to
    open. The extension is the one the download wrote, not one a site asked
    for.
    """
    import os
    import sys

    if sys.platform.startswith("win"):
        # Windows opens a document by asking the shell about it, so there is no
        # program name to spell out — and ``start`` through cmd would bring its
        # own quoting rules for a path with spaces.
        starter = getattr(os, "startfile", None)
        if starter is None:  # pragma: no cover - Windows always has one
            return "Could not play the file automatically."
        try:
            starter(str(path))
        except OSError as exc:
            return f"Could not play the file automatically ({exc})."
        return None
    if sys.platform == "darwin":
        command = ["open", str(path)]
    else:
        command = ["xdg-open", str(path)]
    problem = _launch(command)
    return f"Could not play the file automatically ({problem})." if problem else None


#: How much of the downloader's own words the failure screen shows, and how
#: long one line may be: the panel is 86 columns wide and a log line can be a
#: page long.
_DETAIL_LINES = 40
_DETAIL_WIDTH = 200


def _copy_to_clipboard(app: ViddlApp, text: str) -> Any:
    """Ask for the terminal's clipboard, and hand back whatever came back.

    ``App.copy_to_clipboard`` returns nothing, and a call that returns nothing
    is not something a type checker lets a caller hold on to — but Textual has
    had this as a plain call and as a coroutine over the range Viddl supports, so
    every caller checks for an awaitable answer. The cast is what keeps that one
    check instead of a ``type: ignore`` at each of the three call sites (E5).
    """
    copy = cast(Callable[[str], Any], app.copy_to_clipboard)
    return copy(text)


def _log_file() -> Optional[Path]:
    """The log, if there is anything in it for the reader to go to (E3).

    The file exists from the moment the app starts, so its existence proved
    nothing: every failure screen used to promise "the rest" in a file of zero
    bytes. It is named now only when a failure has actually been written down.
    """
    try:
        path = appdata.log_path()
        if path.is_file() and path.stat().st_size > 0:
            return path
    except Exception:  # pragma: no cover - a nicety, never a failure
        return None
    return None


def _failure_details(error: ToolError) -> str:
    """What the failure screen shows when somebody asks *why* (U3).

    Two things, in the order they help: what Viddl made of the failure, and what
    the downloader actually said. Everything that came from a tool is cleaned
    the way a window title is (U2): a video's name can be in that output, and a
    control character there would be obeyed by the terminal rather than drawn.
    It is redacted as well, because the same lines can carry the signed link
    Viddl was handed.
    """
    lines = [
        "What Viddl made of it",
        f"  {title_mod.clean(error.message, _DETAIL_WIDTH)}",
    ]
    if error.hint:
        lines.append(f"  {title_mod.clean(error.hint, _DETAIL_WIDTH)}")
    said = [
        title_mod.clean(line, _DETAIL_WIDTH)
        for line in (error.raw or "").splitlines()
    ]
    said = [line for line in said if line]
    if said:
        # The last lines, not the first: a tool prints its explanation when it
        # gives up, and the beginning of a log is where it said "hello".
        lines += ["", "What the downloader said"]
        lines += [f"  {redact(line)}" for line in said[-_DETAIL_LINES:]]
    log = _log_file()
    if log is not None:
        lines += ["", f"The log file has the rest: {log}"]
    return "\n".join(lines)


#: How Textual names a key, and how a person reads it. Only the ones the app
#: binds need an entry; anything else is capitalised, which is right for ``f1``
#: and for the letters (U5).
_KEY_NAMES = {
    "backspace": "Backspace",
    "delete": "Del",
    "down": "Down",
    "end": "End",
    "enter": "Enter",
    "escape": "Esc",
    "home": "Home",
    "left": "Left",
    "pagedown": "PgDn",
    "pageup": "PgUp",
    "pgdn": "PgDn",
    "pgup": "PgUp",
    "question_mark": "?",
    "right": "Right",
    "space": "Space",
    "tab": "Tab",
    "up": "Up",
}


def _key_label(key: str) -> str:
    """``ctrl+q`` as ``Ctrl+Q``, ``escape`` as ``Esc``, ``question_mark`` as ``?``.

    Textual keeps a key by the name it was given (``escape``), or by a name it
    had to invent for a character it cannot spell (``?`` becomes
    ``question_mark``), and neither is what a person would call it.
    """
    parts = []
    for position, part in enumerate(key.split("+")):
        label = _KEY_NAMES.get(part)
        if label is None:
            if len(part) == 1:
                # A held modifier names the letter it is held with, and that
                # letter is written in capitals: Ctrl+Q, not Ctrl+q. A key on
                # its own is written as it is typed (j, not J).
                label = part.upper() if position else part
            else:
                label = part.capitalize()
        parts.append(label)
    return "+".join(parts)


def _declared(node: Any) -> List[Binding]:
    """The bindings ``node``'s own class declares, in the order it wrote them.

    ``node.BINDINGS`` is no good here: Textual merges a class's inherited
    bindings into the same list, so a list taken from a list widget contains
    everything its toolkit base offers — scrolling sideways, copying selected
    text — none of which Viddl promises. Only the class's own attribute is what
    Viddl binds.

    A toolkit widget the person is typing in is not Viddl's either. A text box
    declares a page of its own — Ctrl+A, Ctrl+X, Shift+Home — and listing all
    of it would bury the four keys Viddl actually offers on that screen. The
    box's editing keys are the box's; the page is about the app's.
    """
    if not type(node).__module__.startswith("viddl"):
        return []
    declared = type(node).__dict__.get("BINDINGS") or []
    return list(Binding.make_bindings(declared))


def _key_rows(screen: Screen) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    """The keys in force on ``screen``: the app's own, then this screen's (U5).

    Read from the same place Textual reads to route a key — the focused widget,
    then the screen, then the app — so a page built from it cannot drift from
    the app, and shadowing is worked out here the way it is worked out there: a
    key keeps the nearest meaning, so ``Enter`` says what it does *here* rather
    than on some other screen.

    Hidden bindings are listed on purpose. The footer is not where ``o``, ``p``
    or ``l`` can be found — this page is how they stay discoverable.
    """
    everywhere: List[Tuple[str, str]] = []
    here: List[Tuple[str, str]] = []
    seen: set = set()
    # Nearest first, so the first meaning of a key is the one that wins.
    nodes: List[Any] = []
    widget: Optional[DOMNode] = screen.focused
    while widget is not None and widget is not screen:
        nodes.append(widget)
        widget = widget.parent
    nodes += [screen, screen.app]
    for node in nodes:
        for binding in _declared(node):
            if binding.key in seen or not binding.description:
                # A key already listed was defined closer to the person, which
                # is the one that runs; a binding with no words is the
                # machine's, not the person's.
                continue
            seen.add(binding.key)
            row = (_key_label(binding.key), str(binding.description))
            if node is screen.app:
                everywhere.append(row)
            else:
                here.append(row)
    return everywhere, here


def _key_table(rows: List[Tuple[str, str]]) -> str:
    """One key per line, the descriptions lined up under each other."""
    width = max((len(key) for key, _ in rows), default=0)
    return "\n".join(f"  {key.ljust(width)}  {what}" for key, what in rows)


def _help_text(
    everywhere: List[Tuple[str, str]], here: List[Tuple[str, str]]
) -> str:
    """The page itself, as plain text (U5)."""
    blocks = []
    if everywhere:
        blocks.append("Anywhere\n" + _key_table(everywhere))
    if here:
        blocks.append("On this screen\n" + _key_table(here))
    return "\n\n".join(blocks)


class ViddlApp(App):
    """The application object; screens live on top of it.

    One guarantee holds the whole hand-off together, and it is worth stating in
    the place the links arrive: **a link from a web page is only ever
    pre-filled.** Any page may ask the operating system to open Viddl with a
    link — that is what ``viddl://`` is for — so the link is treated as
    something to show, never as something to act on. Nothing is downloaded, and
    no quality is chosen, until the person at the keyboard picks one; the probe
    on the way there only reads metadata. ``test_a_hand_off_never_starts_a_download``
    holds this in place.
    """

    TITLE = APP_TITLE
    SUB_TITLE = f"v{__version__}"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen {
        background: $background;
    }

    #home-panel, #options-panel, #download-panel, #stopped-panel, #result-panel,
    #recent-panel, #help-panel, #folder-panel {
        width: 86;
        max-width: 98%;
        height: auto;
        /* A window shorter than the panel scrolls the panel's own contents
           instead of letting the panel run on under the footer: the docked
           footer does not shorten a screen's content box, so without this cap
           the panel kept growing past the last row and drew the Download
           buttons where the footer was. Capped, the border stays on screen and
           the rows that do not fit are one wheel notch away. */
        max-height: 100%;
        overflow-y: auto;
        border: round $primary;
        padding: 1 2;
        background: $surface;
        align: center middle;
    }

    #brand {
        text-style: bold;
        color: $accent;
        text-align: center;
        width: 100%;
    }

    .tagline, .sub {
        color: $text-muted;
        text-align: center;
        width: 100%;
        padding-bottom: 1;
    }

    .field-label {
        color: $text-muted;
        padding-top: 1;
    }

    Input {
        margin: 1 0 0 0;
    }

    .buttons {
        height: auto;
        align: center middle;
        padding-top: 1;
    }

    .buttons Button {
        margin: 0 1;
    }

    /* Focus without colour (U6). Textual marks the focused control by its
       border colour, and with NO_COLOR set — or on a terminal that has colour
       switched off — that is a border that looks like every other border. Bold
       and underline are attributes, not colours, so they survive both. */
    Button:focus {
        text-style: bold underline;
    }

    #engine-status {
        color: $text-muted;
        text-align: center;
        width: 100%;
        padding-top: 1;
        height: auto;
    }

    #clipboard-offer {
        color: $accent;
        text-align: center;
        width: 100%;
        padding-top: 1;
        height: auto;
    }

    #theme-row {
        /* The one settings row the app has (U1). Quiet, because it is not a
           step in the flow, but reachable with Tab and clickable. */
        color: $text-muted;
        text-align: center;
        width: 100%;
        padding-top: 1;
        height: auto;
    }

    #theme-row:focus {
        color: $text;
        text-style: bold underline;
    }

    #theme-row:hover {
        background: $primary 25%;
    }

    #options-heading {
        text-style: bold;
        color: $text;
        width: 100%;
        height: auto;
        padding-bottom: 1;
    }

    #options-sub, #options-status, #options-note {
        color: $text-muted;
        width: 100%;
        height: auto;
    }

    #live-note {
        /* Not muted: this is the one sentence that says a download will not
           end by itself, and it is read before the button is pressed (F12). */
        color: $warning;
        text-style: bold;
        width: 100%;
        height: auto;
        padding-top: 1;
    }

    #extras-row {
        height: 1;
        /* A margin, not padding: padding inside a one-row box leaves it no
           room for its own children, and they land on top of the buttons. */
        margin-top: 1;
        align: left middle;
    }

    #extras-label {
        color: $text-muted;
        width: auto;
        height: 1;
        padding: 0 1 0 0;
    }

    .extra-toggle {
        width: auto;
        height: 1;
        padding: 0 1;
        margin: 0 1 0 0;
    }

    .extra-toggle:hover {
        background: $primary 25%;
    }

    .extra-toggle.on {
        background: $primary;
        /* Text on a bright block is its own colour decision: $text was chosen
           to be read against the panel, not against $primary (U1). */
        color: $on-primary;
        text-style: bold;
    }

    .extra-toggle:focus {
        text-style: bold underline;
    }

    #options-note {
        padding-top: 1;
    }

    #folder-heading {
        text-style: bold;
        color: $text;
        width: 100%;
        height: auto;
        padding-bottom: 1;
    }

    #folder-status, #folder-note {
        color: $text-muted;
        width: 100%;
        height: auto;
    }

    #folder-note {
        padding-top: 1;
    }

    #choices {
        height: auto;
        max-height: 12;
        margin-top: 1;
        border: none;
        background: transparent;
    }

    .choice-row {
        height: 1;
        padding: 0 1;
        width: 100%;
        /* A long note is faded out rather than silently chopped. */
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }

    /* On a narrow screen the row draws its label, size and note on separate
       lines instead (ChoiceRow decides, from the row's own width), so it is as
       tall as it needs and nothing is left to elide. */
    .choice-row.narrow-row {
        height: auto;
        /* The side padding is two cells, and at twenty-six columns they are
           the difference between "uncompressed" on one line and broken in
           the middle of the word. */
        padding: 0;
        text-wrap: wrap;
        text-overflow: clip;
    }

    .choice-row:hover {
        background: $primary 25%;
    }

    .choice-row.active {
        background: $primary;
        color: $on-primary;
    }

    /* The row the cursor is on also carries a character (see CURSOR_MARK), and
       this is the second half of that: with the list focused the row is
       reversed, which is visible in monochrome as well. Which control has the
       focus is a state colour alone cannot say (U6). */
    #choices:focus .choice-row.active {
        text-style: bold reverse;
    }

    /* The bar wants a row of its own, with room above and below. Padding was
       doing that before, and on a widget one row tall it ate the row itself:
       the bar was laid out with a height of zero and never drawn (U9 caught
       this while recording the demo). Margin keeps the air and the row. */
    #download-panel ProgressBar {
        width: 100%;
        height: 1;
        margin: 1 0;
    }

    /* Textual's own bar is thirty-two cells wide, whatever the panel is: on an
       eighty-column terminal it stops a third of the way across, under two
       lines of centred text. The bar takes the room instead, and the
       percentage keeps its five cells on the right. */
    #download-panel ProgressBar Bar {
        width: 1fr;
    }

    /* An empty bar is the first thing a download shows, and Textual's track is
       $surface — one shade off the panel in this theme, which is no track at
       all. The rail is drawn faintly for both halves so 0% reads as an empty
       bar rather than as a missing one. */
    #download-panel ProgressBar Bar > .bar--bar {
        background: $foreground 12%;
    }

    #download-panel ProgressBar Bar > .bar--complete {
        background: $foreground 12%;
    }

    #download-status {
        width: 100%;
        text-align: center;
        height: auto;
    }

    #download-detail {
        color: $text-muted;
        width: 100%;
        text-align: center;
        height: auto;
    }

    #result-path {
        width: 100%;
        height: auto;
        padding: 1 0;
        color: $success;
        text-style: bold;
    }

    #result-message {
        width: 100%;
        height: auto;
    }

    /* Five actions on the done screen (U3), and a button's default sixteen
       columns would push two of them off an eighty-column terminal. These
       buttons are sized by their own labels instead. */
    #result-panel .buttons Button {
        min-width: 0;
    }

    #result-details {
        width: 100%;
        height: auto;
        max-height: 10;
        padding: 0 1;
    }

    #details-text {
        width: 100%;
        height: auto;
        color: $text-muted;
    }

    .hidden {
        display: none;
    }

    /* A narrow window stacks the controls. A row of buttons wider than the
       panel is not wrapped by Textual — it is cut off at the edge, and on the
       qualities screen that costs the last buttons: Change folder, Record from
       the start and Back. One button per line is taller, but the panel already
       scrolls when it does not fit, and nothing is out of reach. */
    .narrow .buttons {
        layout: vertical;
        height: auto;
        align: center middle;
    }

    .narrow .buttons Button {
        width: 1fr;
        min-width: 0;
        margin: 0 0 1 0;
    }

    /* The extras are a row of chips too, and three of them beside their label
       run past a forty-four column panel. Stacked, every one is readable. */
    .narrow #extras-row {
        layout: vertical;
        height: auto;
    }

    .narrow .extra-toggle {
        width: 1fr;
        margin: 0;
    }

    /* A key with no description is only as wide as its glyphs — the padding
       the key style asks for is drawn inside a box that no longer has room for
       it — so the gap between keys comes from a margin instead. */
    .narrow FooterKey {
        margin-right: 1;
    }

    /* The key page (U5). Narrower than the screens behind it, because it is
       read rather than worked in, and the list scrolls because the qualities
       screen binds more keys than fit above the footer on a 24-row terminal. */
    #help-panel {
        width: 62;
    }

    #help-list {
        height: auto;
        /* Measured at 80x24: two borders, two rows of padding, the heading,
           the list's own margin and the closing hint leave room for fourteen
           rows, so the qualities screen's twenty scroll instead of pushing the
           footer off the bottom. */
        max-height: 14;
        margin-top: 1;
        padding: 0 1;
        background: transparent;
        border: none;
    }

    #help-text {
        width: 100%;
        height: auto;
    }

    #help-hint {
        color: $text-muted;
        text-align: center;
        width: 100%;
        padding-top: 1;
    }
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("ctrl+q", "quit_app", "Quit", show=True),
        Binding("ctrl+c", "quit_app", "Quit", show=False),
        # F1 rather than `?` in the footer: on the home screen the link box has
        # the focus, and there a question mark is a character being typed — the
        # same rule that keeps `p` and `r` letters while the box is focused.
        # Both keys work, and the page lists both of them (U5).
        Binding("f1", "help", "Keys", show=True),
        Binding("?", "help", "Keys", show=False),
    ]

    def __init__(
        self,
        initial_url: str = "",
        prefer_audio: bool = False,
        prefer_quality: str = "",
        cookies: str = "",
        extras: Optional[Extras] = None,
        archive: Optional[Path] = None,
        network: Optional[NetworkOptions] = None,
        live_from_start: bool = False,
        notify: bool = False,
        services: Optional[Services] = None,
        theme_name: str = "",
    ) -> None:
        super().__init__()
        # The three schemes are registered before one is chosen, because
        # Textual refuses a theme it has not been given, and the home screen's
        # row moves between them at run time (U1).
        for scheme in theme_mod.THEMES:
            self.register_theme(scheme)
        self.theme_name = theme_mod.palette(theme_name or theme_mod.DARK).name
        self.theme = theme_mod.THEME_PREFIX + self.theme_name
        # NO_COLOR is honoured by Textual itself (the screen is drawn in
        # monochrome); this is only so the app can say so instead of leaving
        # the row looking like a theme that did nothing.
        self.theme_note = theme_mod.no_colour_reason()
        self.services = services or Services(engine=Engine())
        #: Where this run saves, once a folder has been chosen. ``None`` is
        #: the folder the command line, the settings file and the platform
        #: already agreed on (F13). A choice is written down as `download-dir`
        #: too, so it outlives the window rather than narrowing the run only.
        self.save_dir: Optional[Path] = None
        # A link arriving from the command line or a browser hand-off is still
        # a link from outside: it is checked here as well as at the CLI.
        self.state = State(
            # A link, or a name to search for (F14): the same rule the command
            # line uses, so the two front doors accept the same things.
            url=search.target_for(initial_url) or "",
            prefer_audio=prefer_audio,
            prefer_quality=prefer_quality,
            # Checked against the closed list on the way in, so the value that
            # reaches a command line cannot be something else (F1).
            cookies_browser=cookies_mod.default_for(cookies),
            # Extras named on the command line arrive switched on; the screen
            # can still switch them off, because they are the same toggles (F5).
            extras=extras or Extras(),
            # The download archive for every job this session starts (F6).
            archive=archive,
            # And how it uses the network (F11): the same answer for every
            # video, a playlist included.
            network=network or NetworkOptions(),
            # Whether a live stream is recorded from its beginning (F12).
            live_from_start=bool(live_from_start),
            # The command line's answer about a finished download (F9);
            # the progress screen can change it, and remembers that too.
            notify=notify,
        )
        problem = appdata.ensure_dirs()
        if problem is not None:
            self.state.folder_problem = problem.line
        # What the window title says while a download runs (U2). The writer is
        # looked up late, because there is no driver yet when the app is built
        # and none at all when it runs without a terminal.
        self.window_title = title_mod.TerminalTitle(self._write_to_terminal)

    # -- lifecycle ----------------------------------------------------------
    def on_mount(self) -> None:
        # The title bar is taken before the first screen, so the window is
        # named the moment it appears rather than only once something happens.
        self.window_title.start()
        self.push_screen(HomeScreen())
        self.bootstrap_engine()

    def on_unmount(self) -> None:
        # Hand the title bar back: the shell's own title, if the terminal keeps
        # a stack of them, and "Viddl" if it does not (U2).
        self.window_title.close()

    def _write_to_terminal(self, data: str) -> None:
        """Send one escape sequence to the terminal, if there is one to send to.

        The same route Textual uses for its own clipboard write, so a run
        without a terminal writes nothing rather than mangling a pipe. A write
        that fails is a title nobody sees, which is not worth an error screen.
        """
        driver = getattr(self, "_driver", None)
        if driver is None:
            return
        try:
            driver.write(data)
        except Exception:  # pragma: no cover - the terminal went away
            LOGGER.debug("Viddl: could not write the window title", exc_info=True)

    def get_theme_variable_defaults(self) -> dict:
        """The names our stylesheet uses, with the dark scheme's values (U1).

        A theme that forgot one would otherwise be a stylesheet that fails to
        parse, which is a blank screen rather than a slightly wrong colour.
        """
        return theme_mod.default_variables()

    # -- the colours (U1) ----------------------------------------------------
    @property
    def theme_title(self) -> str:
        """How the scheme in force is named on screen: ``High contrast``."""
        return theme_mod.title(self.theme_name)

    def set_theme(self, name: str) -> None:
        """Draw in another scheme, for the rest of this run.

        Textual restyles the screen by itself. A quality row is the one thing
        it cannot restyle — its size and note are Rich text with a colour baked
        in at paint time — and those rows are built after this screen closes,
        so they read the new theme when they mount instead.
        """
        self.theme_name = theme_mod.palette(name).name
        self.theme = theme_mod.THEME_PREFIX + self.theme_name
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.refresh_theme_row()

    def cycle_theme(self) -> None:
        """The next scheme in the cycle, wrapping round."""
        order = theme_mod.SCHEMES
        position = (order.index(self.theme_name) + 1) % len(order)
        self.set_theme(order[position])

    # -- where the files go (F13) ---------------------------------------------
    def downloads_dir(self) -> Path:
        """Where this run's downloads are written.

        A folder chosen on the qualities screen wins for the rest of the run, so
        the line that says where a file will land and the job that writes it
        can never disagree. A run that never chose one keeps the answer the
        command line, the settings file and the platform already gave.
        """

        return self.save_dir or self.services.downloads_dir()

    def set_save_dir(self, folder: Path) -> bool:
        """Save here for this run, and for the next one too (F13).

        Writing the settings file is what makes the choice outlive the window.
        It is the same ``download-dir`` the page and ``viddl --set
        download-dir`` write, so whichever front door chose last is the folder
        the next run starts in; ``--download-dir`` and ``VIDDL_DOWNLOAD_DIR``
        still outrank it, as the app's own order says. Returns whether the
        choice was kept: a file that cannot be written is not a reason to
        refuse a folder that exists.
        """

        self.save_dir = folder
        for screen in self.screen_stack:
            if isinstance(screen, OptionsScreen):
                screen.refresh_folder()
        return config_mod.remember_download_dir(folder)

    def _post(self, callback: Callable[..., Any], *args: Any) -> None:
        """Call a UI callback from a worker thread.

        A background worker must not die because a screen went away, but a
        failure here should still be findable, so it goes to the log file.
        """
        try:
            self.call_from_thread(callback, *args)
        except Exception:  # pragma: no cover - shutdown races and UI bugs
            LOGGER.exception("Viddl: could not update the screen")

    @work(thread=True, exclusive=True, group="engine")
    def bootstrap_engine(self) -> None:
        """Find or fetch yt-dlp in the background; look for ffmpeg too."""
        engine = self.services.engine
        state = self.state

        def status(message: str) -> None:
            state.engine_note = message
            self._post(self._refresh_engine_status)

        def progress(downloaded: int, total: Optional[int]) -> None:
            if total:
                state.engine_note = (
                    f"Setting up the video engine… {downloaded * 100 // total}%"
                )
            else:
                state.engine_note = f"Setting up the video engine… {human_size(downloaded)}"
            self._post(self._refresh_engine_status)

        try:
            tool = engine.ensure_ytdlp(on_status=status, on_progress=progress)
        except ToolError as exc:
            state.engine_error = str(exc)
            state.engine_note = exc.message
            self._post(self._refresh_engine_status)
            return
        except Exception as exc:  # pragma: no cover - defensive
            state.engine_error = str(exc)
            state.engine_note = "The video engine could not be set up."
            self._post(self._refresh_engine_status)
            return

        state.engine_error = None
        # Kept short on purpose: the full build strings go in `viddl --doctor`.
        age = engine_mod.engine_age_days(tool.version)
        state.engine_stale = age is not None and age >= engine_mod.STALE_DAYS
        if state.engine_stale:
            # The likeliest cause of "this link stopped working" is a yt-dlp
            # older than the site, so it is said here rather than only in the
            # doctor — the person clicking a link is not running --doctor. The
            # button beside it is what lets them act without leaving the app.
            state.engine_note = f"Engine {age} days old — update it if a link stopped working"
        else:
            state.engine_note = f"Ready to download  {_ARP}  engine {tool.version or 'ok'}"
        ffmpeg = engine.find_ffmpeg()
        state.ffmpeg_available = ffmpeg is not None
        if ffmpeg is not None:
            state.engine_note += f"  {_ARP}  ffmpeg ready"
        else:
            state.engine_note += f"  {_ARP}  ffmpeg comes later, for conversion or 1080p+"
        self._post(self._refresh_engine_status)

    def _refresh_engine_status(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.refresh_engine_status()
        for screen in self.screen_stack:
            if isinstance(screen, OptionsScreen):
                screen.refresh_note()

    # -- the engine, from inside the app (F3) ---------------------------------
    def start_engine_update(self, then_retry: bool = False) -> None:
        """Fetch the newest engine; ``then_retry`` re-asks the link afterwards."""
        self.run_engine_update(then_retry)

    @work(thread=True, exclusive=True, group="engine-update")
    def run_engine_update(self, then_retry: bool = False) -> None:
        """Update yt-dlp without leaving the screen that said it was old.

        The work is ``Engine.update_ytdlp``'s, checksum check included: an
        update inside the app is the same install the flag performs, so there
        is one path that can install something and one place to get it right.
        """
        self._post(self.show_update_message, "Updating the video engine…")

        def status(message: str) -> None:
            self._post(self.show_update_message, message)

        def progress(done: int, total: Optional[int]) -> None:
            text = (
                f"Updating the video engine… {done * 100 // total}%"
                if total
                else f"Updating the video engine… {human_size(done)}"
            )
            self._post(self.show_update_message, text)

        try:
            before, after = self.services.update_engine(
                self.services.engine, on_status=status, on_progress=progress
            )
        except ToolError as exc:
            self._post(self.update_failed, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            self._post(self.update_failed, ToolError(str(exc)))
            return
        # A new engine gives new answers, so nothing the old one said about a
        # site is reused — that is what makes "ask the link again" worth doing.
        download_mod.clear_probe_cache()
        self._post(self.update_finished, before, after, then_retry)

    def show_update_message(self, message: str) -> None:
        screen = self.screen
        if isinstance(screen, HomeScreen) and screen.is_mounted:
            screen.query_one("#engine-status", Static).update(_plain(shorten(message, 96)))
        elif isinstance(screen, OptionsScreen) and screen.is_mounted:
            screen.query_one("#options-status", Static).update(_plain(message))

    def update_finished(
        self, before: Optional[Tool], after: Tool, then_retry: bool
    ) -> None:
        self.state.engine_stale = False
        # The same sentence bootstrap uses, so an update does not quietly drop
        # the ffmpeg half of what the home screen says.
        note = f"Ready to download  {_ARP}  engine {after.version or 'ok'}"
        note += (
            f"  {_ARP}  ffmpeg ready"
            if self.state.ffmpeg_available
            else f"  {_ARP}  ffmpeg comes later, for conversion or 1080p+"
        )
        self.state.engine_note = note
        changed = before is None or (before.version or "") != (after.version or "")
        if before is None:
            text = f"Installed yt-dlp {after.version or 'ok'}."
        elif changed:
            text = f"yt-dlp {before.version or 'an older copy'} -> {after.version or 'ok'}"
        else:
            text = f"yt-dlp {after.version or 'ok'} — already the newest release."
        self._refresh_engine_status()

        screen = self.screen
        if isinstance(screen, OptionsScreen) and screen.is_mounted:
            screen.engine_updated(text, changed, then_retry)
            return
        self.notify(_plain(text), timeout=8)

    def update_failed(self, error: ToolError) -> None:
        screen = self.screen
        if isinstance(screen, OptionsScreen) and screen.is_mounted:
            screen.update_failed(error)
            return
        if isinstance(screen, HomeScreen) and screen.is_mounted:
            screen.query_one("#update-engine", Button).disabled = False
            screen.refresh_engine_status()
        self.notify(_plain(error.message), severity="error", timeout=10)

    # -- navigation ---------------------------------------------------------
    def action_help(self) -> None:
        """The keys that work where the person is standing, and what they do (U5).

        Asked of the screen in front *now*, before the page covers it: the page
        is about that screen, not about itself.
        """
        everywhere, here = _key_rows(self.screen)
        self.push_screen(HelpScreen(everywhere=everywhere, here=here))

    def go_home(self) -> None:
        """Return to a fresh home screen, ready for the next link."""
        while len(self.screen_stack) > 2:
            self.pop_screen()
        self.state.url = ""
        self.state.info = None
        self.state.option = None
        self.state.saved_path = None
        self.state.playlist = None
        self.state.playlist_entries = []
        self.state.queue = None
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.reset()

    def action_quit_app(self) -> None:
        # A queue is a job of jobs: stopping only the one inside it would leave
        # the next video starting inside an app that is closing.
        queue = self.state.queue
        if queue is not None:
            queue.cancel(force=True)
        job = self.state.job
        if job is not None:
            # Quitting is not a pause: nothing can be left behind to keep
            # writing, so the tree is stopped outright. A graceful stop needs
            # a grace period, and the watchdog that would provide it dies with
            # the app.
            job.cancel(force=True)
        self.exit()

    # -- flow ---------------------------------------------------------------
    def start_download(self, option: MediaOption) -> None:
        # One video, whatever was ticked earlier: a list left over from a queue
        # that was abandoned must not turn this click into five downloads.
        self.state.playlist_entries = []
        self.state.option = option
        self.push_screen(DownloadScreen())

    def start_queue(self, entries: List[PlaylistEntry]) -> None:
        """Take these videos, in this order, with the quality already chosen."""
        self.state.playlist_entries = list(entries)
        self.push_screen(DownloadScreen())

    def start_links(self, option: MediaOption) -> None:
        """Take the collected links in order, at the chosen quality (F7).

        The queue runner is the playlist one: a batch of links and a list of
        videos are the same job — one at a time, per-item state, a summary that
        names what failed — and the only difference is where the entries came
        from. Their titles are left empty on purpose, so the finished file is
        named by its own title rather than by the row number that stood in for
        it while the link had no name.
        """
        self.state.option = option
        self.state.playlist = None
        self.state.playlist_entries = [
            PlaylistEntry(index=position, title="", url=link)
            for position, link in enumerate(self.state.links, start=1)
        ]
        self.push_screen(DownloadScreen())


# ---------------------------------------------------------------------------
# screens
# ---------------------------------------------------------------------------


class ViddlScreen(Screen):
    """A screen that knows it belongs to ``ViddlApp``.

    ``Screen`` is generic over the *result* it returns, not over the app, so
    ``self.app`` is a plain ``App`` to a type checker and every ``self.app.state``
    a screen writes is invisible to it — which is most of what a screen does.
    Textual's ``getters.app`` is the supported way to say otherwise; saying it
    once, here, is what makes the rest of this file checkable (E5). The
    descriptor asserts the app really is a ``ViddlApp``, so a screen run under
    any other one fails loudly in a test rather than quietly misbehaving.
    """

    app = app_getter(ViddlApp)

    def on_resize(self, event: events.Resize) -> None:
        """Say whether this screen is narrow enough to stack its controls.

        And put the panel back at the top: Textual centres a container's
        contents, which on a window too small for the panel scrolls the top of
        it out of sight — the home screen's title, the help page's "Keys"
        heading. A page that does not fit starts at its first row, where its
        first word is.
        """
        self.set_class(event.size.width < NARROW_WIDTH, "narrow")
        self.call_after_refresh(self._settle_the_window)

    def _settle_the_window(self) -> None:
        """Put the panel at its first row, and rebuild the footer if it moved."""
        for panel in self.query(".panel"):
            panel.scroll_home(animate=False)
        # The footer's words are decided when it is built, so a window that has
        # just become narrow (or wide) needs it built again.
        footer = self.query(ViddlFooter).first()
        if footer is not None:
            footer.refresh(recompose=True)


class ViddlFooter(Footer):
    """The key bar, with the words left off a narrow window.

    ``Footer`` draws each key and its description as one piece of text, so a
    stylesheet cannot hide half of it. The description is dropped before the
    key is built instead: the keys are what the bar is for, and a bar that ends
    in "Choo" has lost one of them to a word nobody could finish reading.
    """

    def compose(self) -> ComposeResult:
        narrow = self.app.size.width < NARROW_WIDTH
        room = self.app.size.width
        used = 0
        for widget in super().compose():
            if narrow:
                # A key that does not fit whole is left off rather than sliced
                # at the window's edge: half a key reads as a broken one.
                # Every one of them is still on the F1 page.
                width = len(getattr(widget, "key_display", "")) + 1
                if used + width > room:
                    continue
                used += width
                if getattr(widget, "description", ""):
                    # ``Footer.compose`` says it hands back plain ``Widget``s;
                    # they are key widgets in fact. Casting is the same
                    # admission ``_copy_to_clipboard`` makes: one place that
                    # knows the real type beats an ignore at every use.
                    cast(Any, widget).description = ""
            yield widget


class HomeScreen(ViddlScreen):
    """Screen 1: paste a link."""

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "quit_app", "Quit", show=True),
        Binding("tab", "focus_next", "Next", show=False),
        # The recent list is one key away, because "where did that file go?"
        # is asked with the app already open (F6). It cannot clash with
        # typing: while the link box has the focus, every letter goes there.
        Binding("r", "recent", "Recent", show=True),
        # The link already on the clipboard is one key away too (F8), for the
        # same reason and with the same caveat: with the box focused, ``p`` is
        # a letter. The button beside it is what the mouse reaches for.
        Binding("p", "paste_clipboard", "Paste link", show=True),
        # The colours are one key away, and Ctrl+T cannot be confused with the
        # letters typed into the link box the way a bare `t` would (U1).
        Binding("ctrl+t", "cycle_theme", "Theme", show=True),
    ]

    #: The link the clipboard offered, waiting for a yes (F8). Empty until the
    #: read comes back with something that is really a link.
    clipboard_link = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="home-panel", classes="panel"):
            yield Static(f"{APP_TITLE}", id="brand")
            yield Static(
                "Download a video or a song by pasting a link or typing its name.",
                classes="tagline",
            )
            # The empty state lives in this row (U8): what a link looks like,
            # replaced by the instruction at the first character.
            yield Static(_LINK_LABEL, id="field-label", classes="field-label")
            yield Input(placeholder=_LINK_PLACEHOLDER, id="url-input")
            yield Static("", id="clipboard-offer")
            yield ThemeRow(id="theme-row")
            with Horizontal(classes="buttons"):
                # Offered only when the clipboard really holds a link (F8), and
                # hidden rather than disabled when it does not: a permanently
                # dead button is a question nobody can answer.
                yield Button("Paste link", id="paste", classes="hidden")
                yield Button("Find qualities", variant="primary", id="go")
                yield Button("Recent", id="recent")
                yield Button("Update engine", id="update-engine")
                yield Button("Quit", id="quit")
            yield Static("", id="engine-status")
        yield ViddlFooter()

    def on_resize(self, event: events.Resize) -> None:
        super().on_resize(event)
        # An example that fits, rather than one clipped at the panel's edge.
        if event.size.width < 36:
            placeholder = _TINY_LINK_PLACEHOLDER
        elif event.size.width < NARROW_WIDTH:
            placeholder = _NARROW_LINK_PLACEHOLDER
        else:
            placeholder = _LINK_PLACEHOLDER
        self.query_one("#url-input", Input).placeholder = placeholder

    def on_mount(self) -> None:
        # Only an old engine has an update worth offering (F3): on a current
        # one the button would fetch the same release for nothing.
        self.query_one("#update-engine", Button).add_class("hidden")
        self.refresh_engine_status()
        self.refresh_theme_row()
        # A link on the command line is not an empty box, so the example is not
        # something to say there (U8).
        self.show_empty_state(not self.app.state.url)
        if self.app.state.url:
            # A search opens with the name in the box, not its plumbing, so it
            # can be edited and tried again (F14).
            self.query_one("#url-input", Input).value = search.display_text(
                self.app.state.url
            )
            self.call_after_refresh(self.submit_url)
            return
        self.query_one("#url-input", Input).focus()
        # Asked once, on the way in, and not again: a clipboard watched all
        # session would be reading somebody else's text on a timer (F8).
        self.read_clipboard()

    # -- the link the clipboard already has (F8) ----------------------------
    @work(thread=True, exclusive=True, group="clipboard")
    def read_clipboard(self) -> None:
        """Look once for a link on the clipboard, and offer it.

        In a worker because the read is a subprocess and a clipboard owner can
        be slow to answer; on the way back only a *link* is passed on, so a
        password, a paragraph or an address never reaches the screen, let
        alone the log.
        """
        if self.app.state.url:
            # The app was opened with a link; an offer would be noise on top of
            # the download it is already asking about.
            return
        try:
            text = self.app.services.clipboard()
        except Exception:  # pragma: no cover - a test's stub, or a broken tool
            return
        link = safe_video_link(text)
        if link is None:
            return
        self.app._post(self.offer_clipboard, link)

    def offer_clipboard(self, link: str) -> None:
        """Say that a link is there; never put it in the box unbidden (F8).

        The host is shown and not the whole link: a copied address can carry a
        signed token, and the screen is read over shoulders. The link itself
        waits in memory until the person asks for it.
        """
        self.clipboard_link = link
        host = urlsplit(link).hostname or "that site"
        # The button is named first because the link box has the focus on a
        # fresh launch, and a letter typed there is a letter (as with `r`).
        self.query_one("#clipboard-offer", Static).update(
            _plain(f"The clipboard has a link to {host} — click Paste link, or press p.")
        )
        self.query_one("#paste", Button).set_class(False, "hidden")

    def hide_clipboard_offer(self) -> None:
        """Take the offer away, and forget the link with it."""
        self.clipboard_link = ""
        self.query_one("#clipboard-offer", Static).update("")
        self.query_one("#paste", Button).add_class("hidden")

    # -- the empty state (U8) ------------------------------------------------
    def show_empty_state(self, on: bool) -> None:
        """Say what a link looks like while the box is empty, and only then."""
        self.query_one("#field-label", Static).update(_EMPTY_LABEL if on else _LINK_LABEL)

    def on_input_changed(self, event: Input.Changed) -> None:
        """The example is for an empty box, and leaves with the first key."""
        if event.input.id != "url-input":
            return
        self.show_empty_state(not event.value.strip())

    def action_paste_clipboard(self) -> None:
        """Put the offered link in the box — and stop exactly there (F8).

        Filling is the whole action. Nothing is looked up and nothing is
        downloaded: the link is still a link somebody else wrote, and the
        promise made to a link from a web page (S5) is made to the clipboard
        too. Enter is one keystroke away and it belongs to the person.
        """
        link = self.clipboard_link
        if not link:
            self.notify("The clipboard has no link to use.", severity="warning")
            return
        field = self.query_one("#url-input", Input)
        field.value = link
        field.focus()
        self.hide_clipboard_offer()

    def reset(self) -> None:
        """Empty the link box and put the cursor back in it."""
        field = self.query_one("#url-input", Input)
        field.value = ""
        # Setting the value it already had raises no change event, so the
        # example is put back here rather than relied on to return by itself (U8).
        self.show_empty_state(True)
        field.focus()

    def refresh_theme_row(self) -> None:
        """Say which colours are in force, and how to change them (U1).

        Written out rather than shown as a swatch: a colour is not a label, and
        the person who needs the light theme is the one least able to tell the
        dark one from it.
        """
        row = self.query_one("#theme-row", ThemeRow)
        text = f"Theme: {self.app.theme_title}"
        if self.app.theme_note:
            text += f"  {_ARP}  {self.app.theme_note}, so colour is off"
        else:
            text += f"  {_ARP}  click, or press Ctrl+T, to change"
        row.update(_plain(text))
        row.tooltip = (
            "Dark, light and high contrast. "
            "To keep one between runs: viddl --set theme light"
        )

    def refresh_engine_status(self) -> None:
        widget = self.query_one("#engine-status", Static)
        state = self.app.state
        if state.engine_error:
            # A folder that cannot be written in is the usual reason the engine
            # could not be set up, so it stays on screen under the notification.
            widget.update(_plain(state.folder_problem))
            self.notify(
                _plain(state.engine_error.splitlines()[0]),
                title="Viddl could not set itself up",
                severity="error",
                timeout=12,
            )
            return

        button = self.query_one("#update-engine", Button)
        button.set_class(not state.engine_stale, "hidden")
        button.disabled = False

        lines = [state.folder_problem] if state.folder_problem else []
        if state.engine_note:
            lines.append(shorten(state.engine_note, 96))
        widget.update(_plain("\n".join(lines)))

    def submit_url(self) -> None:
        field = self.query_one("#url-input", Input)
        raw = field.value.strip()
        if not raw:
            self.notify("Paste a link first.", severity="warning")
            field.focus()
            return
        if raw.lower().startswith(("viddl://", "viddl:")) and not any(
            character.isspace() for character in raw
        ):
            raw = _url_from_scheme(raw)
        # The last gate before a link reaches the downloader: only plain
        # http(s) links get through here, so nothing option-shaped can ever be
        # handed over as if it were a flag (S1).
        links, left_out = _links_from_text(raw)
        if not links:
            # A name is not a link and is not meant to be one (F14). Whole text
            # only: "some words <link>" is a pasted page with a link in it, and
            # searching it for its own words would ignore the link.
            target = search.target_for(raw)
            if target is not None and search.is_search(target):
                links = [target]
                # Every word belongs to the name: there is nothing left out,
                # and saying otherwise would be about a link that was not there.
                left_out = 0
            else:
                self.notify(
                    "That looks like text, not a link. Copy the address from "
                    "your browser, or type a name to search for."
                    if " " in raw
                    else "That does not look like a video link or a name. Copy "
                    "the address from your browser, or type a name to search for.",
                    severity="warning",
                    timeout=6,
                )
                field.focus()
                return
        if left_out:
            # Said out loud: a word lost between two links is a person wondering
            # later why one of the three never arrived (F7).
            self.notify(
                f"{left_out} of {left_out + len(links)} things pasted did not look "
                "like a link and were left out.",
                severity="warning",
                timeout=6,
            )
        if len(links) > 1:
            # Several links at once is a queue, not a video: it gets a screen
            # where the list can be read, added to and cut down before any of
            # it is downloaded (F7).
            self.app.state.links = links
            self.app.push_screen(LinksScreen(links=links))
            return
        self.app.state.links = []
        link = links[0]
        self.app.state.url = link
        self.app.push_screen(OptionsScreen())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.submit_url()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "go":
            self.submit_url()
        elif event.button.id == "paste":
            self.action_paste_clipboard()
        elif event.button.id == "recent":
            self.action_recent()
        elif event.button.id == "update-engine":
            self.action_update_engine()
        elif event.button.id == "quit":
            self.app.action_quit_app()

    def action_recent(self) -> None:
        """Show what has been saved lately (F6)."""
        self.app.push_screen(RecentScreen())

    def action_update_engine(self) -> None:
        self.query_one("#update-engine", Button).disabled = True
        self.app.start_engine_update()

    def action_cycle_theme(self) -> None:
        """The next scheme; the row above the buttons says which (U1)."""
        self.app.cycle_theme()

    def on_theme_row_turned(self, message: ThemeRow.Turned) -> None:
        message.stop()
        self.app.cycle_theme()

    def action_quit_app(self) -> None:
        self.app.action_quit_app()


def _folder_from_text(text: str) -> Tuple[Optional[Path], str]:
    """The folder typed into the Save-to box, or the sentence saying why not.

    The same rule the ``--web`` page applies: a whole path to a folder that is
    already there. Making directories is left to the person — a typo should
    cost a message, not a tree of folders nobody asked for.
    """

    raw = str(text or "").strip().strip('"').strip("'")
    if not raw:
        return None, "Type the full path of a folder to save downloads in."
    try:
        chosen = Path(raw).expanduser()
    except (OSError, RuntimeError, ValueError):
        return None, "That is not a folder. Type the full path of one that exists."
    if not chosen.is_absolute():
        return None, "Give the whole path, starting from the drive or from ~."
    try:
        there = chosen.is_dir()
    except OSError:  # pragma: no cover - an unreadable path is not a folder
        there = False
    if not there:
        return None, f"There is no folder at {chosen}. Make it first, or choose one that exists."
    return chosen, ""


def _folder_notice(folder: Path, kept: bool) -> str:
    """What the screen says once a folder has been chosen (F13).

    A folder that is used but not written down is said plainly, because the
    difference only shows up at the next run — when it is too late to wonder.
    """
    if kept:
        return f"Downloads will be saved to {folder}, and remembered for next time."
    return f"Downloads will be saved to {folder} for now; Viddl could not remember it."


class FolderScreen(ViddlScreen):
    """Beside the qualities screen: a typed path, when no chooser opened.

    The folder is otherwise a command-line setting (``--download-dir``, or
    ``viddl --set download-dir``), and the qualities screen can only say where
    a file will land — by the time it says so, the download is one keypress
    away and the answer has nowhere to be changed. Asked here, before the
    quality is taken, the choice costs nothing: no download is running, and no
    part file is waiting in a folder it expects.

    *Change folder* opens the desktop's own folder chooser first (F13), which
    is the window every other program on the computer opens. This screen is
    where a machine without one still works: an SSH session, a container or a
    server has no dialog to show, and typing the whole path is the answer that
    does not need a desktop.

    The choice is written to the settings file as ``download-dir`` — the same
    setting the page and ``viddl --set download-dir`` write — so the next run
    starts there too. ``--download-dir`` and ``VIDDL_DOWNLOAD_DIR`` still
    outrank it, and the note under the box says so.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_back", "Back", show=True),
    ]

    def __init__(self, status: str = "") -> None:
        super().__init__()
        #: Why the chooser did not open, when that is how this screen was
        #: reached. Empty when there was nothing to explain.
        self.status = status

    def compose(self) -> ComposeResult:
        with Vertical(id="folder-panel", classes="panel"):
            yield Static("Where should downloads go?", id="folder-heading")
            # One line, not two: the panel is a fixed 86 columns, so a longer
            # sentence strands its last word and reads like a stray label.
            yield Static(
                _plain(self.status)
                if self.status
                else "An existing folder as a whole path — from the drive, or from ~.",
                id="folder-status",
            )
            yield Input(placeholder="~/Videos", id="folder-input")
            with Horizontal(classes="buttons"):
                yield Button("Use it", variant="primary", id="use")
                yield Button("Back", id="back")
            yield Static(
                "Kept for next time too — viddl --download-dir overrides it for one run.",
                id="folder-note",
            )
        yield ViddlFooter()

    def on_mount(self) -> None:
        field = self.query_one("#folder-input", Input)
        # The folder in force right now, so choosing the same one again is an
        # edit away rather than a path to retype.
        try:
            field.value = str(self.app.downloads_dir())
        except OSError:  # pragma: no cover - a home directory that cannot be read
            field.value = ""
        field.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_use()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "use":
            self.action_use()
        elif event.button.id == "back":
            self.app.pop_screen()

    def action_use(self) -> None:
        """Take the folder if it is one, and say where the files will go."""

        field = self.query_one("#folder-input", Input)
        folder, problem = _folder_from_text(field.value)
        if folder is None:
            self.query_one("#folder-status", Static).update(_plain(problem))
            field.focus()
            return
        kept = self.app.set_save_dir(folder)
        self.app.pop_screen()
        self.app.notify(_folder_notice(folder, kept), timeout=5)


def _url_from_scheme(raw: str) -> str:
    """Pull the target link out of a ``viddl://`` hand-off."""
    from ..protocol import parse_scheme_url

    return parse_scheme_url(raw) or ""


def _links_from_text(raw: str) -> Tuple[List[str], int]:
    """Every link in a pasted line, and how many words were not one (F7).

    A batch is pasted rather than typed: several links arrive on separate lines
    or separated by spaces, and a stray word from the page they came from
    arrives with them. The valid links are kept in order, the same link twice is
    one link (asking for a file twice is a mistake, not a queue), and the count
    of what was left out goes back so the screen can say so instead of silently
    dropping it.

    A link is never split on anything but whitespace: a comma or a dot is legal
    inside an address, so cutting ``?v=a,b`` at the comma would corrupt one
    link into two words. Trailing punctuation is a different thing — a link
    copied from the end of a sentence arrives as ``…?v=abc,`` — so the end of
    each token is tried without it. The stripped form wins when both are links,
    because a real address ending in a comma is rarer than a sentence is.
    """
    links: List[str] = []
    left_out = 0
    for token in raw.split():
        trimmed = token.rstrip(",;.")
        link = safe_video_link(trimmed) if trimmed != token else None
        if link is None:
            link = safe_video_link(token)
        if link is None:
            left_out += 1
        elif link not in links:
            links.append(link)
    return links, left_out


def _link_parts(link: str) -> Tuple[str, str]:
    """The two halves a queue row has room for: the site, and where on it (F7).

    The site is what tells two links apart at a glance; the rest — path and
    query — is what tells two links to the same site apart. The query is
    redacted the same way the log is (S4), because a link can carry a token and
    a row on screen is read over shoulders.
    """
    split = urlsplit(link)
    host = split.hostname or link
    rest = split.path or ""
    if split.query:
        rest = f"{rest}?{split.query}"
    return host, shorten(redact(rest), 48)


class LinksScreen(ViddlScreen):
    """Screen 1b: several links, in the order they will be taken (F7).

    A queue of links has no playlist behind it, so this screen is where the
    list is collected: one row per link, a box to add another, and a way to cut
    one out. Nothing is looked up and nothing is downloaded here — the qualities
    screen that follows asks once for the whole list, which is the same
    one-decision shape a playlist has (F2).

    The list is the *order*: the queue takes them top to bottom, so a row can be
    moved only by being added again in the position it should have. That is
    enough — a batch is usually pasted in the order it was collected — and it
    keeps this screen out of the reordering business.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_back", "Back", show=True),
        # Enter and `d` both mean "take the lot" when the list has the focus;
        # in the box above, Enter adds the link that was just pasted instead,
        # because that is what a person typing in a box expects.
        Binding("enter", "download", "Download all", show=False),
        Binding("d", "download", "Download all", show=False),
        Binding("delete", "remove", "Remove", show=True),
        Binding("x", "remove", "Remove", show=False),
        Binding("c", "clear", "Clear", show=False),
    ]

    def __init__(self, links: Optional[List[str]] = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # A working copy: the app's state is only told what was collected when
        # the list is actually taken, so backing out leaves nothing behind.
        self.links: List[str] = list(links or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="options-panel", classes="panel"):
            yield Static("Several links", id="options-heading")
            yield Static("", id="options-status")
            yield Input(
                placeholder="Paste another link and press Enter",
                id="link-input",
            )
            yield ChoiceList(id="choices")
            with Horizontal(classes="buttons"):
                yield Button("Download all", variant="primary", id="download")
                yield Button("Remove", id="remove")
                yield Button("Clear", id="clear")
                yield Button("Back", id="back")
            yield Static("", id="options-note")
        yield ViddlFooter()

    def on_mount(self) -> None:
        self.render_rows()
        if self.links:
            self.query_one("#choices", ChoiceList).focus()
        else:
            self.query_one("#link-input", Input).focus()

    # -- the list -----------------------------------------------------------
    def render_rows(self) -> None:
        table = self.query_one("#choices", ChoiceList)
        cursor = table.cursor_index or 0
        rows: List[Tuple[str, str, str, Any]] = []
        for index, link in enumerate(self.links):
            host, rest = _link_parts(link)
            rows.append((f"{index + 1}. {host}", "", rest, index))
        table.set_choices(rows)
        if rows:
            # Removing the third of five must leave the cursor where the eye is.
            table.select_index(min(cursor, len(rows) - 1))
        self.refresh_note()

    def refresh_note(self) -> None:
        count = len(self.links)
        for button_id in ("download", "remove", "clear"):
            self.query_one(f"#{button_id}", Button).disabled = count == 0
        if count == 0:
            lines = [
                "No links yet.",
                "Paste a link into the box above and press Enter. Several can be "
                "pasted at once on the home screen.",
            ]
        else:
            lines = [
                f"{count} link{'s' if count != 1 else ''}  {_ARP}  they download in order",
                "The quality you choose next is used for every link in the list.",
                "Click a row and press Remove to take one out; Enter takes them all.",
            ]
        self.query_one("#options-note", Static).update(_plain("\n".join(lines)))

    def selected_index(self) -> Optional[int]:
        value = self.query_one("#choices", ChoiceList).highlighted_value
        return value if isinstance(value, int) else None

    # -- adding and removing ------------------------------------------------
    def add_link(self) -> None:
        """Add what is in the box, if it is a link and not already there."""
        field = self.query_one("#link-input", Input)
        raw = field.value.strip()
        if not raw:
            return
        link = safe_video_link(raw)
        if link is None:
            self.notify(
                "That does not look like a video link. Copy the address from your browser.",
                severity="warning",
                timeout=6,
            )
            field.focus()
            return
        if link in self.links:
            self.notify("That link is already in the list.", severity="warning", timeout=4)
            return
        self.links.append(link)
        field.value = ""
        self.render_rows()
        # The box keeps the focus on purpose: a batch is pasted as several
        # links in a row, and making the person click back into the box between
        # every one of them would be the whole friction this screen exists for.
        table = self.query_one("#choices", ChoiceList)
        table.select_index(len(self.links) - 1)
        field.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.add_link()

    def action_remove(self) -> None:
        index = self.selected_index()
        if index is None or not (0 <= index < len(self.links)):
            return
        host, _ = _link_parts(self.links.pop(index))
        self.render_rows()
        self.notify(f"Removed {host}.", timeout=3)

    def action_clear(self) -> None:
        count = len(self.links)
        if not count:
            return
        self.links = []
        self.render_rows()
        self.notify(f"Removed all {count} links.", timeout=3)

    # -- taking it ----------------------------------------------------------
    def action_download(self) -> None:
        """Hand the whole list to the qualities screen (F7).

        The quality is not chosen here because a queue is one decision, not N:
        the first link is the one asked about — its menu is the shape of the
        choice — and the row that is picked is used for every link, in order.
        """
        if not self.links:
            self.notify("Add at least one link first.", severity="warning")
            return
        state = self.app.state
        state.links = list(self.links)
        state.url = self.links[0]
        state.info = None
        state.option = None
        state.playlist = None
        state.playlist_entries = []
        state.saved_path = None
        self.app.push_screen(OptionsScreen())

    def action_go_back(self) -> None:
        self.app.pop_screen()

    def on_choice_list_selected(self, message: ChoiceList.Selected) -> None:
        """Clicking or pressing Enter on a row takes the whole list.

        A row here is not a choice to make — the list has no per-row action but
        Remove (a button and a key of its own) — so the obvious meaning of
        "activate the list" is the one this screen exists for.
        """
        message.stop()
        self.action_download()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "download":
            self.action_download()
        elif button_id == "remove":
            self.action_remove()
        elif button_id == "clear":
            self.action_clear()
        elif button_id == "back":
            self.action_go_back()


class OptionsScreen(ViddlScreen):
    """Screen 2: choose a quality."""

    #: The name this look-up searched for, when it was a search rather than a
    #: link (F14). Empty for every link, which is most runs.
    search_query: str = ""

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_back", "Back", show=True),
        Binding("b", "go_back", "Back", show=False),
        Binding("enter", "download", "Download", show=False),
        Binding("d", "download", "Download", show=False),
        Binding("p", "playlist", "Choose videos", show=False),
        Binding("u", "update_engine", "Update engine", show=False),
        Binding("l", "live_start", "Record from the start", show=False),
        # The extras are buttons first; these keys are the same switches for
        # anyone who would rather not reach for the mouse (F5).
        Binding("s", "extra('subs')", "Subtitles", show=False),
        Binding("m", "extra('details')", "Details", show=False),
        Binding("t", "extra('cover')", "Cover image", show=False),
        # Where the file will land, changed from the screen that says where it
        # will land (F13): Ctrl+S cannot be a letter typed into the link box.
        # Named after the window it opens, not after the sentence it changes,
        # so the F1 page says what the key actually does (U5).
        Binding("ctrl+s", "change_folder", "Change folder", show=True),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="options-panel", classes="panel"):
            yield Static("", id="options-heading")
            yield Static("Looking up the link…", id="options-status")
            # What a live stream means for this download (F12). Its own line,
            # not the note under the menu: that one describes the row under
            # the cursor, and this is true of every row.
            yield Static("", id="live-note")
            yield ChoiceList(id="choices")
            with Horizontal(id="extras-row"):
                yield Static("Extras", id="extras-label")
                for extra in EXTRAS:
                    yield ExtraToggle(
                        extra.key,
                        extra.label,
                        id=f"extra-{extra.key}",
                        classes="extra-toggle",
                        # What the one-word label actually adds, for a mouse
                        # that stops on it.
                                            tooltip=extra.note,
                )
            with Horizontal(classes="buttons"):
                yield Button("Download", variant="primary", id="download")
                # Where the file lands is a sentence in the note; this is the
                # way to change it while that is still true (F13).
                yield Button("Change folder", id="change-folder")
                yield Button("Choose videos…", id="playlist")
                yield Button("Update engine", id="update-engine")
                yield Button("Set up ffmpeg", id="get-ffmpeg")
                yield Button("Record from the start", id="live-start")
                yield Button("Stop looking", id="stop-probe")
                yield Button("Back", id="back")
            yield Static("", id="options-note")
        yield ViddlFooter()

    def on_mount(self) -> None:
        self.query_one("#get-ffmpeg", Button).add_class("hidden")
        # Only a playlist link has anything to choose from; on every other link
        # the button would be a promise the screen cannot keep (F2).
        self.query_one("#playlist", Button).add_class("hidden")
        # Updating is offered only where it is the likely fix: a link that just
        # failed, on an engine old enough to be the reason (F3).
        self.query_one("#update-engine", Button).add_class("hidden")
        # Only a live stream has a start to choose (F12), and it cannot be
        # known before the site has answered.
        self.query_one("#live-note", Static).add_class("hidden")
        self.query_one("#live-start", Button).add_class("hidden")
        self.sync_extras()
        self._start_looking()

    # -- extras (F5) ---------------------------------------------------------
    def sync_extras(self) -> None:
        """Make the toggles say what the state actually is.

        The tick is part of the label, not only the colour, because colour is
        the first thing a monochrome terminal and a screen reader lose.
        """
        extras = self.app.state.extras
        for extra in EXTRAS:
            toggle = self.query_one(f"#extra-{extra.key}", ExtraToggle)
            toggle.set_on(extras.has(extra.key))

    def on_extra_toggle_pressed(self, message: ExtraToggle.Pressed) -> None:
        message.stop()
        self.action_extra(message.key)

    def action_extra(self, key: str) -> None:
        """Switch one extra on or off, and say what that means for this row."""
        before = self.app.state.extras.has(key)
        self.app.state.extras = self.app.state.extras.toggled(key)
        self.sync_extras()
        self.refresh_note()
        extra = next((item for item in EXTRAS if item.key == key), None)
        if extra is None:  # pragma: no cover - the binding names a real key
            return
        if not before and extra.video_only and self._audio_highlighted():
            self.notify(
                "Subtitles only go into a video: this download is audio, so it "
                "will not include them.",
                severity="warning",
                timeout=5,
            )

    def _highlighted_option(self) -> Optional[MediaOption]:
        value = self.query_one("#choices", ChoiceList).highlighted_value
        return value if isinstance(value, MediaOption) else None

    def _audio_highlighted(self) -> bool:
        option = self._highlighted_option()
        return option is not None and option.kind == "audio"

    def _start_looking(self) -> None:
        """Begin a look-up: a fresh stop button and a fresh clock (R9, F1).

        Called when the screen mounts and again when the cookie choice changes,
        because a look-up that has already finished left its stop event set —
        reusing that one would report the new question as a cancellation.
        """
        self._stopped = False
        self._hinted = False
        self._cancel = threading.Event()
        self._started_at = time.monotonic()
        self._spin = 0
        self.query_one("#download", Button).disabled = True
        self.query_one("#stop-probe", Button).add_class("hidden")
        # A fresh look-up is a fresh link: the last answer's live note and its
        # start button do not describe it until this one answers (F12).
        self.query_one("#live-note", Static).add_class("hidden")
        self.query_one("#live-start", Button).add_class("hidden")
        self.query_one("#options-status", Static).update(
            f"{_SPINNER[self._spin]} Looking up the link…"
        )
        ticker = getattr(self, "_ticker", None)
        if ticker is not None:
            ticker.stop()
        self._ticker = self.set_interval(_PROBE_TICK_SECONDS, self.show_elapsed)
        self.load_info(self.app.state.url)

    def on_unmount(self) -> None:
        """Leaving the screen ends the look-up: nothing is left running behind."""
        self.stop_looking()

    # -- loading ------------------------------------------------------------
    def show_elapsed(self) -> None:
        """Say how long the link has been taking, and offer a way out.

        A look-up can legitimately take a minute on a slow site, so the screen
        must not look frozen while it does — and a clock alone only moves once a
        second, which on a waiting screen looks almost as still as nothing. So
        the line also carries a mark that turns with every tick (U8): motion is
        what says "working" before any number can. After a few seconds it stops
        just counting and says plainly that this is normal, with a button —
        because the alternative is a 150-second wait with no way to call it off.
        """
        if self._stopped or not self.is_mounted:
            return
        elapsed = time.monotonic() - self._started_at
        self._spin = (self._spin + 1) % len(_SPINNER)
        # Whole seconds: this is a clock the user is waiting on, and "2.0s" for
        # something 2.04 s old reads like a stopwatch that has jammed.
        self.query_one("#options-status", Static).update(
            f"{_SPINNER[self._spin]} Looking up the link… {int(elapsed)}s"
        )
        if elapsed < _PROBE_HINT_SECONDS or self._hinted:
            return
        self._hinted = True
        self.query_one("#stop-probe", Button).remove_class("hidden")
        self.query_one("#options-note", Static).update(
            _plain(
                "Still looking — some sites are slow to answer. "
                "Press “Stop looking” to give up."
            )
        )

    def stop_looking(self) -> None:
        """Ask the look-up to stop, at once: the yt-dlp process is killed."""
        self._stopped = True
        self._cancel.set()
        ticker = getattr(self, "_ticker", None)
        if ticker is not None:
            ticker.stop()

    def action_stop_probe(self) -> None:
        if self._stopped:
            return
        self.stop_looking()
        self.query_one("#options-status", Static).update("Stopping…")

    @work(thread=True, exclusive=True, group="probe")
    def load_info(self, url: str) -> None:
        try:
            info = self.app.services.probe(
                self.app.services.engine,
                url,
                cancel=self._cancel,
                cookies=self.app.state.cookies_browser,
            )
        except ProbeCancelled:
            self.app._post(self.show_stopped)
            return
        except ToolError as exc:
            self.app._post(self.show_error, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            self.app._post(self.show_error, ToolError(str(exc)))
            return
        self.app._post(self.show_info, info)

    def show_stopped(self) -> None:
        """Back to the link box, with the link still in it.

        Only if this screen is still the one on top: Back already leaves by
        itself, and popping a second time would take the home screen with it —
        leaving the app on an empty screen with nothing to type in.
        """
        if not self.is_mounted or self.app.screen is not self:
            return
        self.app.pop_screen()
        self.app.notify("Stopped looking up that link.", timeout=4)

    def show_error(self, error: ToolError) -> None:
        if not self.is_mounted:
            return
        self.stop_looking()
        self.query_one("#stop-probe", Button).add_class("hidden")
        self.query_one("#playlist", Button).add_class("hidden")
        self.query_one("#live-note", Static).add_class("hidden")
        self.query_one("#live-start", Button).add_class("hidden")
        update = self.query_one("#update-engine", Button)
        update.set_class(not self.app.state.engine_stale, "hidden")
        update.disabled = False
        status = self.query_one("#options-status", Static)
        status.update(_plain(error.message))
        self.app.state.info = None
        self.query_one("#options-heading", Static).update("That link did not work")
        note = self.query_one("#options-note", Static)
        # A link that answers only to a signed-in session fails exactly here, so
        # the row that fixes it is offered here too: advice that says "choose the
        # sign-in row" with no row to choose is not advice (F1).
        rows = self.sign_in_rows()
        hint = error.hint or "Press Escape to try another link."
        if self.app.state.engine_stale:
            # The single most common cause of "it broke" is an engine older
            # than the site, and the button beside this sentence is the fix
            # (F3). Said only when it is true of the copy being used.
            hint = (
                f"{hint}\nThe video engine is old, which is the usual reason a "
                "link stops working. Press “Update engine”, and the link is "
                "asked again straight afterwards."
            )
        if not rows and errors.SIGN_IN_MARK in hint:
            # No browser was found, so there is no row: say what is actually
            # missing instead of pointing at a choice that is not on screen.
            hint = (
                "Reading a sign-in needs a browser on this computer, and none "
                "was found. Press Escape to try another link."
            )
        note.update(_plain(hint))
        self.query_one("#download", Button).disabled = True
        self.query_one("#update-engine", Button).disabled = False
        if rows:
            table = self.query_one("#choices", ChoiceList)
            table.set_choices(rows)
            table.focus()
        self.notify(_plain(error.message), severity="error", timeout=10)

    def show_info(self, info: MediaInfo) -> None:
        if not self.is_mounted:
            return
        self.stop_looking()
        self.query_one("#stop-probe", Button).add_class("hidden")
        self.query_one("#update-engine", Button).add_class("hidden")
        # A name is answered by a video, and from here on it is that video
        # (F14): a download, an archive entry, a recent entry and a resume all
        # have to name the same thing, and a query is not a thing.
        if search.is_search(self.app.state.url):
            self.search_query = search.query_from(self.app.state.url)
            self.app.state.url = search.resolved(info, self.app.state.url)
        self.app.state.info = info
        heading = self.query_one("#options-heading", Static)
        status = self.query_one("#options-status", Static)
        note = self.query_one("#options-note", Static)

        title = shorten(info.title, 96)
        sub_bits = [info.uploader, info.extractor]
        if info.is_live:
            sub_bits.append("LIVE")
        if self.app.state.cookies_browser:
            # A download that reads an account's cookies must never look like
            # one that does not (F1).
            sub_bits.append(
                f"signed in with {cookies_mod.label_for(self.app.state.cookies_browser)}"
            )
        sub = "  ·  ".join(bit for bit in sub_bits if bit)
        if info.duration:
            sub = f"{human_duration(info.duration)}  ·  {sub}" if sub else human_duration(info.duration)
        heading.update(f"{_plain(title)}\n[dim]{_plain(sub)}[/dim]" if sub else _plain(title))
        status.update("")
        self.sync_live()

        choices: List[Tuple[str, str, str, Any]] = [
            (opt.label, opt.size_text, opt.detail, opt) for opt in info.options
        ]
        choices.extend(self.sign_in_rows())
        table = self.query_one("#choices", ChoiceList)
        table.set_choices(choices)
        table.focus()

        if info.playlist is not None and not self.app.state.links:
            # The rest of the playlist is an offer, not a second screen nobody
            # asked for: the button is there, and pressing it is the asking.
            # Not offered for a batch of links (F7): that is already a list,
            # and replacing it with this link's playlist would quietly throw
            # the rest of the batch away.
            self.query_one("#playlist", Button).remove_class("hidden")
            if info.playlist_note:
                note.update(
                    _plain(
                        f"{info.playlist_note}. Download takes the first one; "
                        "“Choose videos…” picks which of them to take."
                    )
                )

        if not info.options:
            self.query_one("#options-status", Static).update(
                "No downloadable qualities were found for this link."
            )
            return

        self.query_one("#download", Button).disabled = False
        # A remembered quality decides where the cursor starts, not what is
        # downloaded — the person still chooses (F13). Audio is a flag and
        # beats it, which is why it is applied last.
        self.select_preferred_quality(info)
        if self.app.state.prefer_audio:
            for index, opt in enumerate(info.options):
                if opt.kind == "audio":
                    table.select_index(index)
                    break
        self.refresh_note()

    def select_preferred_quality(self, info: MediaInfo) -> None:
        """Put the cursor on the row a remembered quality asks for (F13).

        The matcher is the one ``--quality`` already uses, so ``720`` means the
        same row here and in ``--plain``. A link that does not offer it keeps
        the usual best row: a preference must never turn a working link into a
        failure, and the next thing it could do about it is nothing.
        """
        wanted = self.app.state.prefer_quality
        if not wanted or not info.options:
            return
        # Imported here because ``plain`` pulls in the download machinery, and
        # the app only needs its matcher on the one screen that has a menu.
        from ..plain import choose_option

        try:
            chosen = choose_option(info, quality=wanted)
        except ToolError:
            return
        table = self.query_one("#choices", ChoiceList)
        for index, option in enumerate(info.options):
            if option is chosen:
                table.select_index(index)
                return

    # -- live streams (F12) --------------------------------------------------
    def sync_live(self) -> None:
        """Say what this live link means, and offer the one choice it has.

        A live stream does not end by itself, which is the thing a person
        needs to know before pressing Download: the recording starts now, and
        it stops when they say so. The button is the other half — asking for
        the part the site has already played — and the sentence repeats which
        answer is in force, so the button never has a state nobody can see.
        """
        info = self.app.state.info
        note = self.query_one("#live-note", Static)
        button = self.query_one("#live-start", Button)
        if info is None or not info.is_live:
            note.add_class("hidden")
            button.add_class("hidden")
            return
        note.remove_class("hidden")
        button.remove_class("hidden")
        from_start = self.app.state.live_from_start
        # The text is the state: a tick in a word, not only a colour.
        button.label = "Recording from the start" if from_start else "Record from the start"
        if from_start:
            note.update(
                _plain(
                    "Live stream. Viddl will record from the beginning, if the site "
                    "can still serve it. Stop when you have enough: what has been "
                    "recorded is saved."
                )
            )
        else:
            note.update(
                _plain(
                    "Live stream. Recording starts now, not from the beginning. "
                    "Stop when you have enough: what has been recorded is saved."
                )
            )

    def action_live_start(self) -> None:
        """Switch between recording from now and from the beginning (F12)."""
        button = self.query_one("#live-start", Button)
        if button.has_class("hidden"):
            # Not a live link: there is no start to choose, and `l` must not
            # change a setting nothing on screen is offering.
            return
        self.app.state.live_from_start = not self.app.state.live_from_start
        self.sync_live()

    def sign_in_rows(self) -> List[Tuple[str, str, str, Any]]:
        """The rows that turn browser cookies on or off (F1).

        One row per browser found on this computer, because which session to
        read is the user's decision: somebody signed in to a site in Firefox
        and not in Chrome needs the second row. Once cookies are in use there
        is one row instead, and it turns them off again.
        """
        browser = self.app.state.cookies_browser
        if browser:
            label = f"Signing in with {cookies_mod.label_for(browser)}"
            return [(label, "", "choose to stop", SignIn(browser=browser, label=label, stopping=True))]
        rows: List[Tuple[str, str, str, Any]] = []
        for key in self.app.services.browsers():
            label = f"Sign in with {cookies_mod.label_for(key)}"
            rows.append((label, "", "cookies for this site", SignIn(browser=key, label=label)))
        return rows

    def choose_sign_in(self, row: SignIn) -> None:
        """Re-ask the site with, or without, the browser's cookies (F1).

        The look-up is run again rather than reused: a signed-in session can
        hand back qualities an anonymous one never sees, and the remembered
        answer is keyed on the cookie choice, so the two cannot be confused.
        """
        state = self.app.state
        state.cookies_browser = "" if row.stopping else row.browser
        label = cookies_mod.label_for(row.browser)
        if row.stopping:
            self.app.notify(f"Back to downloading without {label}'s cookies.", timeout=4)
        else:
            self.app.notify(f"Reading {label}'s cookies for this site.", timeout=6)
        self._start_looking()

    # -- interaction --------------------------------------------------------
    def refresh_note(self) -> None:
        table = self.query_one("#choices", ChoiceList)
        option: Optional[MediaOption] = table.highlighted_value
        note = self.query_one("#options-note", Static)
        button = self.query_one("#get-ffmpeg", Button)
        state = self.app.state

        if option is None:
            button.add_class("hidden")
            return

        if isinstance(option, SignIn):
            # The row is the one place a person is told what handing over an
            # account's cookies means, so it says it before the click (F1).
            button.add_class("hidden")
            label = cookies_mod.label_for(option.browser)
            note.update(
                _plain(
                    cookies_mod.active_note(label)
                    if option.stopping
                    else cookies_mod.note(label)
                )
            )
            return

        needs_ffmpeg = option.needs_ffmpeg or state.extras.needs_ffmpeg_for(option)
        if needs_ffmpeg and not state.ffmpeg_available:
            button.remove_class("hidden")
            note.update(_plain(self.ffmpeg_prompt(state, option)))
        else:
            button.add_class("hidden")
            info = state.info
            lines: List[str] = []
            batching = len(state.links) > 1
            if batching:
                # Said before the quality's own note, because it changes what
                # the click means: one decision, several videos (F7).
                lines.append(
                    f"{len(state.links)} links  {_ARP}  this quality is used for "
                    "all of them, in the order they were added."
                )
            if self.search_query:
                # What was found, and that something else could have been: a
                # search is a convenience, and the menu makes the answer visible
                # before anything is downloaded (F14).
                lines.append(
                    f'First result for "{self.search_query}". '
                    "Press Escape to try a different name."
                )
            if not batching and info is not None and info.playlist_note:
                lines.append(
                    f"{info.playlist_note}. Download takes the first one; "
                    "“Choose videos…” picks which of them to take."
                )
            elif option.kind == "audio":
                # Two different promises, so they are worded differently (F4):
                # the original row really is the site's own file, while every
                # other row is an encoder doing its best with what it was given.
                folder = self.app.downloads_dir()
                if option.keeps_source_audio:
                    lines.append(
                        f"Audio only — the site's own {option.audio_format} file, "
                        f"saved to {folder} without re-encoding. Nothing is "
                        "converted, so nothing is lost."
                    )
                else:
                    lines.append(
                        f"Audio only — converted to {option.audio_format} in "
                        f"{folder}. Sizes are a rough guide: converting cannot "
                        "add quality the source does not have."
                    )
            else:
                lines.append(
                    f"Saves to {self.app.downloads_dir()}  ·  {option.size_text}"
                )
            extras_note = self.extras_note(option)
            if extras_note:
                lines.append(extras_note)
            network_note = self.network_note()
            if network_note:
                lines.append(network_note)
            note.update(_plain("\n".join(lines)))

    # -- where the download goes (F13) ---------------------------------------
    def refresh_folder(self) -> None:
        """Say where the files will land, with the folder just chosen."""

        self.refresh_note()

    def action_change_folder(self) -> None:
        """Open the desktop's folder chooser, while nothing is running yet (F13)."""

        self.pick_folder()

    @work(thread=True, exclusive=True, group="folder-picker")
    def pick_folder(self) -> None:
        """Open the chooser off the event loop, and come back with its answer.

        The dialog is somebody else's window: it stays open until a person
        answers it, so waiting for it here would freeze a screen that is
        otherwise idle and make a slow choice look like a hang.
        """
        try:
            start: Optional[Path] = self.app.downloads_dir()
        except OSError:  # pragma: no cover - a home directory that cannot be read
            start = None
        folder, problem = folderpick.choose_folder(start)
        self.app._post(self.picked_folder, folder, problem)

    def picked_folder(self, folder: Optional[Path], problem: str) -> None:
        """Take the folder the chooser returned, or say why it did not open."""

        if not self.is_mounted:
            # The screen was left while the dialog was open, so there is nobody
            # waiting for this answer any more.
            return
        if folder is not None:
            kept = self.app.set_save_dir(folder)
            self.notify(_folder_notice(folder, kept), timeout=5)
            return
        if not problem:
            # The dialog was closed: nothing changed, and the person who closed
            # it knows that better than a message would.
            return
        # No dialog on this machine (or one that could not open): the typed
        # path is the answer that still works, and the reason comes with it.
        self.app.push_screen(FolderScreen(status=problem))

    def network_note(self) -> str:
        """How this session was told to use the network, when it was (F11).

        The flags that set it arrive on the command line, before any screen is
        drawn, so the only place they can be read back is here — and a download
        that is slower than expected should say why somewhere other than the
        shell that launched it.
        """
        network = self.app.state.network
        if not network:
            return ""
        return f"Network: {network.summary()}."

    def extras_note(self, option: Optional[MediaOption]) -> str:
        """What the ticked extras will do to this row, in one sentence (F5)."""
        extras = self.app.state.extras
        if not extras:
            return ""
        skipped = extras.skipped(option)
        if skipped and not extras.applicable(option):
            return (
                f"{skipped[0].label} will not be added: an audio download has "
                "nowhere to put them."
            )
        sentence = f"Also adding: {extras.summary(option)}."
        if extras.has("cover"):
            # Said plainly because the button does not embed it: the toolchain
            # Viddl installs cannot, so the picture is a file of its own.
            sentence += " The picture is saved beside the file, not inside it."
        if skipped:
            sentence += f" {skipped[0].label} are skipped for an audio download."
        return sentence

    def ffmpeg_prompt(self, state: State, option: Optional[MediaOption] = None) -> str:
        """What setting ffmpeg up costs, before the user agrees to it.

        150 MB is a decision, so the size is asked for as soon as the button
        appears — and the asking is in a worker, because the answer needs the
        network. Until it arrives the sentence stays true without a number.
        """
        if option is not None and not option.needs_ffmpeg and state.extras:
            text = (
                "The extras you ticked need ffmpeg to be written. "
                "Click “Set up ffmpeg” once and Viddl keeps it for good."
            )
        else:
            text = (
                "This option needs ffmpeg to join or convert the file. "
                "Click “Set up ffmpeg” once and Viddl keeps it for good."
            )
        if state.ffmpeg_size:
            return f"{text} The download is about {human_size(state.ffmpeg_size)}."
        if not state.ffmpeg_size_asked:
            state.ffmpeg_size_asked = True
            self.ask_how_big_ffmpeg_is()
        return text

    @work(thread=True, exclusive=True, group="ffmpeg-size")
    def ask_how_big_ffmpeg_is(self) -> None:
        """Ask the mirror how big ffmpeg is, without downloading any of it."""
        try:
            size = self.app.services.engine.ffmpeg_size_hint()
        except Exception:  # pragma: no cover - a nicety, never a failure
            size = None
        self.app._post(self.show_ffmpeg_size, size)

    def show_ffmpeg_size(self, size: Optional[int]) -> None:
        self.app.state.ffmpeg_size = size
        if not self.is_mounted:
            return
        self.refresh_note()

    def on_choice_list_highlighted(self, message: ChoiceList.Highlighted) -> None:
        self.refresh_note()

    def on_choice_list_selected(self, message: ChoiceList.Selected) -> None:
        message.stop()
        if isinstance(message.value, SignIn):
            self.choose_sign_in(message.value)
        elif isinstance(message.value, MediaOption):
            # Through the action, not straight to the download: choosing a row
            # with Enter and pressing Download must mean the same thing, and
            # for a batch of links that meaning is the queue (F7).
            self.action_download()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "download":
            self.action_download()
        elif button_id == "playlist":
            self.action_playlist()
        elif button_id == "update-engine":
            self.action_update_engine()
        elif button_id == "back":
            self.action_go_back()
        elif button_id == "get-ffmpeg":
            self.setup_ffmpeg()
        elif button_id == "stop-probe":
            self.action_stop_probe()
        elif button_id == "change-folder":
            self.action_change_folder()
        elif button_id == "live-start":
            self.action_live_start()


    def action_download(self) -> None:
        table = self.query_one("#choices", ChoiceList)
        option: Optional[MediaOption] = table.highlighted_value
        if not isinstance(option, MediaOption):
            # The sign-in row is a thing to click, not a thing to download.
            self.notify("Choose a quality first.", severity="warning")
            return
        if len(self.app.state.links) > 1:
            # A batch collected on the links screen (F7): the quality under the
            # cursor is one decision for the whole list, exactly as it is for a
            # playlist.
            self.app.start_links(option)
            return
        self.app.start_download(option)

    def action_playlist(self) -> None:
        """Offer the rest of a playlist, at the quality already highlighted.

        The quality is the one under the cursor, not a second question asked
        later: a playlist and a quality are two halves of one decision, and the
        checklist screen repeats the choice back so it is never a surprise.
        """
        info = self.app.state.info
        if info is None or info.playlist is None:
            return
        table = self.query_one("#choices", ChoiceList)
        option = table.highlighted_value
        if not isinstance(option, MediaOption):
            # The cursor is on the sign-in row: the playlist is still on offer,
            # but at the best quality rather than at nothing.
            option = info.options[0] if info.options else None
        if option is None:
            self.notify("There is nothing in this playlist to download.", severity="warning")
            return
        self.stop_looking()
        self.app.push_screen(PlaylistScreen(option=option))

    # -- updating the engine from the failure screen (F3) --------------------
    def action_update_engine(self) -> None:
        """The likely fix, without leaving the screen that reported the problem.

        The link is asked again the moment the new engine is in place: the
        point of updating is to make *this* link work, and asking the person to
        press Find qualities again afterwards would be a second step for
        something they already asked for.
        """
        button = self.query_one("#update-engine", Button)
        # Hidden means it is not offered — the key must respect the same rule as
        # the button, or `u` would update a current engine behind a screen that
        # decided not to suggest it.
        if button.disabled or button.has_class("hidden"):
            return
        button.disabled = True
        note = self.query_one("#options-note", Static)
        note.update(
            _plain(
                "Fetching the newest video engine (about 3 MB). The link is asked "
                "again as soon as it is in place."
            )
        )
        self.query_one("#options-status", Static).update("Updating the video engine…")
        self.app.start_engine_update(then_retry=True)

    def engine_updated(self, message: str, changed: bool, then_retry: bool) -> None:
        if not self.is_mounted:
            return
        self.query_one("#update-engine", Button).disabled = False
        self.app.notify(_plain(message), timeout=8)
        if then_retry and changed:
            # A new engine is a new answer, so the old failure is replaced by a
            # fresh look-up rather than left on screen next to a working link.
            self.query_one("#update-engine", Button).add_class("hidden")
            self._start_looking()
            return
        # Nothing newer: the button has answered its question, so it stops
        # being offered for the rest of the session.
        self.query_one("#update-engine", Button).add_class("hidden")
        self.query_one("#options-status", Static).update(_plain(message))
        self.query_one("#options-note", Static).update(
            _plain(
                "The engine is current, so the link was not asked again: an "
                "update would not change what the site said."
            )
        )

    def update_failed(self, error: ToolError) -> None:
        if not self.is_mounted:
            return
        self.query_one("#update-engine", Button).disabled = False
        self.query_one("#options-status", Static).update(_plain(error.message))
        self.query_one("#options-note", Static).update(
            _plain(error.hint or "Nothing was changed. The link was not asked again.")
        )

    def action_go_back(self) -> None:
        # Going back while the link is being looked up is also a way of saying
        # "not this one": the look-up is stopped rather than left to run for
        # another two minutes in the background.
        self.stop_looking()
        self.app.pop_screen()

    @work(thread=True, exclusive=True, group="ffmpeg")
    def setup_ffmpeg(self) -> None:
        engine = self.app.services.engine
        button = self.query_one("#get-ffmpeg", Button)
        note = self.query_one("#options-note", Static)
        self.app._post(button.set_class, True, "hidden")
        self.app._post(note.update, "Setting up ffmpeg — this is a one-time download…")
        try:
            tool = engine.ensure_ffmpeg(
                on_status=lambda message: self.app._post(note.update, _plain(message)),
                on_progress=lambda done, total: self.app._post(
                    note.update,
                    _plain(
                        "Downloading ffmpeg… "
                        + (f"{done * 100 // total}%" if total else human_size(done))
                    ),
                ),
            )
        except ToolError as exc:
            self.app._post(note.update, _plain(f"{exc.message} {exc.hint or ''}".strip()))
            self.app._post(button.remove_class, "hidden")
            return
        self.app.state.ffmpeg_available = True
        version = tool.version or "ok"
        self.app._post(note.update, _plain(f"ffmpeg is ready ({version}). You can download now."))
        self.app._post(self.refresh_note)


class PlaylistScreen(ViddlScreen):
    """Screen 2b: which videos of a playlist to take, at the chosen quality (F2).

    Every video starts ticked, because "I opened a playlist" is a request for
    the playlist; unticking is how a user says "all but these". The listing is
    read when the screen opens — titles only — so a fifty-video playlist opens
    in seconds and nothing is downloaded until the button is pressed.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_back", "Back", show=True),
        Binding("space", "tick", "Tick", show=True),
        Binding("a", "all", "All", show=False),
        Binding("n", "none", "None", show=False),
        Binding("d", "download", "Download", show=False),
    ]

    def __init__(self, option: MediaOption, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.option = option
        self.playlist: Optional[Playlist] = None
        self._checked: set = set()

    def compose(self) -> ComposeResult:
        with Vertical(id="options-panel", classes="panel"):
            yield Static("", id="options-heading")
            yield Static("Looking up the videos in this playlist…", id="options-status")
            yield ChoiceList(id="choices")
            with Horizontal(classes="buttons"):
                yield Button("Download selected", variant="primary", id="download")
                yield Button("All", id="all")
                yield Button("None", id="none")
                yield Button("Back", id="back")
            yield Static("", id="options-note")
        yield ViddlFooter()

    def on_mount(self) -> None:
        self.query_one("#download", Button).disabled = True
        self.query_one("#all", Button).disabled = True
        self.query_one("#none", Button).disabled = True
        self.load_playlist()

    # -- loading ------------------------------------------------------------
    @work(thread=True, exclusive=True, group="playlist")
    def load_playlist(self) -> None:
        """List the playlist without extracting a single video (F2)."""
        try:
            playlist = self.app.services.fetch_playlist(
                self.app.services.engine,
                self.app.state.url,
                cookies=self.app.state.cookies_browser,
            )
        except ProbeCancelled:
            self.app._post(
                self.show_error,
                ToolError("Stopped looking up the playlist.", "Press Escape to go back."),
            )
            return
        except ToolError as exc:
            self.app._post(self.show_error, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            self.app._post(self.show_error, ToolError(str(exc)))
            return
        self.app._post(self.show_playlist, playlist)

    def show_playlist(self, playlist: Playlist) -> None:
        if not self.is_mounted:
            return
        self.playlist = playlist
        self.app.state.playlist = playlist
        self._checked = set(range(len(playlist.entries)))
        self.query_one("#options-heading", Static).update(_plain(playlist.heading))
        self.query_one("#options-status", Static).update("")
        for button_id in ("all", "none"):
            self.query_one(f"#{button_id}", Button).disabled = False
        self.render_rows()

    def show_error(self, error: ToolError) -> None:
        if not self.is_mounted:
            return
        self.query_one("#options-heading", Static).update("That playlist could not be read")
        self.query_one("#options-status", Static).update(_plain(error.message))
        self.query_one("#options-note", Static).update(
            _plain(error.hint or "Press Escape to go back.")
        )
        self.query_one("#download", Button).disabled = True

    # -- the list -----------------------------------------------------------
    def render_rows(self) -> None:
        playlist = self.playlist
        if playlist is None:
            return
        table = self.query_one("#choices", ChoiceList)
        cursor = table.cursor_index or 0
        choices: List[Tuple[str, str, str, Any]] = []
        for index, entry in enumerate(playlist.entries):
            tick = "[x]" if index in self._checked else "[ ]"
            length = human_duration(entry.duration) if entry.duration else ""
            choices.append((f"{tick} {entry.title}", length, "", index))
        table.set_choices(choices)
        if choices:
            # Ticking the fifth video must leave the cursor on the fifth video.
            table.select_index(min(cursor, len(choices) - 1))
        self.refresh_note()

    def toggle(self, index: int) -> None:
        playlist = self.playlist
        if playlist is None or not (0 <= index < len(playlist.entries)):
            return
        if index in self._checked:
            self._checked.discard(index)
        else:
            self._checked.add(index)
        table = self.query_one("#choices", ChoiceList)
        tick = "[x]" if index in self._checked else "[ ]"
        # Only this row changes, so the cursor and the scroll position stay put.
        table.set_label(index, f"{tick} {playlist.entries[index].title}")
        self.refresh_note()

    def refresh_note(self) -> None:
        playlist = self.playlist
        if playlist is None:
            return
        total = len(playlist.entries)
        chosen = len(self._checked)
        lines = [f"{chosen} of {total} selected  {_ARP}  {self.option.label} each"]
        extras = self.app.state.extras
        if extras:
            # Chosen on the previous screen, so it is repeated here: a queue
            # of nine downloads should not surprise anyone (F5).
            lines.append(f"Also adding: {extras.summary(self.option)}.")
        network = self.app.state.network
        if network:
            # Likewise for the network terms the run was launched with (F11).
            lines.append(f"Network: {network.summary()}.")
        if playlist.truncated:
            lines.append(
                f"Viddl lists the first {total} of {playlist.count} videos in this "
                "playlist. Split it into shorter playlists to take the rest."
            )
        if chosen == 0:
            lines.append("Tick at least one video to download.")
        else:
            lines.append("Click a video, or press Space, to tick it on or off.")
        self.query_one("#options-note", Static).update(_plain("\n".join(lines)))
        self.query_one("#download", Button).disabled = chosen == 0

    # -- actions ------------------------------------------------------------
    def action_tick(self) -> None:
        table = self.query_one("#choices", ChoiceList)
        if table.cursor_index is not None:
            self.toggle(table.cursor_index)

    def on_choice_list_selected(self, message: ChoiceList.Selected) -> None:
        message.stop()
        self.toggle(message.index)

    def action_all(self) -> None:
        self._set_all(True)

    def action_none(self) -> None:
        self._set_all(False)

    def _set_all(self, checked: bool) -> None:
        playlist = self.playlist
        if playlist is None:
            return
        self._checked = set(range(len(playlist.entries))) if checked else set()
        self.render_rows()

    def action_download(self) -> None:
        playlist = self.playlist
        if playlist is None:
            return
        if not self._checked:
            self.notify("Tick at least one video first.", severity="warning")
            return
        self.app.state.option = self.option
        self.app.start_queue([playlist.entries[index] for index in sorted(self._checked)])

    def action_go_back(self) -> None:
        self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "download":
            self.action_download()
        elif button_id == "all":
            self.action_all()
        elif button_id == "none":
            self.action_none()
        elif button_id == "back":
            self.action_go_back()


class DownloadScreen(ViddlScreen):
    """Screen 3: progress."""

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=True),
        # The question "will this tell me when it is done" is asked while
        # waiting, so the answer is offered where the waiting happens (F9).
        Binding("n", "toggle_notify", "Notify when done", show=True),
    ]

    #: True once this screen has been drawn at least once (U8). Until then an
    #: ending replaces it instead of covering it, so a download that finishes
    #: before the first frame — a file that is already there, a tiny clip on a
    #: fast link — never paints a progress screen that is gone by the next one.
    _painted = False

    def compose(self) -> ComposeResult:
        with Vertical(id="download-panel", classes="panel"):
            yield Static("", id="download-heading")
            yield Static("Getting ready…", id="download-status")
            yield ProgressBar(total=100, show_eta=False, id="download-bar")
            yield Static("", id="download-detail")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="cancel")
        yield ViddlFooter()

    def on_mount(self) -> None:
        option = self.app.state.option
        info = self.app.state.info
        entries = self.app.state.playlist_entries
        heading = self.app.state.url
        if option is not None:
            heading = f"{option.label}  ·  {option.size_text}"
        line = _plain(heading)
        if entries:
            # A queue is not one video, so the heading says how many; the status
            # line says which one is running.
            count = f"{len(entries)} videos  {_ARP}  "
            heading = count + heading
            line = _plain(heading)
            playlist = self.app.state.playlist
            if playlist is not None and playlist.title:
                line = f"{_plain(shorten(playlist.title, 60))}\n[dim]{line}[/dim]"
        elif info is not None and info.title:
            line = f"{_plain(shorten(info.title, 60))}\n[dim]{line}[/dim]"
        self.query_one("#download-heading", Static).update(line)
        if info is not None and info.is_live:
            # "Cancel" describes a download that was going to end. A live
            # recording is ended by the person, and what it caught is kept
            # (F12) — the button says which of the two it is.
            self.query_one("#cancel", Button).label = "Stop recording"
        self._started_at = time.monotonic()
        self.run_download()
        # The first refresh is when this screen has really been seen. Anything
        # before it is a screen on its way in, and an ending must not stack a
        # result over one of those (U8).
        self.call_after_refresh(self._mark_painted)

    def _mark_painted(self) -> None:
        self._painted = True

    def _end_with(self, screen: Screen) -> None:
        """Show an ending, without a progress screen that was never seen (U8)."""
        if self._painted:
            self.app.push_screen(screen)
        else:
            self.app.switch_screen(screen)

    @work(thread=True, exclusive=True, group="download")
    def run_download(self) -> None:
        app = self.app
        option = app.state.option
        if option is None:  # pragma: no cover - defensive
            return

        try:
            self.prepare_ffmpeg(option)
        except ToolError as exc:
            app._post(self.finish_error, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            app._post(self.finish_error, ToolError(str(exc)))
            return

        if app.state.playlist_entries:
            self.run_queue(option)
            return

        live = bool(app.state.info is not None and app.state.info.is_live)
        try:
            out_dir = app.downloads_dir()
            job = app.services.make_job(
                app.services.engine,
                app.state.url,
                option,
                out_dir,
                on_progress=lambda progress: app._post(self.on_progress, progress),
                cookies=app.state.cookies_browser,
                extras=app.state.extras,
                # The archive this run asked for, and the video's own title
                # for the recent list (F6): the screen has both, and a job
                # left to guess the title would have only the file name.
                archive=app.state.archive,
                network=app.state.network,
                title=app.state.info.title if app.state.info else "",
                # A live stream is saved when it is stopped, and can be asked
                # for from its beginning (F12). Both only mean something when
                # the link actually is live, so a link that is not never gets
                # the flag.
                is_live=live,
                live_from_start=live and app.state.live_from_start,
            )
            app.state.job = job
            path = job.run()
        except DownloadCancelled:
            app._post(self.finish_cancelled)
            return
        except ToolError as exc:
            app._post(self.finish_error, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            app._post(self.finish_error, ToolError(str(exc)))
            return
        app._post(self.finish_ok, path)

    def prepare_ffmpeg(self, option: MediaOption) -> None:
        """Fetch ffmpeg before a download that needs it, once for the whole run."""
        app = self.app
        # The extras are written by ffmpeg too, so a download that only needs
        # it for the cover image still gets the same one-time setup (F5).
        if app.state.ffmpeg_available:
            return
        if not option.needs_ffmpeg and not app.state.extras.needs_ffmpeg_for(option):
            return
        tool = app.services.engine.find_ffmpeg()
        if tool is None:
            app._post(self.set_status, "Setting up ffmpeg (one time)…")
            app.services.engine.ensure_ffmpeg(
                on_status=lambda message: app._post(self.set_status, message),
                on_progress=lambda done, total: app._post(
                    self.set_ffmpeg_progress, done, total
                ),
            )
        app.state.ffmpeg_available = True

    # -- a playlist, one video at a time ------------------------------------
    def run_queue(self, option: MediaOption) -> None:
        """Download the ticked videos in order, reporting each as it starts."""
        app = self.app
        entries = list(app.state.playlist_entries)
        playlist = app.state.playlist
        if playlist is None:  # pragma: no cover - defensive
            playlist = Playlist(title="", url=app.state.url)
        queue = QueueJob(
            app.services.engine,
            playlist,
            entries,
            option,
            app.downloads_dir(),
            cookies=app.state.cookies_browser,
            extras=app.state.extras,
            archive=app.state.archive,
            network=app.state.network,
            make_job=app.services.make_job,
            on_start=lambda item: app._post(self.on_item_start, item),
            on_progress=lambda item, progress: app._post(
                self.on_item_progress, item, progress
            ),
            on_end=lambda item: app._post(self.on_item_end, item),
        )
        app.state.queue = queue
        try:
            summary = queue.run()
        except ToolError as exc:
            app.state.queue = None
            app._post(self.finish_error, exc)
            return
        except Exception as exc:  # pragma: no cover - defensive
            app.state.queue = None
            app._post(self.finish_error, ToolError(str(exc)))
            return
        app.state.queue = None
        app._post(self.finish_queue, summary)

    def _overall(self, item: QueueItem, percent: float) -> float:
        """One bar for the whole playlist, so nine videos do not look like nine."""
        done = item.position - 1
        total = max(1, item.total)
        return min(100.0, (done + (percent or 0.0) / 100.0) / total * 100.0)

    def on_item_start(self, item: QueueItem) -> None:
        self.query_one("#download-bar", ProgressBar).update(progress=self._overall(item, 0.0))
        self.set_status(
            f"Video {item.position} of {item.total}  {_ARP}  {shorten(item.title, 48)}"
        )
        self.query_one("#download-detail", Static).update("")
        self._show_title(0.0, item.title, item.position, item.total)

    def on_item_progress(self, item: QueueItem, progress: Progress) -> None:
        self.set_status(f"Video {item.position} of {item.total}  {_ARP}  {progress.status}")
        overall = None
        if progress.percent is not None and progress.phase == "download":
            # The list is not finished while any video is still arriving, so the
            # bar stops short of 100 for the same reason a single one does (U8).
            overall = min(_BAR_WHILE_DOWNLOADING, self._overall(item, progress.percent))
            self.query_one("#download-bar", ProgressBar).update(progress=overall)
        # One number for the whole list, because the title bar cannot show nine
        # bars: the percentage is the queue's, and "3 of 9" says which video.
        self._show_title(overall, item.title, item.position, item.total)
        self._show_detail(progress)

    def on_item_end(self, item: QueueItem) -> None:
        if item.path is not None:
            # "Already had" for a file the download archive recognised (F6):
            # the file is real either way, and only the word differs.
            word = "Already had" if item.already_had else "Saved"
            self.query_one("#download-detail", Static).update(
                _plain(f"{word} {Path(item.path).name}")
            )

    def finish_queue(self, summary: QueueSummary) -> None:
        self.app.state.queue = None
        self.app.window_title.reset()
        self._tell(
            failed=summary.failed > 0,
            stopped=bool(summary.stopped),
            count=summary.done if summary.failed == 0 and not summary.stopped else 0,
        )
        if not self._has_a_screen():
            return
        self.query_one("#download-bar", ProgressBar).update(progress=100.0)
        self._end_with(
            QueueResultScreen(
                summary=summary,
                option=self.app.state.option,
                # A queue with no playlist behind it came from the links
                # screen, and says so (F7).
                batch=self.app.state.playlist is None,
            )
        )

    # -- updates ------------------------------------------------------------
    def set_status(self, message: str) -> None:
        self.query_one("#download-status", Static).update(_plain(message))

    def set_ffmpeg_progress(self, done: int, total: Optional[int]) -> None:
        bar = self.query_one("#download-bar", ProgressBar)
        if total:
            bar.update(progress=min(_BAR_WHILE_DOWNLOADING, done * 100 / total))
            self.query_one("#download-detail", Static).update(
                f"{human_size(done)} of {human_size(total)}"
            )
        else:
            self.query_one("#download-detail", Static).update(_plain(human_size(done)))

    def on_progress(self, progress: Progress) -> None:
        bar = self.query_one("#download-bar", ProgressBar)
        self.set_status(progress.status)
        # While bytes are still arriving the bar stops at 99%: an estimated size
        # can be too small, and a bar that reaches 100 and then falls back is the
        # worst way to find out (U8). 100 is for a download that is finished.
        percent = progress.percent
        if percent is not None and progress.phase == "download":
            percent = min(_BAR_WHILE_DOWNLOADING, percent)
            bar.update(progress=percent)
        if progress.phase == "done":
            bar.update(progress=100.0)
        info = self.app.state.info
        self._show_title(percent, info.title if info is not None else "")
        self._show_detail(progress)

    def _show_title(
        self,
        percent: Optional[float],
        name: str = "",
        position: Optional[int] = None,
        total: Optional[int] = None,
    ) -> None:
        """Put this download's progress on the window title (U2).

        A title bar is the one part of the screen a person can read from
        another window, so it says how far along the download is and what it
        is. Live recordings have no percentage and a playlist has a count; both
        go through the same call so there is only one spelling of the format.
        """
        self.app.window_title.show(
            percent=percent, name=name, position=position, total=total
        )

    def on_unmount(self) -> None:
        # Whatever ended the download — a result, a stop, going home or quitting
        # — the title must not go on saying 42% with nothing behind it.
        self.app.window_title.reset()

    def _show_detail(self, progress: Progress) -> None:
        """The numbers under the bar: how much, how fast, how long left.

        A total the site only estimated is written with a ``~``, the way the
        qualities screen marks its own estimates (U8). The figure then changes
        when the site states the real size, and a change that was announced
        reads as the site learning something rather than as the screen
        glitching.
        """
        detail_bits = []
        if progress.downloaded:
            if progress.total:
                mark = "~" if progress.total_is_estimate else ""
                detail_bits.append(
                    f"{human_size(progress.downloaded)} of {mark}{human_size(progress.total)}"
                )
            else:
                detail_bits.append(human_size(progress.downloaded))
        if progress.speed:
            detail_bits.append(progress.speed)
        if progress.eta:
            detail_bits.append(f"{progress.eta} left")
        self.query_one("#download-detail", Static).update("  ·  ".join(detail_bits))

    # -- endings ------------------------------------------------------------
    def _has_a_screen(self) -> bool:
        """False once the app is on its way out — there is nothing to show on.

        Stopping the process tree closes its output at once, so the ending can
        arrive while the app is shutting down (the user pressed quit, which is
        what closed it). Bringing up a screen then would raise, and the result
        nobody is waiting for is not worth an error.
        """
        return self.app.is_running and bool(self.app.screen_stack)

    def finish_ok(self, path: Path) -> None:
        self.app.window_title.reset()
        self.app.state.saved_path = path
        self._tell(saved=str(path))
        job = self.app.state.job
        attachments = list(getattr(job, "attachments", []))
        already_had = bool(getattr(job, "already_had", False))
        self.app.state.job = None
        if not self._has_a_screen():
            return
        self._end_with(
            ResultScreen(saved_path=path, attachments=attachments, already_had=already_had)
        )

    def finish_error(self, error: ToolError) -> None:
        self.app.window_title.reset()
        self.app.state.job = None
        self._tell(failed=True)
        if not self._has_a_screen():
            return
        # Replaced rather than covered, as a stop is: Try again starts a fresh
        # download screen, and leaving the finished one underneath would stack
        # a second copy of the same screen for every retry (U5).
        self.app.switch_screen(ResultScreen(error=error))

    def finish_cancelled(self) -> None:
        # The partial file is kept, so the honest thing is to ask what to do
        # with it rather than throw away work the user waited for.
        self.app.window_title.reset()
        job = self.app.state.job
        self.app.state.job = None
        if not self._has_a_screen():
            return
        recorded = getattr(job, "recorded", None)
        if recorded is not None:
            # A live stream has no end, so stopping one delivered what had
            # been recorded as a real file (F12): that is an ending to show,
            # not a question about a half-file.
            self.app.state.saved_path = recorded
            self._end_with(ResultScreen(saved_path=recorded, recorded=True))
            return
        self.app.switch_screen(
            StoppedScreen(
                job=job,
                option=self.app.state.option,
                is_live=bool(getattr(job, "is_live", False)),
            )
        )

    def _tell(
        self, *, saved: Optional[str] = None, failed: bool = False,
        stopped: bool = False, count: int = 0,
    ) -> None:
        """A tap on the shoulder when the download ends (F9).

        Nothing is said unless the person asked, and nothing about a download
        that finished while they were watching: ``tell`` applies the same
        twenty-second floor the plain path does, so the two front doors behave
        alike. It never raises — the file is already saved, and a notification
        that failed is not a download that failed.

        The notifier is another program with its own start-up cost — a cold
        PowerShell, or a ``notify-send`` waiting on a session bus — so it runs
        on a worker rather than here: the screen that says "Saved" appears
        before the toast is raised, and a notifier that hangs is written off in
        the background. The worker belongs to the app, not to this screen, so
        the screen being replaced at the end does not cancel the notification.
        """
        if not self.app.state.notify:
            return
        began = getattr(self, "_started_at", None)
        elapsed = 0.0 if began is None else max(0.0, time.monotonic() - began)
        with contextlib.suppress(RuntimeError):  # an app already on its way out
            self.app.run_worker(
                lambda: notify_mod.tell(
                    saved=saved,
                    failed=failed,
                    stopped=stopped,
                    count=count,
                    elapsed=elapsed,
                ),
                name="notify",
                group="notify",
                thread=True,
                # A courtesy that fails must not take the app down with it.
                exit_on_error=False,
            )

    def action_toggle_notify(self) -> None:
        """Turn "tell me when it is done" on or off, and remember the answer (F9).

        Written to the settings file so the choice survives the window it was
        made in: a preference that has to be given again every time is not a
        preference. A file that cannot be written does not lose the choice for
        this run, because the download in front of the person is the one they
        were asking about.
        """
        wanted = not self.app.state.notify
        self.app.state.notify = wanted
        saved = True
        try:
            config_mod.set_value("notify", "true" if wanted else "false")
        except (OSError, ValueError):
            saved = False
        if not saved:
            self.set_status(
                "You'll be told when this finishes (this run only)."
                if wanted
                else "Quiet when it finishes (this run only)."
            )
            return
        self.set_status(
            "You'll be told when this finishes." if wanted else "Quiet when it finishes."
        )

    def action_cancel(self) -> None:
        queue = self.app.state.queue
        if queue is not None:
            # The current video stops, and the rest are not started: cancelling
            # a queue means the queue, not just whatever it is on right now.
            queue.cancel()
            self.set_status("Stopping…")
            return
        job = self.app.state.job
        if job is not None:
            job.cancel()
            self.set_status("Stopping…")
        else:
            self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.action_cancel()


class StoppedScreen(ViddlScreen):
    """Shown when a download is stopped: carry on, or throw the part away.

    Cancelling keeps what has already been downloaded, which is the whole point
    of resuming — so the choice belongs to the user. **Resume** runs the same
    download again and yt-dlp continues from the ``.part`` file; **Discard**
    deletes that file; leaving with escape keeps it.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "later", "Later", show=True),
        Binding("r", "resume", "Resume", show=False),
        Binding("d", "discard", "Discard", show=False),
    ]

    def __init__(
        self,
        job: Optional[DownloadJob] = None,
        option: Optional[MediaOption] = None,
        is_live: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.job = job
        self.option = option
        # True for a live stream whose recording could not be put in one file
        # (F12): there is nothing to carry on from, and saying "Resume" would
        # promise a continuation that does not exist.
        self.is_live = is_live

    def compose(self) -> ComposeResult:
        with Vertical(id="stopped-panel", classes="panel"):
            yield Static("Stopped", id="brand")
            yield Static("", id="stopped-message")
            with Horizontal(classes="buttons"):
                if self.option is not None and not self.is_live:
                    yield Button("Resume", variant="primary", id="resume")
                if self.kept_files():
                    yield Button("Discard", id="discard")
                yield Button("Start over", id="again")
        yield ViddlFooter()

    def kept_files(self) -> list:
        """The half-finished files on disk, if the job knows of any."""
        if self.job is None:
            return []
        finder = getattr(self.job, "partial_paths", None)
        return list(finder()) if callable(finder) else []

    def on_mount(self) -> None:
        lines = []
        if self.option is not None:
            lines.append(_plain(f"{self.option.label}  {_ARP}  {self.option.size_text}"))
        if self.is_live:
            # A live stream has no second half to carry on with: whatever is
            # on disk is what the stop caught, and it stays there (F12).
            lines.append(
                "This was a live stream, so there is nothing to carry on from: "
                "the recording stopped here. What had been recorded could not be "
                "put into one file, and is kept in the folder below."
            )
            folder = getattr(self.job, "work_dir", None)
            if callable(folder):
                lines.append(_plain(str(folder())))
        elif self.kept_files():
            lines.append(
                "What has been downloaded so far is kept, so Resume carries on "
                "from there. Discard throws it away."
            )
        else:
            lines.append("Nothing had been written to disk yet.")
        self.query_one("#stopped-message", Static).update("\n".join(lines))

    # -- actions ------------------------------------------------------------
    def action_resume(self) -> None:
        if self.is_live or self.app.state.option is None:
            # Live: a second run records from the live point, which is a new
            # file rather than a continuation, so the button is not offered
            # and the key does nothing (F12).
            if self.is_live:
                return
            self.action_later()  # pragma: no cover - defensive
            return
        # A fresh download screen runs the same option again. The partial is
        # in the folder that download always uses (R6), so yt-dlp picks the
        # ".part" file up from where the last attempt stopped.
        self.app.switch_screen(DownloadScreen())

    def action_discard(self) -> None:
        if self.job is not None:
            self.job.discard_partial()
        self.app.go_home()

    def action_later(self) -> None:
        self.app.go_home()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "resume":
            self.action_resume()
        elif event.button.id == "discard":
            self.action_discard()
        elif event.button.id == "again":
            self.action_later()


class ResultScreen(ViddlScreen):
    """Screen 4: where the file landed, or what went wrong.

    One ending is not a finished download: a live stream that was stopped has
    delivered what it recorded (F12). The file is real and complete up to the
    moment of the stop, so it is shown like any other saved file, with the
    heading saying which kind of ending this was.

    A saved file is described before it is acted on (U3): the quality, the
    container that actually landed, how long the video is and how big the file
    is, then Play / Show in folder / Copy path. The failure ending has the one
    thing such screens usually leave out — *why* — behind a Show details
    button, in the downloader's own words, cleaned and redacted, with Copy
    details beside it for a bug report.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_home", "Start over", show=True),
        # Hidden from the footer rather than advertised on both endings: Play
        # and Show in folder mean nothing when nothing was saved, and Details
        # means nothing when the download worked. The buttons are the surface
        # that says what this screen can do.
        Binding("o", "show_in_folder", "Show in folder", show=False),
        Binding("p", "play", "Play", show=False),
        Binding("c", "copy", "Copy", show=False),
        Binding("d", "toggle_details", "Details", show=False),
        # Retry is the button and the key, and the button is what the footer
        # would only repeat: a failure's business is on one row (U5).
        Binding("r", "retry", "Try again", show=False),
    ]

    def __init__(
        self,
        saved_path: Optional[Path] = None,
        error: Optional[ToolError] = None,
        attachments: Optional[List[Path]] = None,
        already_had: bool = False,
        recorded: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.saved_path = saved_path
        self.error = error
        # True when the file is a live recording the user stopped (F12): it is
        # everything up to that moment, and "Saved" alone would not say so.
        self.recorded = recorded
        # Pictures saved beside the file by the extras (F5).
        self.attachments = list(attachments or [])
        # True when the download archive recognised the video and handed back
        # the file from an earlier download (F6). The file is real and where
        # it always was; the word "fetched" would not be.
        self.already_had = already_had

    def compose(self) -> ComposeResult:
        with Vertical(id="result-panel", classes="panel"):
            if self.error is not None:
                yield Static("Download failed", id="brand")
                yield Static("", id="result-path")
                yield Static("", id="result-message")
                # Closed until it is asked for: the explanation above is what
                # most failures need, and this is the part that can be long.
                with VerticalScroll(id="result-details", classes="hidden"):
                    yield Static("", id="details-text")
                with Horizontal(classes="buttons"):
                    yield Button("Try again", variant="primary", id="retry")
                    yield Button("Show details", id="details")
                    yield Button("Copy details", id="copy-details")
                    yield Button("Another link", id="again")
                    yield Button("Quit", id="quit")
            else:
                yield Static("Recording stopped" if self.recorded else "Saved", id="brand")
                yield Static("", classes="sub", id="result-sub")
                yield Static("", id="result-path")
                with Horizontal(classes="buttons"):
                    yield Button("Copy path", variant="primary", id="copy")
                    yield Button("Play", id="play")
                    yield Button("Show in folder", id="reveal")
                    yield Button("Download another", id="again")
                    yield Button("Quit", id="quit")
        yield ViddlFooter()

    def on_mount(self) -> None:
        if self.error is not None:
            self.query_one("#result-path", Static).update(_plain(self.error.message))
            hint = self.error.hint or "Press Escape to try another link."
            self.query_one("#result-message", Static).update(_plain(hint))
            # Built now rather than on the click, so the toggle is instant and
            # a copy taken before opening it is the same text.
            self.query_one("#details-text", Static).update(
                _plain(_failure_details(self.error))
            )
            return
        path = self.saved_path
        if path is None:
            # ``compose`` above chose the saved layout, so this is a state that
            # should not exist. Said on the screen rather than left to an
            # ``assert``, which ``python -O`` would drop: ``path.stat()`` below
            # would then fail with an AttributeError that names nothing.
            self.query_one("#result-sub", Static).update(
                _plain("The download finished, but no file was recorded.")
            )
            return
        option = self.app.state.option
        label = option.label if option is not None else "File"
        size = human_size(path.stat().st_size) if path.exists() else "?"
        info = self.app.state.info
        bits = ["Already had" if self.already_had else label]
        # What actually landed, from the file's own name rather than from the
        # row that was clicked: they agree, and when they do not the file is
        # the one that is there. An audio row already names its format
        # ("MP3 192 kbps"), so that one is not said twice.
        container = path.suffix.lstrip(".").upper()
        if container and container.lower() not in label.lower():
            bits.append(container)
        # The length of the video, which the look-up already knew. Not for a
        # stopped recording: that file is as long as it was pressed, not as
        # long as the stream was going to be.
        if not self.recorded and info is not None and info.duration:
            bits.append(human_duration(info.duration))
        bits.append(size)
        sub = "  ·  ".join(bits)
        if self.recorded:
            # A live stream has no natural end, so the file is what had been
            # recorded when Stop was pressed — said out loud rather than left
            # to look like a video that finished.
            sub += "  ·  what had been recorded when you stopped"
        if self.attachments:
            # The image is beside the file, so it is named rather than left to
            # be discovered in the folder later (F5).
            names = ", ".join(attachment.name for attachment in self.attachments)
            sub += f"  ·  with {names}"
        self.query_one("#result-sub", Static).update(_plain(sub))
        self.query_one("#result-path", Static).update(_plain(path))

    # -- actions ------------------------------------------------------------
    def action_go_home(self) -> None:
        self.app.go_home()

    def action_show_in_folder(self) -> None:
        if self.saved_path is None:
            return
        problem = _reveal_in_folder(self.saved_path)
        if problem:
            self.notify(problem, severity="warning")

    def action_play(self) -> None:
        if self.saved_path is None:
            return
        problem = _play_file(self.saved_path)
        if problem:
            self.notify(problem, severity="warning")

    def action_copy(self) -> None:
        """Copy what this screen is about: the path, or why it failed (U3)."""
        if self.error is not None:
            self.action_copy_details()
            return
        if self.saved_path is None:
            return
        # Copying can be asynchronous, so it has to run in a worker: calling
        # the coroutine directly would silently do nothing at all.
        self.run_worker(self._copy(str(self.saved_path)))

    def action_copy_details(self) -> None:
        if self.error is None:
            return
        self.run_worker(self._copy(_failure_details(self.error), "Details"))

    def action_retry(self) -> None:
        """Run the same link at the same quality again (U5).

        A failed download is usually a few seconds of bad luck — a dropped
        connection, a site that was busy — and trying the same thing again is
        what people do before they read why. Nothing starts from nothing: what
        was already fetched is in the folder, so the next attempt finds the
        ``.part`` file and carries on from it, exactly as Resume does (R1).
        """
        if self.error is None or self.app.state.option is None:
            return
        self.app.switch_screen(DownloadScreen())

    def action_toggle_details(self) -> None:
        if self.error is None:
            return
        panel = self.query_one("#result-details", VerticalScroll)
        button = self.query_one("#details", Button)
        if panel.has_class("hidden"):
            panel.remove_class("hidden")
            button.label = "Hide details"
        else:
            panel.add_class("hidden")
            button.label = "Show details"

    async def _copy(self, text: str, what: str = "Full path") -> None:
        try:
            result = _copy_to_clipboard(self.app, text)
            if inspect.isawaitable(result):
                await result
            self.notify(f"{what} copied to the clipboard.", timeout=3)
        except Exception as exc:  # pragma: no cover - terminal dependent
            self.notify(f"Could not copy automatically ({exc}).", severity="warning")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "copy":
            self.action_copy()
        elif button_id == "copy-details":
            self.action_copy_details()
        elif button_id == "details":
            self.action_toggle_details()
        elif button_id == "play":
            self.action_play()
        elif button_id == "reveal":
            self.action_show_in_folder()
        elif button_id == "retry":
            self.action_retry()
        elif button_id == "again":
            self.app.go_home()
        elif button_id == "quit":
            self.app.action_quit_app()


class RecentScreen(ViddlScreen):
    """What Viddl has saved lately (F6): open it, copy the path, take it again.

    The list comes from a small file in the app's own folder, so it survives
    restarts and needs nothing running to keep it up. A row whose file has
    since been deleted still appears — with that said out loud — because
    hiding it would be a second surprise on top of the missing file.

    **Download again** is the one action that leaves this screen, and it puts
    the link back in the box and opens the qualities, exactly as a pasted
    link would. Nothing is downloaded by pressing it: the promise the app
    makes to any link arriving from outside (S5) is kept here too.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_back", "Back", show=True),
        Binding("enter", "redownload", "Download again", show=False),
        Binding("o", "open_folder", "Open folder", show=False),
        Binding("c", "copy_path", "Copy path", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="recent-panel", classes="panel"):
            yield Static("Recent downloads", id="brand")
            yield Static("", classes="sub", id="recent-sub")
            yield ChoiceList(id="choices")
            with Horizontal(classes="buttons"):
                yield Button("Download again", variant="primary", id="redownload")
                yield Button("Open folder", id="open")
                yield Button("Copy path", id="copy")
                yield Button("Back", id="back")
            yield Static("", id="recent-note")
        yield ViddlFooter()

    def on_mount(self) -> None:
        self.entries = list(self.app.services.recent())
        table = self.query_one("#choices", ChoiceList)
        rows: List[Tuple[str, str, str, Any]] = []
        for entry in self.entries:
            rows.append((entry.title or entry.path.name, entry.size_text, entry.row_note, entry))
        table.set_choices(rows)
        empty = not rows
        for button_id in ("redownload", "open", "copy"):
            self.query_one(f"#{button_id}", Button).disabled = empty
        if empty:
            self.query_one("#recent-sub", Static).update("Nothing saved yet.")
            self.query_one("#recent-note", Static).update(
                _plain(
                    "Files you download with Viddl are listed here, newest first, "
                    "with a way to open the folder, copy the path, or take one "
                    "again. Download something and it will appear."
                )
            )
            return
        count = len(rows)
        self.query_one("#recent-sub", Static).update(
            f"{count} saved download{'s' if count != 1 else ''}  ·  newest first"
        )
        self._show_row(self.entries[0])
        table.focus()

    def _show_row(self, entry: history_mod.Entry) -> None:
        """Say where the highlighted file is — the question this screen answers."""
        lines = [str(entry.path)]
        if entry.missing:
            lines.append("That file is no longer on disk — only this row is left.")
        lines.append("Enter takes it again  ·  o opens its folder  ·  c copies the path")
        self.query_one("#recent-note", Static).update(_plain("\n".join(lines)))

    def _entry(self) -> Optional[history_mod.Entry]:
        value = self.query_one("#choices", ChoiceList).highlighted_value
        return value if isinstance(value, history_mod.Entry) else None

    # -- interaction --------------------------------------------------------
    def on_choice_list_highlighted(self, message: ChoiceList.Highlighted) -> None:
        if isinstance(message.value, history_mod.Entry):
            self._show_row(message.value)

    def on_choice_list_selected(self, message: ChoiceList.Selected) -> None:
        """Clicking a row is the same as the button under it, not a download.

        The list takes Enter and a click while it has the focus, which is the
        road most people will take; the button is for the mouse that is
        already down there. Either way this is one action, and it is only
        ever *asking* for the qualities (S5).
        """
        message.stop()
        self.action_redownload()

    # -- actions ------------------------------------------------------------
    def action_go_back(self) -> None:
        self.app.pop_screen()

    def action_redownload(self) -> None:
        """Put the link back in the box and ask for its qualities (F6).

        The same road a pasted link takes: the qualities screen probes the
        link and offers the rows, and nothing is downloaded until one is
        chosen. A row whose link was never recorded — only reachable through
        a hand-edited list — says so instead of opening an empty box.
        """
        entry = self._entry()
        if entry is None:
            self.notify("Nothing to download again.", severity="warning")
            return
        link = safe_video_link(entry.url)
        if link is None:
            self.notify(
                "That entry does not remember its link, so it cannot be fetched again.",
                severity="warning",
                timeout=6,
            )
            return
        state = self.app.state
        state.url = link
        state.info = None
        state.option = None
        state.saved_path = None
        state.playlist = None
        state.playlist_entries = []
        # One file, taken again: a batch left over from the links screen must
        # not turn this into several downloads (F7).
        state.links = []
        self.app.push_screen(OptionsScreen())

    def action_open_folder(self) -> None:
        entry = self._entry()
        if entry is None:
            return
        problem = _open_folder(entry.path)
        if problem:
            self.notify(problem, severity="warning")

    def action_copy_path(self) -> None:
        entry = self._entry()
        if entry is None:
            return
        # Copying can be asynchronous, so it has to run in a worker: calling
        # the coroutine directly would silently do nothing at all.
        self.run_worker(self._copy(str(entry.path)))

    async def _copy(self, text: str) -> None:
        try:
            result = _copy_to_clipboard(self.app, text)
            if inspect.isawaitable(result):
                await result
            self.notify("Full path copied to the clipboard.", timeout=3)
        except Exception as exc:  # pragma: no cover - terminal dependent
            self.notify(
                f"Could not copy automatically ({exc}). The path is shown above.",
                severity="warning",
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "redownload":
            self.action_redownload()
        elif button_id == "open":
            self.action_open_folder()
        elif button_id == "copy":
            self.action_copy_path()
        elif button_id == "back":
            self.action_go_back()


class QueueResultScreen(ViddlScreen):
    """Screen 4b: what a whole playlist did, video by video (F2).

    A single "Saved" would hide the two things worth knowing after nine
    downloads: which ones worked, and which did not. Failures are named rather
    than counted, because a title is what a person needs to try again.
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "go_home", "Start over", show=True),
        Binding("o", "open_folder", "Open folder", show=False),
    ]

    #: How many saved names are listed before the rest are summed up. The files
    #: are in the folder either way; a screen is not a directory listing.
    _LISTED = 8

    def __init__(
        self,
        summary: QueueSummary,
        option: Optional[MediaOption] = None,
        batch: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.summary = summary
        self.option = option
        # True when the queue came from the links screen rather than a playlist
        # (F7): the two are the same run, and the screen should not call a batch
        # of links a playlist.
        self.from_links = batch

    @property
    def saved(self) -> List[Path]:
        return [item.path for item in self.summary.items if item.path is not None]

    def compose(self) -> ComposeResult:
        with Vertical(id="result-panel", classes="panel"):
            yield Static("", id="brand")
            yield Static("", classes="sub", id="result-sub")
            yield Static("", id="result-path")
            yield Static("", id="result-message")
            with Horizontal(classes="buttons"):
                if self.summary.stopped and self.summary.done < self.summary.total:
                    yield Button("Download the rest", variant="primary", id="resume")
                if self.saved:
                    yield Button("Open folder", id="open")
                    yield Button("Copy paths", id="copy")
                yield Button("Done", id="again")
        yield ViddlFooter()

    def on_mount(self) -> None:
        summary = self.summary
        if summary.failed:
            title = "Links finished with problems" if self.from_links else "Playlist finished with problems"
        elif summary.stopped:
            title = "Links stopped" if self.from_links else "Playlist stopped"
        elif self.from_links:
            title = "All links saved"
        else:
            title = "Playlist saved"
        self.query_one("#brand", Static).update(title)
        self.query_one("#result-sub", Static).update(_plain(summary.headline))

        saved = self.saved
        names = [path.name for path in saved[: self._LISTED]]
        if len(saved) > self._LISTED:
            names.append(f"and {len(saved) - self._LISTED} more")
        self.query_one("#result-path", Static).update(_plain("\n".join(names)))

        lines: List[str] = []
        failures = [item for item in summary.items if item.error is not None]
        for item in failures[:5]:
            error = item.error
            lines.append(f"{item.position}. {item.title}: {error.message if error else ''}")
        if len(failures) > 5:
            lines.append(f"...and {len(failures) - 5} more that did not work.")
        if summary.stopped and summary.done < summary.total:
            lines.append(
                "The links that were not started are still on the list."
                if self.from_links
                else "The videos that were not started are still unticked in the list."
            )
        self.query_one("#result-message", Static).update(_plain("\n".join(lines)))

    # -- actions ------------------------------------------------------------
    def action_go_home(self) -> None:
        self.app.go_home()

    def action_open_folder(self) -> None:
        target = self.saved[0] if self.saved else self.app.downloads_dir()
        problem = _open_folder(target)
        if problem:
            self.notify(problem, severity="warning")

    def action_copy_paths(self) -> None:
        paths = "\n".join(str(path) for path in self.saved)
        if not paths:
            return
        self.run_worker(self._copy(paths))

    async def _copy(self, text: str) -> None:
        try:
            result = _copy_to_clipboard(self.app, text)
            if inspect.isawaitable(result):
                await result
            self.notify("The saved paths are on the clipboard.", timeout=3)
        except Exception as exc:  # pragma: no cover - terminal dependent
            self.notify(
                f"Could not copy automatically ({exc}). The paths are shown above.",
                severity="warning",
            )

    def action_resume(self) -> None:
        if not self.app.state.playlist_entries:  # pragma: no cover - defensive
            self.action_go_home()
            return
        # The queue runs again from the top. The videos already saved are found
        # again and reported as already downloaded, so this costs a look-up per
        # finished file rather than a download per finished file.
        self.app.switch_screen(DownloadScreen())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "open":
            self.action_open_folder()
        elif button_id == "copy":
            self.action_copy_paths()
        elif button_id == "resume":
            self.action_resume()
        elif button_id == "again":
            self.app.go_home()


class HelpScreen(ViddlScreen):
    """The keys in force, on one page (U5).

    Most of them are hidden from the footer on purpose — ``o`` means nothing on
    a failure, ``u`` only means something on a screen with an engine to update —
    so the footer is not where they can be found. This is: it lists everything
    bound where it was opened from, hidden or not, and says which keys stay with
    you when the screen changes.

    Nothing here is a second list to keep in step. Textual is asked what is
    bound, so a key added to a screen tomorrow appears here without being
    written down again (see :func:`_key_rows`).
    """

    BINDINGS: ClassVar[List[BindingType]] = [
        Binding("escape", "close", "Close", show=True),
        # The page is opened with either key, so it closes with either key: a
        # second question mark that did nothing would be the puzzle the page
        # exists to solve.
        Binding("f1", "close", "Close", show=False),
        Binding("?", "close", "Close", show=False),
        Binding("enter", "close", "Close", show=False),
    ]

    def __init__(
        self,
        everywhere: Optional[List[Tuple[str, str]]] = None,
        here: Optional[List[Tuple[str, str]]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.everywhere = list(everywhere or [])
        self.here = list(here or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="help-panel", classes="panel"):
            yield Static("Keys", id="brand")
            with VerticalScroll(id="help-list"):
                yield Static("", id="help-text")
            yield Static(
                "F1 or ? opens this page; Esc closes it.", id="help-hint"
            )
        yield ViddlFooter()

    def on_mount(self) -> None:
        self.query_one("#help-text", Static).update(
            _plain(_help_text(self.everywhere, self.here))
        )
        # A panel whose contents are taller than the window is laid out
        # centred, and centring a page that overflows scrolls its top row —
        # the "Keys" heading — out of sight. The page reads from the top.
        self.call_after_refresh(
            self.query_one("#help-panel").scroll_home, animate=False
        )

    def action_close(self) -> None:
        self.app.pop_screen()


def run(
    url: str = "",
    audio: bool = False,
    prefer_quality: str = "",
    cookies: str = "",
    extras: Optional[Extras] = None,
    archive: Optional[Path] = None,
    network: Optional[NetworkOptions] = None,
    live_from_start: bool = False,
    notify: bool = False,
    services: Optional[Services] = None,
    theme_name: str = "",
) -> None:
    """Start the terminal app."""
    app = ViddlApp(
        initial_url=url,
        prefer_audio=audio,
        prefer_quality=prefer_quality,
        cookies=cookies,
        extras=extras,
        archive=archive,
        network=network,
        live_from_start=live_from_start,
        # The answer resolved at the command line (F9) — the flag, the
        # variable or the settings file — carried to the progress screen,
        # which is the only screen that ever asks it again.
        notify=notify,
        services=services,
        # The scheme chosen by the flag, the variable or the file (U1); the
        # home screen can change it from here.
        theme_name=theme_name,
    )
    app.run()
