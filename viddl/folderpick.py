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

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

#: What the dialog asks. Short, because a chooser shows it in a title bar.
PROMPT = "Where should downloads go?"

#: How long a dialog may stay open before the caller gives up on it. Long
#: enough to browse to a slow drive, short enough that a dialog nobody noticed
#: does not keep a request — or a worker thread — for ever.
TIMEOUT_SECONDS = 300

#: What :func:`choose_folder` answers when the dialog was simply closed. Kept
#: as one value so every caller reads the two answers the same way.
CANCELLED: Tuple[None, str] = (None, "")

Which = Callable[[str], Optional[str]]

#: The Windows dialog, with ``{start}`` replaced by the folder to open on and
#: ``{prompt}`` by the question. Creating a folder is not offered: the same rule
#: the typed path follows (a typo should cost a message, not a tree of folders).
_WINDOWS_SCRIPT = (
    # The answer goes out as UTF-8: a folder can be called "Letöltések", and
    # the code page PowerShell would pick for a redirected console is not the
    # one Python decodes with. If the assignment itself is refused (a session
    # with no console at all), the command still runs and the strict decode in
    # :func:`choose_folder` decides what to make of the bytes.
    "try { [Console]::OutputEncoding = "
    "New-Object System.Text.UTF8Encoding($false) } catch { }; "
    "Add-Type -AssemblyName System.Windows.Forms | Out-Null; "
    "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
    "$dialog.Description = {prompt}; "
    "$dialog.ShowNewFolderButton = $false; "
    "{start}"
    "if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ Write-Output $dialog.SelectedPath }"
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
    click away instead of a place to walk to again. ``platform`` and ``which``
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
        script = _WINDOWS_SCRIPT.replace("{prompt}", _powershell_quote(PROMPT)).replace(
            "{start}",
            f"$dialog.SelectedPath = {_powershell_quote(folder)}; " if folder else "",
        )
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

    The answer is read as UTF-8 rather than with the machine's locale. A folder
    may be called ``Letöltések``, and on Windows the code page the dialog writes
    in (the console's) and the one Python would decode with (the locale's) are
    different answers to that — which is how a chosen ``Videók`` used to arrive
    full of replacement characters, with the download making a new folder next
    to the one that was picked.
    """
    argv = command(start, platform=platform, which=which)
    if argv is None:
        return None, "There is no folder chooser on this computer."
    run = subprocess.run if runner is None else runner
    try:
        finished = run(
            argv, capture_output=True, encoding="utf-8", timeout=TIMEOUT_SECONDS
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
