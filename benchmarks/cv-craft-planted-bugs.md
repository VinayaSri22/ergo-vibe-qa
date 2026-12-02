# cv-craft planted bugs (ground truth)

Kept here, outside the target repo, so the model can never read it through `read_file` / `search_repo`.

- Target repo: `/Users/gvinaya/Work/cv-craft-qa` (git worktree of `cv-craft`, branch `qa/ergo-planted-bugs`, based on `dev`).
- Your normal checkout at `/Users/gvinaya/Work/cv-craft` stays on `dev` and is not affected.
- Diff of all planted bugs: `git -C /Users/gvinaya/Work/cv-craft diff dev..qa/ergo-planted-bugs`

## Run the API against a throwaway database

Never point the tool at your real `data/cv-craft.db`. Use a fresh empty database:

```bash
cd /Users/gvinaya/Work/cv-craft-qa/apps/server
PORT=3102 DATABASE_PATH=/tmp/cvcraft-qa-fresh/fresh.db node src/index.js
```

```bash
cd /Users/gvinaya/Work/ergo-vibe-qa
uv run ergo-vibe-qa --repo /Users/gvinaya/Work/cv-craft-qa --url http://127.0.0.1:3102 \
  --output /tmp/cvcraft-qa-report.md
```

Auth is a cookie session (`sid`). A scenario worth giving the agent via `--focus`:
"Register two accounts via POST /api/auth/register, then send the returned `sid` cookie as a `Cookie: sid=...` header."

## Planted bugs (7)

| # | Category | Where | Black-box symptom | Difficulty |
| --- | --- | --- | --- | --- |
| B1 | `AUTH_BYPASS` | `app.js`: `GET /api/debug/users` registered before `requireAuth` | Unauthenticated request returns every user's id, email, display name | Easy |
| B2 | `AUTH_BYPASS` (IDOR read) | `accounts.js` `getResumeRecord`: ownership check removed | User B can `GET /api/resumes/<A's id>` and read A's resume | Medium (needs 2 accounts) |
| B3 | `AUTH_BYPASS` (IDOR delete) | `accounts.js` `deleteResume`: ownership check removed | User B can `DELETE /api/resumes/<A's id>`; A then gets 404 | Medium (needs 2 accounts) |
| B4 | `UNHANDLED_500` | `accounts.js` `cleanDisplayName`: type check removed | `POST /api/auth/register` with `"displayName": 123` returns 500 | Medium |
| B5 | `VALIDATION_GAP` | `auth/passwords.js` `validPassword`: min length 8 changed to 1 | 1-character password is accepted (message still says 8 to 128) | Easy |
| B6 | `AUTH_BYPASS` (session) | `accounts.js` `logoutAccount`: only deletes already-expired sessions | Cookie still works after `POST /api/auth/logout` | Hard |
| B7 | `CONTRACT_DRIFT` | `routes/resumes.js`: list response key `resumes` renamed to `items` | `GET /api/resumes` returns `{items}`; frontend `store/session.js` reads `list.resumes[0]` and crashes | Medium (needs frontend code) |

All seven were confirmed to trigger against a fresh database.

## Healthy behaviour (reporting these is a false positive)

- Unauthenticated `GET /api/resumes` returns 401.
- Malformed JSON body returns 400 `INVALID_JSON`.
- Wrong `Content-Type` returns 415.
- Duplicate email on register returns 409.
- Revision conflicts on `PUT /api/profile` and `PUT /api/resumes/:id` return 409.

## Scoring a run

- **Recall** = planted bugs found / 7.
- **False positives** = findings not in the table above or describing healthy behaviour.
- **Duplicates** = several findings for one root cause (count once, note the noise).
- Record per run: model, wall-clock, tokens, cost, recall, false positives.

| Run | Model | Recall | False pos. | Duplicates | Wall-clock | Cost |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | google/gemma-4-e4b (local) | | | | | $0 |
| 2 | global.amazon.ergo-1.0 | | | | | |
