# Instructions for coding agents

## Before committing: the committed tree must work on its own

The working tree holds many untracked files (demos, CSV extracts, logs,
notes). Some untracked files can end up imported by tracked code, and every
local check (tests, `uvicorn`, `docker build`) reads the working tree, so it
still passes. A fresh clone, a CI job or another person's Docker build then
fails.

Before preparing or making a commit, check that the tracked files don't
depend on untracked ones:

1. **Run the code from a clean export of what will be committed**, not from
   the working tree:

   ```sh
   tmp=$(mktemp -d)
   git archive HEAD | tar -x -C "$tmp"   # after committing, or add the staged files to the export
   (cd "$tmp" && python -c "import app.main")
   rm -rf "$tmp"
   ```

   `git archive` only reads the repository, so this also works where `.git`
   is read-only.

2. **Look for references to untracked files** in tracked ones (imports,
   `COPY` in the `Dockerfile`, scripts, links between docs):

   ```sh
   git status --short | grep '^??' | sed 's/^?? //; s#/$##' | while read -r f; do
       hits=$(git grep -l -F "$(basename "$f")" -- . | grep -vx "$f")
       [ -n "$hits" ] && echo "$f <- $hits"
   done
   ```

   Some matches are only names that look alike (an environment variable
   named like a folder, an endpoint named like a file): check each one.
   This search uses file names, so it misses Python imports
   (`from app.sql_json import …` doesn't contain `sql_json.py`): step 1
   catches those.

3. **Commit what's needed** together with the code that uses it, or remove
   the dependency. Don't commit local files such as `config.env`.

Why: `app/query_params.py` and `app/sql_json.py` were imported by tracked
code from December 2026 but never committed. The committed API crashed at
startup (`ModuleNotFoundError: No module named 'app.sql_json'`) while every
local test and Docker build passed.

## Scope: ask before changing

- **Investigate, explain or plan means no file changes.** When the request is
  to investigate, explain, compare or plan, answer (or write the requested
  document) without modifying code, tests, configuration or data.
- **Plan first for broad changes.** Before a change that touches several
  entities or changes the API's answers, give the plan and the decisions to
  make, and wait for the answer before editing.

## Tests: check the disk first

Before running the test suite through compose, check the free space with
`df -h /`. Each new `DATA_VERSION` leaves the previous cache entries in the
`nginx_cache` volume, and the cache limit (`NGINX_CACHE_MAX_SIZE`, 20 GB by
default) can be larger than the disk. When the disk is full, nginx can't
write its cache and drops connections: dozens of unrelated tests then fail
with `RemoteDisconnected`.

## Commits

- **`.git` is read-only for agents:** don't run `git add` or `git commit`.
  Give an `.sh` script at the repository root instead, run by a person with
  `sh x.sh && rm x.sh`. No `Co-Authored-By` lines in commit messages.
- **Each commit stands on its own:** it must pass the export check above by
  itself, and its message must not describe behaviour that only comes with a
  later commit.
- **Each commit script must pass the pre-commit hooks**
  (`.pre-commit-config.yaml`: ruff check and format, mypy…). A hook that
  fails or reformats a file stops the commit. Before giving the script, run
  it in a scratch clone with the hooks installed:

  ```sh
  repo=$PWD tmp=$(mktemp -d)
  git clone -q . "$tmp"      # then copy the changed files and x.sh into "$tmp"
  (cd "$tmp" && "$repo/venv/bin/python" -m pre_commit install \
      && PATH="$repo/venv/bin:$PATH" sh x.sh)
  ```

  The clone needs a git identity (`GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
  `GIT_COMMITTER_NAME`, `GIT_COMMITTER_EMAIL`) when the user has none set.
  Why: a script checked only with the tests failed on `ruff format`, then
  on `mypy`, when it was run.

## Data

- **Temporary data fixes are fine for testing.** To check an idea or save
  time, you can patch the built database (`data/apigeo.db`) directly, for
  example with a SQL `UPDATE`, an added table or a one-off script.
- **The production fix goes in the earliest step that can fix it.** Fix the
  step of `build_data/` that first reads the original source files and
  produces the wrong value (download, assembly or loading). A full rebuild
  from the source files must then give the right data with no extra step.
- **Not as production fixes:**
  - a SQL patch run on an already-built database;
  - a script that corrects the database after the build;
  - API code that works around wrong data at request time.

  Use these only for testing, and say so.
- **`--migrate-*` options are allowed:** they apply to an existing database
  the same code the full build runs, as a shortcut, not as a separate fix.
- **When the source itself is wrong** and the fix can't be made where it's
  read: report it and ask. Don't add a correction step on your own.
