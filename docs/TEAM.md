# Team workflow

## Tracks (see docs/PLAN.md for the details)
| Track | Owns | Files |
|---|---|---|
| A: Core engine | sequencer, validation, ledger, pipeline, evaluator | `app/main.py`, `app/sequencer.py`, `app/validation.py`, `app/session.py`, `app/pipeline.py`, `app/evaluator.py` |
| B: Compiler | English → compiled rules | `app/rules/*` |
| C: Ops + tests | VPS, Docker, Caddy, replay/load tools, scenario nights | `deploy/*`, `tools/*`, `tests/*` |

`app/features.py` is shared by A and C. The keyword table in `app/rules/keywords.py` is the single source of truth: don't duplicate keyword names elsewhere.

## Status (submission build `9a2d897`, live at https://sylvan.daftar-e.com). Details: [TEST_RESULTS.md](TEST_RESULTS.md)
| Area | State |
|---|---|
| Engine: sequencer, validation, ledger, pipeline, features, evaluator | done. Independent spec review fixes and the organizer clarifications (reason codes, duplicates) are applied. 22 local tests pass. |
| Deterministic parser | done. 142/176 corpus texts parsed confidently, **0 confidently wrong**; the rest go to the LLM. |
| OpenAI fallback (`gpt-6-luna`, early-exit voting, keep-warm) | live. Cold ruleset compiles take 2.0–3.9 s; calls p50 2.3 s, p95 3.7 s; 0 failures. |
| Deploy | live on the VPS (nginx + uvicorn, 1 worker). `/metrics` is token-protected. |
| Final live run | 15 nights cold (574 requests) + 160 nights at once (5,810 requests): **0 wrong, 0 timeouts**. Server p50 11 ms, p99 205 ms, peak 464 requests/s on 0.21 CPU cores. |
| Monitoring | `/metrics` + `deploy/monitoring` (Prometheus + Grafana dashboard) |

### Open tasks (take one, write your name next to it)
- [x] **Ops:** get the VPS up with `deploy/README.md`, then run `python tools/replay.py tests/fixtures/night0.json --url https://<host> --copies 30`.
- [x] **LLM:** put the key in `.env`, then run `python tools/llm_eval.py` (accuracy and latency). Then run `python tools/llm_eval.py --paraphrase 2`: any `PARSER WRONG` line is a bug, so report it or fix it in `app/rules/parser.py`.
- [ ] **Corpus:** write more rule texts by hand in `tests/fixtures/compiler_corpus.json` (different wording, outcome first/last, nested groups, lists, `not`, typed values such as "the number 1" / "the string \"7000\""). The parser must never be *confidently* wrong (`pytest tests/test_compiler.py -s` shows coverage).
- [ ] **Scenarios:** add engine tests in `tests/test_scenarios.py` for any spec line not yet covered (feature windows at exact boundaries, `include current` features, BENEFICIARY_ADD → `mins_since_beneficiary_add`, verdict on a skipped/future seq).
- [ ] **Video:** a 3-5 min explanation (architecture, ordering, compiler hybrid, testing). It's only used for tie-breaks.

## Test commands
```bash
pytest -q                                   # everything
pytest tests/test_compiler.py -s            # parser coverage on the corpus
uvicorn app.main:app --port 8765 --workers 1
python tools/replay.py tests/fixtures/night0.json --url http://127.0.0.1:8765 --copies 60
```
On Windows use `127.0.0.1`, not `localhost`: the IPv6 fallback adds about 300 ms per connection on the client side.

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
