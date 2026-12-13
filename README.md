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

## Bug-fix and feature agents

Two Claude Code cloud scheduled tasks find bugs, fix them and build requested features,
using Slack for requests, updates and approvals. They work from what is pushed to GitHub,
not local changes.

| Agent | Runs (Europe/Stockholm) | What it does |
|---|---|---|
| 🔍 Nosy Nelly | Daily at 08:00 | Reviews the code and runs the tests to find bugs. Posts a scan summary in `#nosy-nelly` and one message per new bug in `#bob-the-builder`. Never changes code. |
| 🔨 Bob the Builder | Daily at 09:00, or on demand | Posts a short proposal in `#micro-manager` for each new bug in `#bob-the-builder` and each new feature request in `#feature-beature`. Builds only what is approved, then opens a pull request. |

To run Bob outside his schedule, for example right after approving a proposal, ask Claude
Code to run him, or use **Run now** on his scheduled task page.

**Bugs**

1. Nosy Nelly reports a bug in `#bob-the-builder` with an ID like `BUG-20261214-1`.
2. Bob posts a proposal in `#micro-manager` (problem, fix, how, risk) and tags the owner.

**Features**

1. The owner posts a request as a top-level message in `#feature-beature`. Only the
   owner's messages count.
2. Bob replies in the request's thread with an ID like `FEAT-20261214-1` and posts a
   proposal in `#micro-manager` (request, plan, how, risk). If the request is unclear, he
   asks one question in the thread instead and proposes once the owner has answered there.

**Then, for both**

3. The owner reacts ✅ to approve or ❌ to reject. Only the owner's reactions count.
4. On approval, Bob builds it on a `bob/<id>` branch, adds tests, runs the tests and lint,
   bumps the version (patch for a bug, minor for a feature) and opens a pull request. He
   replies with the link in the proposal's thread, and for a feature in the request's thread too.
5. The owner reviews and merges the pull request. The agents never merge.

Manage the scheduled tasks at <https://claude.ai/code/routines>.
