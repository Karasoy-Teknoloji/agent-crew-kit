# kit_core: the modules both sides share

A problem is solved once, here. Every repo that uses a module holds a pinned copy of it in the same folder and puts its own names, settings
and texts in a thin layer outside this folder.

| Want | Command |
|---|---|
| Is it solved already, here or on the other side? | `python3 tools/kit_core/upstream_check.py --find <topic or file>` |
| Is a copy still what the core has? | `python3 tools/kit_core/core_sync.py status`; in your CI `--core <fresh clone> status --pins origin/main` also finds an edited pin |
| Take a module, or a newer version | `core_sync.py take <module>` |
| Give a fix back | `core_sync.py offer <module>`, raise its version in `manifest.json`, run its tests, commit, `take` on each side |
| Take everything newer, e.g. from a daily job | `core_sync.py update`, then commit on a branch, run the tests and review it like any change |
| Roll back | `core_sync.py take <module>@<older version>`; `update` then waits for a version newer than the one you left |
| Stop changes made in a copy | `core_sync.py gate` in the pre-commit hook of your repo (exit code 3: refuse) |

## A module

- Files in this folder, tests in `tests/`, one entry in `manifest.json`: `version`, `files`, `needs`.
- Imports the standard library and other core modules only. What differs between users comes in as a parameter (see the end of the help
  text of `ci_wait.py`), never as an `if` for one of them.
- Any change raises the version: the last number for a fix, the middle one for something new, the first one when a layer must change.

## Contributing

Work in a clone of the core. Run `python3 tools/kit_core/core_sync.py install-hook` once: git then checks every commit and push for names,
hosts, ids and paths of your own setup. It needs your private word list (`core_sync.py --help`), which stays outside this repo.

Tests: `python3 -I -m unittest discover -s tools/kit_core/tests`
