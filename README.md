# Shelf

A personal tracker for Penguin Classics, Penguin Modern Classics and Vintage Classics.
Mark what you own, keep a wishlist, track reading and rate each book.

## Run

```sh
docker compose up -d --build
```

Open http://localhost:8080. The app only listens on localhost.

Your data lives in the `shelf-data` Docker volume, so it survives rebuilds.
Use **Export backup** in the footer to save a JSON copy; **Import backup** restores it.
`docker compose down -v` deletes the volume and everything in it.

## Notes

- The starter list (`books_seed.py`) is a selection of well-known titles in each series,
  not the full publisher catalogue. Add missing books with **Add book**, or add them to
  `books_seed.py`: new seed entries are merged in on the next start without touching
  existing data.
- Covers come from Open Library, preferring a Penguin or Vintage edition. Books without
  one get a generated cover in the series' style. Turn photo covers off in the footer.
- Shortcuts: `⌘K` or `/` to search, `Esc` to clear.

## Development

```sh
pip install -r requirements-dev.txt   # Python 3.13
pytest                                # tests
ruff check . && ruff format --check . # lint
```

CI (`.github/workflows/ci.yml`) runs on pull requests to `main` and pushes to `main`:

- **Test**: pytest, then builds the Docker image and checks it serves the app.
- **Lint**: ruff (lint + formatting) and a JavaScript syntax check.
- **Version bumped** (pull requests only): `version` in `pyproject.toml` must be a higher
  semantic version than the one on `main`. Bump it in every PR.

## Bug-fix agents

Two Claude Code cloud scheduled tasks look for bugs and fix them, using Slack for
updates and approvals. They work from what is pushed to GitHub, not local changes.

| Agent | Runs (Europe/Stockholm) | What it does |
|---|---|---|
| 🔍 Nosy Nelly | Daily at 08:00 | Reviews the code and runs the tests to find bugs. Posts a scan summary in `#nosy-nelly` and one message per new bug in `#bob-the-builder`. Never changes code. |
| 🔨 Bob the Builder | Hourly, 08:00–22:00 | Posts a short proposal for each new bug in `#micro-manager`: the problem, the fix and how. Fixes a bug only after it is approved, then opens a pull request. |

1. Nosy Nelly reports a bug in `#bob-the-builder`.
2. Bob posts a proposal in `#micro-manager` and tags the owner.
3. The owner reacts ✅ to approve or ❌ to reject. Only the owner's reactions count.
4. On approval, Bob fixes the bug on a `bob/<bug-id>` branch, runs the tests and lint,
   bumps the version and opens a pull request. He replies in the proposal's thread with the link.
5. The owner reviews and merges the pull request. The agents never merge.

Manage the scheduled tasks at <https://claude.ai/code/routines>.
