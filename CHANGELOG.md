# Changelog

What changed in Viddl, newest first, written for someone deciding whether to
update: what it does now, what it did before, and what that costs.

The format is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
numbers are the `version` in `pyproject.toml`.

**Nothing has been tagged yet.** Everything the current version does sits under
*Unreleased*. The first release will move that section down under its number and
date, and later work will collect under a fresh *Unreleased* heading until the
next one — so a reader can always tell what they have from what they do not.

## [Unreleased]

### Added

- **The app.** A full-screen terminal program that turns a pasted link into a
  file: a link box, a qualities list with a size next to each row, a progress bar
  with speed and time left, and the saved file's full path at the end. Mouse and
  keyboard both work everywhere. It is one runtime dependency, `textual` — the
  rest is the standard library.
- **A quality list you can read before choosing.** Rows are grouped by what they
  are (video with sound, video alone, sound alone), and a size is marked as an
  estimate (`~1.6 MB`) when it is one — a figure that a conversion will change.
- **Downloads that survive a bad connection.** An interrupted download resumes
  where it stopped instead of starting again from zero, and *Cancel* really
  stops: the engine is ended and the partial file is left as a file rather than
  keep being written by a process nobody is watching.
- **The engine finds, installs and updates itself.** `viddl --update` fetches a
  newer yt-dlp, which is the answer to "this link worked last week". Stale
  engines are mentioned on screen once they are a month old.
- **Nothing downloaded is trusted blindly.** Every helper Viddl fetches — yt-dlp,
  ffmpeg — is checked against a published SHA-256 before it is written to its
  final path; a mismatch is refused and deleted, and a mirror that publishes only
  an MD5 is not used at all. The app's own folder is `0700` and its log is
  `0600`.
- **ffmpeg, offered rather than demanded.** Rows that need it say so, and a
  button installs it if it is missing; the copy Viddl installs is verified and
  kept private like the engine.
- **A folder you can choose before downloading.** The qualities screen says
  where the file will land, and *Change folder* (or `Ctrl+S`) opens the
  desktop's own folder chooser — Windows' folder browser, macOS' *Choose
  folder*, `zenity` or `kdialog` on Linux — and points the rest of the run at
  what you pick there, rather than starting the app again with a flag or
  finding the file somewhere unexpected afterwards. A machine with no desktop
  gets a box to type the path into instead. The choice is remembered for the
  next run too, exactly as choosing one on the page already was; `--download-dir`
  and `VIDDL_DOWNLOAD_DIR` still outrank it.
- **Audio only**, as the original M4A with no re-encode, or as MP3, Opus or FLAC
  at chosen bitrates.
- **Subtitles, details and cover images** can be ticked on the qualities screen
  and land beside the file.
- **Playlists.** A playlist link offers a checklist of its videos (up to 200, and
  it says how many were left out rather than pretending to be complete), then
  downloads them one at a time — four at once is not faster on a throttled
  account, and it makes "which one is this?" unanswerable. A stopped queue keeps
  what it has and *Download the rest* carries on without fetching the finished
  files again.
- **Search by name.** Type words instead of a link and Viddl looks them up, so
  the app is not a box that rejects everything that is not a URL.
- **Sites that want you signed in.** A *Sign in with my browser* row lets yt-dlp
  use the cookie store the browser already has, for one site, for that download.
  Viddl never reads a cookie and writes nothing down.
- **Live streams** are recorded from the current point, or from the start when
  asked; stopping keeps what arrived as a real file.
- **A browser hand-off.** An extension (Chrome/Chromium and Firefox, both bundled
  and installable from the app) sends the page's link to the app. A hand-off only
  *pre-fills* the link box: it never starts a download, and repeated hand-offs in
  a burst are collapsed into one. `SECURITY.md` states what a hostile page can
  and cannot achieve, and where each guarantee is enforced.
- **`viddl --web`**: a local page, bound to `127.0.0.1`, behind a random token
  that is compared with `compare_digest`, refusing foreign `Origin`s and any
  `Host` but loopback. A convenience for a browser tab, not a service.
- **A `--web` page you can find your way around.** A step trail at the top says
  where you are and takes you back to an earlier step, *Start over* is always one
  click away, and `/` jumps to the link box while `Esc` backs out. The recent
  list the app's *Recent* screen shows appears under the form — picking a row
  looks its link up again rather than downloading it, and *Copy path* puts the
  file's address on the clipboard — the save folder can be changed (*Browse…*,
  or *Ctrl*+*S*, opens the computer's own folder chooser, the same dialog the
  app opens) and is remembered in the settings file, and the page follows the
  system's light or dark scheme until one is pinned.
- **A scriptable path.** `--plain` prints line-by-line progress with no
  full-screen drawing, `--yes` takes the best row without asking, and `--json`
  answers in a shape another program can read. Accents are folded to ASCII so a
  legacy console can show them.
- **Explanations, not exit codes.** Twenty-one rules turn the engine's own words
  into a sentence with something to do next — private video, deleted video, a
  login the site wants, an address that does not resolve, a full disk — and
  `viddl --doctor` prints the version, the engines, the folders, the language,
  the network waits and which environment variables are in force.
- **English and Spanish.** A Spanish computer gets Spanish explanations without
  configuring anything, `--lang` chooses per run, and an unsupported language is
  refused rather than quietly answered in English. The screens' own words are
  still English, which the README says plainly rather than implying otherwise.
- **Three colour schemes** — dark, light and high-contrast, or `auto` to follow
  the terminal — with contrast measured rather than eyeballed. `NO_COLOR` and
  `TERM=dumb` are obeyed, and the full-screen app has a screen-reader-friendly
  path.
- **It remembers the useful things and no more.** The last fifty completed
  downloads, and the folder you chose — written into the optional settings file
  that `--set`, the app and the page share, so whichever chose last is where the
  next run starts. Other settings are written only if you ask for them. A link is
  written down only when a download of it finishes, since links can carry signed
  tokens.
- **A window title that says how it is going** — percentage, position in a
  playlist and the video's name, cleaned of anything that could reorder or
  escape the title.
- **One-click launch on Windows.** The installer leaves a **Viddl** icon in the
  Start menu and on the Desktop; it opens the app in Windows Terminal where it
  is installed, and in a console window otherwise. It works for a `pipx`
  install too: the icon runs a launcher `--install-shortcut` writes into
  Viddl's own folder, so no checkout has to stay around. `install.ps1 -NoShortcut`
  skips it, and `viddl --install-shortcut` / `--uninstall-shortcut` put the
  icons back or take them away again.
- **Installers for both platforms** that work for one account: a private virtual
  environment, a launcher on the user `PATH`, and the `viddl://` handler.
  `uninstall.sh` / `uninstall.ps1` take it all back out again.

### Fixed

- **"Change folder" opens the chooser even after a folder was chosen.** The
  remembered folder was written into the PowerShell script as text, and
  PowerShell reads the typographic quotes a wrongly decoded name can hold
  (`”`, `‚`) as quotes of its own — so the script became a parse error and no
  dialog opened at all. The folder now reaches the dialog in the child's
  environment, which nothing parses. A remembered folder that no longer exists
  is not used as the place to open on.
- **A folder with accents in its name survives the chooser.** The dialog's
  answer was decoded with the machine's locale while the dialog wrote it in the
  console's code page — on Windows those are often two different answers — so a
  folder called `Letöltések\Videók` came back as replacement characters and the
  download made a new folder beside the one that was picked. On Windows the
  dialog now prints its answer as base64, so the name never passes through a
  code page at all (everywhere else it is read as UTF-8), and a path that is not
  an existing folder is refused and handed to the box that takes a typed path
  instead of to a download.
- **A short window scrolls instead of hiding its last row.** The footer docks
  over the bottom of the window, but a screen laid its panel out against the
  full height anyway, so on a terminal shorter than roughly 22 rows the panel
  drew its last lines *under* the footer — the buttons on the qualities screen
  among them — and scrolling could not help, because the row the scroll ended on
  was the one the footer covered. The row the footer occupies is now reserved:
  the panel ends above it at every height, and the wheel and Tab reach the rest.
- **A narrow window wraps instead of cutting text off.** At forty-four columns
  and below, a quality row's note ended in an ellipsis, and the buttons —
  *Change folder* among them — were laid out in a row wider than the panel, so
  the last ones were not drawn at all. Rows now put the note on a line of its
  own and break it themselves, the buttons and extras stack, the footer keeps
  its keys and drops the words, and the link box's example shortens to fit. At
  twenty-six columns the size moves onto its own line so the note is not left
  four cells wide, the example shortens again to `Link…`, and a key that does
  not fit whole is left off the bar instead of being sliced in half (the `F1`
  page still lists it). A panel taller than the window also starts at its first
  row, so a title is no longer scrolled out of sight by the centring it used to
  get.
