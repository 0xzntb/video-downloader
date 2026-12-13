"""The desktop's folder chooser (F13), decided without opening one.

Every test says which machine it is on and which programs it has, so the suite
never depends on the desktop of the computer running it — and never opens a real
dialog, which would be a test nobody could finish on a laptop.
"""

from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path

from viddl import folderpick

LINUX = "linux"
MACOS = "darwin"
WINDOWS = "win32"


def which_only(*names: str):
    """A ``shutil.which`` that finds exactly these programs."""
    return lambda name: f"/usr/bin/{name}" if name in names else None


def finished(returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def test_windows_opens_the_shell_s_folder_browser():
    start = Path("C:/Users/me/Downloads")
    argv = folderpick.command(
        start, platform=WINDOWS, which=which_only("powershell")
    )
    assert argv is not None
    assert Path(argv[0]).name == "powershell"
    # The dialog is a COM object, so it is asked for in the apartment it needs.
    assert "-STA" in argv
    script = argv[-1]
    assert "FolderBrowserDialog" in script
    # The answer leaves as base64, so a folder called "Letöltések" is the one
    # that comes back: the console's code page never sees the name.
    assert "ToBase64String" in script
    assert "Write-Output $dialog.SelectedPath" not in script
    # It opens on the folder in force, and never makes one: a typo should cost
    # a message, not a tree of folders nobody asked for.
    assert str(start) in script
    assert "$dialog.ShowNewFolderButton = $false" in script


def test_a_newer_powershell_is_used_when_that_is_what_the_machine_has():
    argv = folderpick.command(platform=WINDOWS, which=which_only("pwsh"))
    assert argv is not None and Path(argv[0]).name == "pwsh"


def test_a_powershell_path_with_a_quote_survives():
    """A folder may be called ``O'Brien``: the shell's own quoting is used."""
    start = Path("C:/Users/O'Brien")
    argv = folderpick.command(
        start, platform=WINDOWS, which=which_only("powershell")
    )
    assert argv is not None
    assert "'" + str(start).replace("'", "''") + "'" in argv[-1]


def test_a_mac_asks_applescript_to_choose_a_folder():
    argv = folderpick.command(platform=MACOS, which=which_only())
    assert argv is not None
    assert argv[:2] == ["osascript", "-e"]
    assert "choose folder" in argv[2]


def test_a_mac_opens_on_the_folder_in_force():
    start = Path("/Users/me/Downloads")
    argv = folderpick.command(start, platform=MACOS, which=which_only())
    assert argv is not None
    # AppleScript reads a backslash as an escape, so the path is quoted for it.
    assert str(start).replace("\\", "\\\\") in argv[2]


def test_linux_uses_zenity_then_kdialog():
    zenity = folderpick.command(
        Path("/home/me"), platform=LINUX, which=which_only("zenity", "kdialog")
    )
    assert zenity is not None
    assert Path(zenity[0]).name == "zenity"
    assert "--directory" in zenity

    kdialog = folderpick.command(platform=LINUX, which=which_only("kdialog"))
    assert kdialog is not None
    assert Path(kdialog[0]).name == "kdialog"
    assert "--getexistingdirectory" in kdialog


def test_no_desktop_means_no_chooser():
    """An SSH session has neither, and says so instead of failing later."""
    assert folderpick.command(platform=LINUX, which=which_only()) is None
    assert folderpick.choose_folder(platform=LINUX, which=which_only()) == (
        None,
        "There is no folder chooser on this computer.",
    )


def test_the_chosen_folder_comes_back(tmp_path):
    chosen = tmp_path / "Videos"
    chosen.mkdir()
    ran = []

    def runner(command, **kwargs):
        ran.append((command, kwargs))
        return finished(stdout=f"{chosen}\n")

    folder, problem = folderpick.choose_folder(
        platform=LINUX, which=which_only("zenity"), runner=runner
    )
    assert (folder, problem) == (chosen, "")
    _command, kwargs = ran[0]
    # Read rather than drawn, and decoded by one agreed encoding rather than by
    # whatever this machine's locale happens to say.
    assert kwargs["capture_output"] is True
    assert kwargs["encoding"] == "utf-8"


def test_a_folder_named_with_accents_comes_back_whole(tmp_path):
    """``Letöltések\\Videók`` is the folder chosen, not a row of ``�`` (F13).

    The child here writes UTF-8 bytes, the way the Windows dialog is now asked
    to: decoding them by the machine's locale is what used to turn an accented
    folder into a different name, and a download into a new folder beside it.
    """
    chosen = tmp_path / "Letöltések" / "Videók"
    chosen.mkdir(parents=True)

    def runner(command, **kwargs):
        script = "import sys; sys.stdout.buffer.write(sys.argv[1].encode('utf-8'))"
        return subprocess.run([sys.executable, "-c", script, str(chosen)], **kwargs)

    folder, problem = folderpick.choose_folder(
        platform=LINUX, which=which_only("zenity"), runner=runner
    )
    assert (folder, problem) == (chosen, "")


def test_windows_reads_the_answer_as_base64(tmp_path):
    """The dialog's path crosses the console as base64, so no code page hurts it.

    This is the shape the Windows dialog prints: the name is UTF-8 bytes turned
    into ASCII, so an accented folder arrives whole. Reading such an answer as
    text was how a chosen ``Videók`` turned into a folder that did not exist and
    the screen fell back to asking for a typed path (F13).
    """
    chosen = tmp_path / "Letöltések" / "Videók"
    chosen.mkdir(parents=True)
    answer = base64.b64encode(str(chosen).encode("utf-8")).decode("ascii")

    folder, problem = folderpick.choose_folder(
        platform=WINDOWS,
        which=which_only("powershell"),
        runner=lambda *a, **k: finished(stdout=answer + "\r\n"),
    )
    assert (folder, problem) == (chosen, "")


def test_windows_refuses_an_answer_it_cannot_decode():
    """An answer in the wrong shape is a message, not a folder name guessed at."""
    folder, problem = folderpick.choose_folder(
        platform=WINDOWS,
        which=which_only("powershell"),
        runner=lambda *a, **k: finished(stdout="C:\\Users\\me\\Videos\r\n"),
    )
    assert folder is None
    assert "could not be read" in problem


def test_an_answer_that_is_not_a_folder_is_refused(tmp_path):
    """A path that arrived wrong is not handed to a download that would make it."""
    folder, problem = folderpick.choose_folder(
        platform=LINUX,
        which=which_only("zenity"),
        runner=lambda *a, **k: finished(stdout=str(tmp_path / "nowhere")),
    )
    assert folder is None
    assert "not a folder here" in problem


def test_an_answer_in_a_character_set_we_cannot_read_is_refused():
    def runner(command, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\x94", 0, 1, "invalid start byte")

    folder, problem = folderpick.choose_folder(
        platform=LINUX, which=which_only("zenity"), runner=runner
    )
    assert folder is None
    assert "could not be read" in problem


def test_closing_the_dialog_is_not_a_problem():
    """Cancel is an exit code on every chooser, and not something to explain."""
    for stderr in ("", "execution error: User canceled. (-128)"):
        folder, problem = folderpick.choose_folder(
            platform=LINUX,
            which=which_only("zenity"),
            runner=lambda *a, _stderr=stderr, **k: finished(returncode=1, stderr=_stderr),
        )
        assert (folder, problem) == folderpick.CANCELLED


def test_a_dialog_that_cannot_open_says_why():
    folder, problem = folderpick.choose_folder(
        platform=LINUX,
        which=which_only("zenity"),
        runner=lambda *a, **k: finished(returncode=1, stderr="cannot open display:\n"),
    )
    assert folder is None
    assert "cannot open display:" in problem


def test_a_program_that_will_not_start_says_why():
    def runner(command, **kwargs):
        raise OSError("no such file or directory")

    folder, problem = folderpick.choose_folder(
        platform=LINUX, which=which_only("zenity"), runner=runner
    )
    assert folder is None
    assert "no such file or directory" in problem
