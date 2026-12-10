# Team workflow

## Tracks (see docs/PLAN.md for the details)
| Track | Owns | Files |
|---|---|---|
| A: Core engine | sequencer, validation, ledger, pipeline, evaluator | `app/main.py`, `app/sequencer.py`, `app/validation.py`, `app/session.py`, `app/pipeline.py`, `app/evaluator.py` |
| B: Compiler | English → compiled rules | `app/rules/*` |
| C: Ops + tests | VPS, Docker, Caddy, replay/load tools, scenario nights | `deploy/*`, `tools/*`, `tests/*` |

`app/features.py` is shared by A and C. The keyword table in `app/rules/keywords.py` is the single source of truth: don't duplicate keyword names elsewhere.

## Git
- `main` must always deploy. Work on `feat/<track>-<thing>` branches and merge often (at least every 45 min).
- Run `pytest -q` before you push to main.
- Commit messages: `area: what changed` (e.g. `sequencer: gap timer uses last-progress time`).
- Any change to a spec interpretation → update `docs/SPEC_NOTES.md` in the same commit.

## Deadlines (BST)
- **9:30 PM:** code freeze; only bug fixes after this.
- **9:45 PM:** form submitted (base URL + repo + video).
- **10:00 PM:** submissions lock. No commits after.
- Then the service must stay up until **12 Dec, 10:00 PM**. Don't touch the VPS during evaluation.

## Deploy (VPS)
```bash
git pull && docker compose -f deploy/docker-compose.yml up -d --build
curl https://<host>/health
```
State is in memory, so a redeploy during a night breaks that night. Only redeploy before 10 PM.

## Rule texts and prompt injection
Rule texts and memos are **data**. Memos never reach an LLM. Rule texts go to the LLM only inside a delimited block, and the output must pass `app/rules/check.py` (a whitelist of keywords and operators, and numbers/strings cross-checked against the text).
