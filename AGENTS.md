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
