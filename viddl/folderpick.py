"""Ask the desktop's own folder chooser where the downloads should go (F13).

Both front doors want the same thing, so it lives here once. The qualities
screen's *Change folder* button and the page's *Browse…* button open the
chooser the person already knows — the same window every other program on the
computer opens — rather than a text box that asks for a path from memory. The
window is part of the desktop rather than of Viddl: Windows has the shell's
folder browser, macOS has AppleScript's ``choose folder``, and a Linux desktop
has ``zenity`` or ``kdialog`` depending on which toolkit it is built from.

Nothing here downloads, creates or checks anything: it opens a window and hands
back the folder the person picked. Where there is no window to open — an SSH
session, a machine with no desktop, a container — :func:`choose_folder` says so
and the screen that called it falls back to a box that takes a typed path, which
is the only thing that works there.
"""

from __future__ import annotations

import base64
import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

#: What the dialog asks. Short, because a chooser shows it in a title bar.
PROMPT = "Where should downloads go?"

#: Where the folder the dialog opens on is handed to PowerShell. Not in the
#: script text: PowerShell reads the typographic quotes a mangled folder name
#: may hold (``”``, ``‚``) as quotes of its own, which ends a quoted string
#: early and makes the whole script a parse error — a dialog that never opens
#: for anybody who has picked a folder before. An environment variable is never
#: parsed, so no name can break it.
START_VARIABLE = "VIDDL_FOLDER_START"

#: How long a dialog may stay open before the caller gives up on it. Long
#: enough to browse to a slow drive, short enough that a dialog nobody noticed
#: does not keep a request — or a worker thread — for ever.
TIMEOUT_SECONDS = 300

#: What :func:`choose_folder` answers when the dialog was simply closed. Kept
#: as one value so every caller reads the two answers the same way.
CANCELLED: Tuple[None, str] = (None, "")

Which = Callable[[str], Optional[str]]

#: The Windows dialog, with ``{prompt}`` replaced by the question. The folder it
#: opens on comes from :data:`START_VARIABLE` rather than from this text, so a
#: name the shell would misread cannot break the script. Creating a folder is
#: not offered: the same rule the typed path follows (a typo should cost a
#: message, not a tree of folders).
_WINDOWS_SCRIPT = (
    # The answer leaves as base64 of its UTF-8 bytes, because PowerShell's
    # stdout is written in the console's code page and Python decodes it in
    # the locale's: on an accented folder the two disagree, and a folder called
    # "Letöltések" arrives as a name that is not on the disk. Base64 is plain
    # ASCII, so every code page agrees on every character of it, and the name
    # itself never has to pass through one.
    "Add-Type -AssemblyName System.Windows.Forms | Out-Null; "
    "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
    "$dialog.Description = {prompt}; "
    "$dialog.ShowNewFolderButton = $false; "
    f"if ($env:{START_VARIABLE}) "
    f"{{ $dialog.SelectedPath = $env:{START_VARIABLE} }}; "
    "if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ $bytes = [System.Text.Encoding]::UTF8.GetBytes($dialog.SelectedPath); "
    "Write-Output ([Convert]::ToBase64String($bytes)) }"
)


def _is_windows(platform: str) -> bool:
    return platform.startswith("win")


def _is_macos(platform: str) -> bool:
    return platform == "darwin"


def _powershell_quote(text: str) -> str:
    """``text`` inside a PowerShell single-quoted string."""
    return "'" + text.replace("'", "''") + "'"


def _apple_quote(text: str) -> str:
    """``text`` inside an AppleScript double-quoted string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def command(
    start: Optional[Path] = None,
    *,
    platform: Optional[str] = None,
    which: Optional[Which] = None,
) -> Optional[List[str]]:
    """The argv that opens this desktop's folder chooser, or ``None``.

    ``start`` is the folder the dialog opens on, so the folder in force is one
    click away instead of a place to walk to again. On Windows it travels in
    :data:`START_VARIABLE`, which :func:`choose_folder` puts in the child's
    environment; every other chooser takes it as one argument, where quoting is
    the caller's problem and no shell reads it. ``platform`` and ``which``
    are asked for rather than assumed, the same way the notifier decides between
    ``notify-send``, ``osascript`` and PowerShell: a machine that has none of
    them gets no dialog instead of a command that fails.
    """
    platform = sys.platform if platform is None else platform
    which = shutil.which if which is None else which
    folder = str(start) if start is not None else ""

    if _is_windows(platform):
        program = which("powershell") or which("pwsh")
        if program is None:
            return None
        script = _WINDOWS_SCRIPT.replace("{prompt}", _powershell_quote(PROMPT))
        # ``-STA`` because the dialog is a COM object: the Windows PowerShell
        # that ships with the system is single-threaded already, and a newer
        # pwsh is asked for the same apartment rather than trusting a default.
        return [program, "-NoProfile", "-NonInteractive", "-STA", "-Command", script]

    if _is_macos(platform):
        # osascript is part of macOS, so there is nothing to look for.
        script = f'POSIX path of (choose folder with prompt "{_apple_quote(PROMPT)}"'
        if folder:
            script += f' default location (POSIX file "{_apple_quote(folder)}" as alias)'
        script += ")"
        return ["osascript", "-e", script]

    zenity = which("zenity")
    if zenity is not None:
        argv = [zenity, "--file-selection", "--directory", "--title", PROMPT]
        if folder:
            argv.append(f"--filename={folder.rstrip(os.sep) or os.sep}{os.sep}")
        return argv
    kdialog = which("kdialog")
    if kdialog is not None:
        argv = [kdialog, "--title", PROMPT, "--getexistingdirectory"]
        if folder:
            argv.append(folder)
        return argv
    return None


def _let_the_dialog_come_to_the_front() -> None:
    """Allow the chooser to put itself in front of the terminal (Windows).

    Windows lets a new window take the foreground only when the process that
    made it was given that right; without it the dialog can open behind a
    terminal that fills the screen, which looks exactly like a button that did
    nothing. Best effort: a machine that refuses the call still gets the dialog,
    just wherever Windows chooses to put it.
    """
    try:
        windows = getattr(ctypes, "windll", None)
        if windows is not None:
            windows.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
    except Exception:  # pragma: no cover - a desktop that refuses to say
        pass


def _path_from_answer(text: str, platform: str) -> Tuple[Optional[str], str]:
    """The path the chooser printed, or why it cannot be read.

    Windows prints base64, so the name is decoded from bytes this program
    chose rather than from a code page the console chose. Every other chooser
    prints text, which is read as UTF-8: a terminal that is not set to UTF-8
    gets the typed box instead of a name that only looks like the one picked.
    """
    if not _is_windows(platform):
        return text, ""
    try:
        return base64.b64decode(text, validate=True).decode("utf-8"), ""
    except (ValueError, UnicodeDecodeError):
        # Bytes nobody can agree on the meaning of. A path guessed from them is
        # worse than none: it would name a folder that does not exist, and the
        # typed box is the answer that still works (F13).
        return None, "The folder chooser's answer could not be read on this computer."


def _a_folder(start: Optional[Path]) -> Optional[Path]:
    """``start`` when it is a folder that is there, and ``None`` otherwise.

    A remembered folder can be a name that arrived wrong, or one somebody
    deleted since. Opening the dialog on a folder that does not exist helps
    nobody, so it opens on whatever the desktop shows first instead.
    """
    if start is None:
        return None
    try:
        return start if start.is_dir() else None
    except OSError:  # pragma: no cover - a folder on a drive that went away
        return None


def _closed_by_the_person(returncode: int, stderr: str) -> bool:
    """Whether a failure is just somebody pressing *Cancel*.

    Every chooser here reports a cancel as a failed run: zenity and kdialog
    exit 1 with nothing to say, and AppleScript reports ``User canceled`` as an
    execution error. A failure that *does* say something — a missing display, a
    broken install — is a different answer, and the caller turns it into a
    sentence rather than into silence.
    """
    if "cancel" in stderr.lower():
        return True
    return returncode == 1 and not stderr.strip()


def choose_folder(
    start: Optional[Path] = None,
    *,
    platform: Optional[str] = None,
    which: Optional[Which] = None,
    runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
) -> Tuple[Optional[Path], str]:
    """Open the folder chooser; return the folder, or why there is not one.

    Two answers, because there are two reasons for no folder: the person closed
    the dialog — ``CANCELLED``, which nothing should be said about, since they
    already know — or there was no dialog to open, which comes back as a
    sentence the screen can show beside the box that takes a path instead.

    A folder may be called ``Letöltések``, so the answer is never left to the
    machine's code pages: on Windows the dialog prints base64 (see
    :data:`_WINDOWS_SCRIPT`), and everywhere else the text is read as UTF-8.
    The console's code page and the locale's are two different answers to the
    same bytes, which is how a chosen ``Videók`` used to arrive as a name that
    was not on the disk — and the download made a new folder beside the one
    that was picked.
    """
    platform = sys.platform if platform is None else platform
    start = _a_folder(start)
    argv = command(start, platform=platform, which=which)
    if argv is None:
        return None, "There is no folder chooser on this computer."
    run = subprocess.run if runner is None else runner
    env: Optional[Dict[str, str]] = None
    if _is_windows(platform) and start is not None:
        # The folder to open on travels beside the script, never inside it: a
        # name with a typographic quote in it would end a quoted string and
        # turn the script into a parse error, which is a dialog that cannot
        # open at all once a folder has been chosen (F13).
        env = {**os.environ, START_VARIABLE: str(start)}
    if _is_windows(platform) and runner is None:
        _let_the_dialog_come_to_the_front()
    try:
        finished = run(
            argv,
            capture_output=True,
            encoding="utf-8",
            timeout=TIMEOUT_SECONDS,
            env=env,
        )
    except UnicodeDecodeError:
        # Bytes nobody can agree on the meaning of. A path guessed from them is
        # worse than none: it would name a folder that does not exist, and the
        # typed box is the answer that still works (F13).
        return None, "The folder chooser's answer could not be read on this computer."
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"The folder chooser could not be opened ({exc})."

    chosen = (finished.stdout or "").strip()
    problem = (finished.stderr or "").strip()
    if finished.returncode != 0:
        if _closed_by_the_person(finished.returncode, problem):
            return CANCELLED
        reason = problem.splitlines()[-1] if problem else "no reason was given"
        return None, f"The folder chooser could not be opened ({reason})."
    if not chosen:
        return CANCELLED
    chosen, problem = _path_from_answer(chosen, platform)
    if chosen is None:
        return None, problem
    folder = Path(chosen)
    try:
        there = folder.is_dir()
    except OSError:  # pragma: no cover - an answer that cannot be read
        there = False
    if not there:
        # A dialog only offers folders, so this is a path that arrived wrong.
        # Ring-fenced here rather than handed to a download that would quietly
        # make the folder the mangled name describes.
        return None, f"The folder chooser answered with {folder}, which is not a folder here."
    return folder, ""
