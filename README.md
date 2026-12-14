# Shelf

A tracker for your Penguin Classics, Penguin Modern Classics and Vintage Classics.
Tick off the books you own, keep a wishlist, track what you've read and rate each book.

## Try it out

You only need to do steps 1 to 3 once. It takes about 5 minutes.

**1. Install Docker Desktop.**
Download it from <https://www.docker.com/products/docker-desktop/>, install it and open it.
Leave it running in the background while you use Shelf.

**2. Download Shelf.**
On this page, click the green **Code** button, then **Download ZIP**. Unzip the file.
You get a folder called `Modern-classics-main`.

**3. Start Shelf.**
Open a terminal in that folder:

- **Mac:** open the **Terminal** app, type `cd ` (with a space after it), drag the
  `Modern-classics-main` folder into the Terminal window and press Enter.
- **Windows:** open the `Modern-classics-main` folder, click the address bar at the top,
  type `powershell` and press Enter.

Then type this and press Enter:

```sh
docker compose up -d
```

The first time, this downloads Shelf and takes a minute or two.

**4. Open Shelf.** Go to <http://localhost:8080> in your browser. That's it! 🎉

Shelf runs only on your own computer: nobody else can see your shelf, and it works
without an account.

### Using Shelf

- Click **+** under a book to mark it as yours, or ♡ to put it on your wishlist.
- Click the stars to rate a book. Click the same star again to clear the rating.
- Click a cover to open the book: mark it as read, write notes, or edit its details.
- Missing a book? Use **Add book** at the top.
- Search with the box at the top, or press `/` to jump to it.
- Your shelf is saved automatically, in the `data` folder inside the Shelf folder.
  Shelf also makes a backup copy every day in `data/backups` (the last 14 days are kept).
- **Choose cover** in a book's details shows every edition cover Open Library has for it,
  Penguin and Vintage editions first. Click the one you like; it's kept, and included in backups.
- **Import from Goodreads** at the bottom of the page finds the classics in your Goodreads
  library. In Goodreads, go to **My Books → Import and export → Export Library**, download
  the file, and choose it in Shelf. You see what will change before anything does, and it
  never lowers what you've already set (a book marked read stays read, ratings and notes are kept).
- **Export backup** at the bottom of the page saves a copy to a file, and **Import backup**
  brings it back.

### Stopping, starting and updating

Open a terminal in the folder again (step 3), then:

| To… | Type |
|---|---|
| Stop Shelf | `docker compose down` |
| Start it again | `docker compose up -d` |
| Get the newest version | `docker compose pull`, then `docker compose up -d` |

Your shelf is kept when you stop, restart or update. It lives in two normal folders next
to `docker-compose.yml`: `data-postgres` (the database) and `data` (your daily backups,
and the shelf from before it moved into the database). As long as you keep both folders,
your shelf is safe. Deleting them deletes your shelf.

### If something goes wrong

Shelf keeps a copy of your shelf from each of the last 14 days in `data/backups`, named
by date (for example `shelf-2026-12-14.db`). It also makes a copy before every
**Import backup**. To go back to one:

1. Stop Shelf: `docker compose down`
2. Rename the `data-postgres` folder to `data-postgres-old` (keep it until you're sure).
3. In the `data` folder, rename `shelf.db` to `shelf-old.db`, copy the backup you want from
   `data/backups` into `data` and rename the copy to `shelf.db`. Then delete
   `moved-to-postgres.txt` from the `data` folder.
4. Start Shelf again: `docker compose up -d`. It copies the backup into a new database.

If Shelf doesn't start and its log (`docker logs shelf`) says the database has no books but
the shelf already moved there, the database folder was lost or replaced: follow the same
steps to bring back your newest backup.

## Feedback and ideas

Found something broken, or have an idea? I'd love to hear it!
[Open a new issue](https://github.com/johelin/Modern-classics/issues/new/choose) and pick **💡 Suggestion** or
**🐞 Something's broken**. You need a free GitHub account to post.
You can also browse [what others have suggested](https://github.com/johelin/Modern-classics/issues) and add a 👍 or a comment.

## More details

- The starter list (`books_seed.py`) is a selection of well-known titles in each series,
  not the full publisher catalogue. Add missing books with **Add book**, or add them to
  `books_seed.py`: new seed entries are merged in on the next start without touching
  existing data.
- Covers come from Open Library, preferring a Penguin or Vintage edition. Books without
  one get a generated cover in the series' style. Turn photo covers off in the footer.
- Your shelf lives in Postgres (`data-postgres`). Releases before 0.19.10 kept it in
  `data/shelf.db`; the first start of a newer release copies it from there once. Older versions kept it
  in a Docker volume (`shelf-data`); on first start the app copies it from there into
  `data/` if `data/` has no shelf yet. The old volume is mounted read-only and never changed.
- Shortcuts: `⌘K` / `Ctrl+K` or `/` to search, `Esc` to clear.
- `docker compose up -d` runs the newest released version (Docker Hub image
  `johansson99/shelf:odyssey`), not the code in the folder. To run code that isn't
  released yet, use the dev setup under [Releases](#releases).

## Development

```sh
uv venv --python 3.13 && source .venv/bin/activate
uv pip install -r pyproject.toml --group dev   # app + test/lint tools
pytest                                         # tests
ruff check . && ruff format --check .          # lint
```

CI (`.github/workflows/ci.yml`) runs on pull requests to `main` and pushes to `main`:

- **Test**: pytest, then builds the Docker image and checks it serves the app.
- **Lint**: ruff (lint + formatting) and a JavaScript syntax check.
- **Version bumped** (pull requests only): `version` in `pyproject.toml` must be a higher
  semantic version than the one on `main`. Bump it in every PR: the patch number for
  changes within a quarter (0.19.1, 0.19.2, ...), the minor number when a new quarter's
  release name starts (0.20.0).

### Postgres

Shelf runs on SQLite (`data/shelf.db`) unless `DATABASE_URL` is set to a Postgres
database (`postgresql://user:password@host:5432/dbname`, which also works for Amazon RDS).
Both `docker-compose.yml` (production) and the dev setup use Postgres.

- **Moving over:** on its first start with an empty Postgres database, Shelf copies the
  shelf from `data/shelf.db` into it once, checks every book arrived, and only then
  starts. The SQLite file is opened read-only and never changed, so it stays as a way back.
  It then writes `data/moved-to-postgres.txt`: from then on `data/shelf.db` is out of
  date, so if Postgres is ever found empty, Shelf refuses to start rather than silently
  bring back that old copy.
- **Backups:** still every day in `data/backups`, as SQLite files. Any of them can be
  opened, or restored as `data/shelf.db`, without Postgres.
- **Tests:** `pytest` uses SQLite. To run them on Postgres too, start a throwaway server
  and point `SHELF_TEST_DATABASE_URL` at it (each test gets its own database there, which
  is dropped afterwards). CI does both.

```sh
docker run -d --name shelf-test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:17-alpine
SHELF_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres pytest
```

### Kubernetes (dev)

`scripts/k8s-dev.sh` runs Shelf on a local Kubernetes cluster ([k3d](https://k3d.io), k3s in
Docker; `brew install k3d kubectl`). The app and its Postgres database are separate
workloads with their own image tags (`k8s/base`), so one can restart or be upgraded
without the other; `k8s/overlays/dev` adds the dev namespace, data and passwords.

| To… | Type |
|---|---|
| Create the cluster, build and deploy (again after changes) | `scripts/k8s-dev.sh up` |
| See what's running | `scripts/k8s-dev.sh status` |
| Pause it, or start it again | `scripts/k8s-dev.sh stop` / `start` |
| Remove the cluster (data is kept) | `scripts/k8s-dev.sh delete` |

Shelf opens on <https://shelf.localhost> (any `*.localhost` name points to this computer,
no setup needed), and on <http://localhost:8083>. The cluster is reachable from this
computer only. The https certificate is made with [mkcert](https://github.com/FiloSottile/mkcert)
(`brew install mkcert`) and kept in `data-k8s/tls`; run `mkcert -install` once (it asks
for your password) so browsers trust it. Without mkcert, https still works with a
browser warning.
Its data lives in `data-k8s` (`postgres` for the database, `app` for the copied shelf and
backups), so deleting the cluster never deletes it. On the first `up`, a copy of
`data/shelf.db` is moved into the cluster's Postgres; your real shelf is only read.

**Lens / kubectl:** the kubeconfig is `~/.kube/shelf-dev.yaml` (context `k3d-shelf-dev`);
`scripts/k8s-dev.sh kubeconfig` writes it again. In Lens, add it under **File → Add
Cluster** (or the Catalog's **+ → Add from kubeconfig**). Your default kubeconfig is
not changed. With kubectl: `kubectl --kubeconfig ~/.kube/shelf-dev.yaml -n shelf-dev get pods`.

### Releases

Releases are named after a book, one title per quarter, the way Apple names macOS
versions after places. The current name is `release-name` under `[tool.shelf]` in
`pyproject.toml`; the first is **Odyssey**.

Publishing to Docker Hub (`.github/workflows/release.yml`) needs two repository secrets,
set once under **Settings → Secrets and variables → Actions**:

- `DOCKERHUB_USERNAME`: your Docker Hub user name.
- `DOCKERHUB_TOKEN`: a Docker Hub personal access token with **Read & Write** access
  (Docker Hub → Account settings → Personal access tokens).

To release what is on `main`, tag it with the version from `pyproject.toml`:

```sh
git checkout main && git pull
git tag v0.19.1 && git push origin v0.19.1
```

(or create a release with a new `v0.19.1` tag on GitHub). The workflow checks that the tag
matches `pyproject.toml` and is on `main`, builds the image, checks it serves the app, and
pushes it for Intel and ARM (including Apple Silicon) as `<user>/shelf:0.19.1`,
`<user>/shelf:0.19`, `<user>/shelf:odyssey` and `<user>/shelf:latest`. It then creates the
GitHub release, titled for example **v0.19.1 · Odyssey**.

**Dev first, then production.** Merged changes are tried in dev; production only
changes when you release. `docker-compose.dev.yml` runs next to your real shelf with its
own project, containers, ports and data folders, so it never touches it:

| To… | Type | Opens |
|---|---|---|
| Try what is merged on `main` (the code in this folder) | `docker compose -f docker-compose.dev.yml up -d --build` | <http://localhost:8081>, data in `data-dev` |
| Try a published version | `SHELF_TAG=0.19.1 docker compose -f docker-compose.dev.yml --profile release up -d shelf-release` | <http://localhost:8082>, data in `data-release` |
| Stop dev | `docker compose -f docker-compose.dev.yml --profile release down` | |

Dev runs on Postgres (see above), and starts with an empty shelf. To try it with your own books, copy your shelf first:
`mkdir -p data-dev && cp data/shelf.db data-dev/shelf.db`.

When you're happy, release (tag) the version, then update production:
`docker compose pull && docker compose up -d`. Production runs the `odyssey` tag, the
newest release named Odyssey. When a new quarter's release name starts, change
`odyssey` in `docker-compose.yml` to match. To go back to an earlier version:
`SHELF_TAG=0.19.1 docker compose up -d`.

To run a published version instead of building it, keep your shelf in a `data` folder
next to where you run it:

```sh
docker run -d --name shelf -p 127.0.0.1:8080:8000 -v "$PWD/data:/data" <user>/shelf:0.19.1
```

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

The agents read only the owner's Slack channels, never GitHub issues or pull requests.
To act on a suggestion from an issue, the owner posts it in `#feature-beature`.

Manage the scheduled tasks at <https://claude.ai/code/routines>.
