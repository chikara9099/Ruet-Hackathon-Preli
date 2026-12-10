# Night Watch — real-time fraud rule engine (RUET CSE Fest 2K27, Byte City preli)

This is an HTTP service the grader streams simulated banking nights to. For each event, it:
1. reorders the event within its night (out of order, duplicate, late or lost),
2. keeps the night's ledger (balances, holds, freezes, history),
3. compiles the desk's **English** rules into exact rules and evaluates them,
4. returns the one correct JSON response.

- Full plan: [docs/PLAN.md](docs/PLAN.md)
- Spec decisions and gotchas (read before you touch the engine): [docs/SPEC_NOTES.md](docs/SPEC_NOTES.md)
- Who does what and how we work: [docs/TEAM.md](docs/TEAM.md)

## Endpoints
| Method | Path | |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/decide` | one event in, one response out |

## Run locally
```bash
pip install -r requirements.txt
uvicorn app.main:app --port 8000 --workers 1      # ALWAYS 1 worker: state is in memory
```

## Test
```bash
pytest -q                                          # unit + Night 0 replay
python tools/replay.py tests/fixtures/night0.json --url http://localhost:8000
```

## Environment
| Var | Meaning |
|---|---|
| `OPENAI_API_KEY` | Optional. Turns on the **OpenAI** LLM fallback for rule texts the deterministic parser can't fully parse. Without it, only the deterministic parser runs. |
| `NW_LLM_MODEL` | OpenAI model name, default `gpt-4.1` (set to whatever the team's key has access to) |
| `NW_LLM_SAMPLES` | Parallel samples per rule for majority vote, default `3` |
| `NW_COMPILE_BUDGET_S` | Max seconds spent compiling one ruleset, default `5.0` |
| `NW_CACHE_PATH` | Disk cache of compiled rules, default `data/rule_cache.json` |

## Layout
```
app/main.py          FastAPI app; parses the raw body itself (never lets FastAPI emit 422)
app/validation.py    400 error codes
app/sequencer.py     per-session ordering, gap timeout, duplicates, stale
app/session.py       per-night state
app/pipeline.py      money pipeline (steps 1-7), verdicts, responses
app/features.py      declarative feature table + built-in facts
app/evaluator.py     strict-typed condition evaluation
app/rules/           keyword table, outcome parser, condition parser, LLM fallback, compile cache
tests/               pytest; tests/fixtures/night0.json is the official practice night
tools/               replay / load tools
deploy/              Dockerfile, Caddyfile, docker-compose
```
