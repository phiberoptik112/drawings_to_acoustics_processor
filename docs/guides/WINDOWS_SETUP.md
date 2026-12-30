# Running on Windows (from the git repo)

How to run the Acoustic Analysis Tool from source on a Windows 10/11 machine
and keep it current with `git pull`. To build a standalone `.exe` instead, see
[`../../build/README_BUILD.md`](../../build/README_BUILD.md).

## 1. Install the prerequisites (once)

| Tool | Where | Notes |
|---|---|---|
| Python 3.12 | https://www.python.org/downloads/windows/ | 3.10 to 3.13 also work. Keep **"py launcher"** ticked. Untick "Install for all users" if you have no admin rights. |
| Git for Windows | https://git-scm.com/download/win | The default options are fine. It signs you in to GitHub the first time you clone. |
| Tesseract OCR *(optional)* | https://github.com/UB-Mannheim/tesseract/wiki | Only needed to import component schedules from images or scanned PDFs. |

Do not use the `python` that opens the Microsoft Store. `setup_windows.bat`
looks for the `py` launcher first.

## 2. Clone the repo

In PowerShell or Command Prompt, from a folder **outside OneDrive** (for
example `C:\dev`):

```bat
git clone https://github.com/phiberoptik112/drawings_to_acoustics_processor.git
cd drawings_to_acoustics_processor
git checkout release
```

`release` is the user-facing branch. Check out a different branch only when you
are asked to test unreleased work.

## 3. Copy the materials database

`materials/` is kept out of git because the materials data is proprietary.
Copy the whole `materials` folder from your Mac (USB drive, network share,
etc.) into the cloned folder, so you have:

```
drawings_to_acoustics_processor\materials\acoustic_materials.db
drawings_to_acoustics_processor\materials\optimum_rt_speech.csv
```

Without it the app still runs but uses a small built-in materials list and
default RT60 targets.

## 4. Run it

Double-click **`run_windows.bat`**. The first run creates `.venv` and installs
the dependencies (a few minutes), then starts the app. Later runs start
straight away.

Leave the console window open: errors and status messages show up there.

## Updating

```bat
git pull
```

Then double-click `run_windows.bat` again. If `requirements.txt` changed, it
reinstalls the dependencies before starting. To force a reinstall, run
`setup_windows.bat`, or delete the `.venv` folder.

## Where your data goes

Project databases are stored in `C:\Users\<you>\Documents\AcousticAnalysis\`.
On machines where OneDrive manages the Documents folder, this is the local
`C:\Users\<you>\Documents` folder, not the OneDrive one, so it does not appear
under OneDrive in File Explorer. That is intentional: syncing a live SQLite
database through OneDrive can corrupt it.

If an earlier version already created a database in
`C:\Users\<you>\Library\Application Support\AcousticAnalysis\`, the app keeps
using that one. Database Settings on the start screen shows the file in use.

## Troubleshooting

| Problem | Fix |
|---|---|
| "No supported Python found" | Install Python 3.12 from python.org with the py launcher, then run `run_windows.bat` again. |
| `pip install` fails with SSL or connection errors | Usually a company proxy. Set `HTTPS_PROXY` (ask IT for the value) in the console and run `setup_windows.bat` from it. |
| Image/PDF schedule import fails with "tesseract is not installed" | Install Tesseract OCR (above), or set `TESSERACT_EXE` to the full path of `tesseract.exe`. |
| Anything else | Run `run_windows.bat` from a console so the window stays open, and keep the output for debugging. |
