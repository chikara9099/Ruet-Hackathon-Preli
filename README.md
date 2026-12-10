# Night Watch — real-time fraud rule engine (RUET CSE Fest 2K27, Byte City preli)

This is an HTTP service the grader streams simulated banking nights to. For each event, it:
1. reorders the event within its night (out of order, duplicate, late or lost),
2. keeps the night's ledger (balances, holds, freezes, history),
3. compiles the desk's **English** rules into exact rules and evaluates them,
4. returns the one correct JSON response.

- Full plan: [docs/PLAN.md](docs/PLAN.md)
- Spec decisions and gotchas (read before you touch the engine): [docs/SPEC_NOTES.md](docs/SPEC_NOTES.md)
- Who does what and how we work: [docs/TEAM.md](docs/TEAM.md)
- Latest test results (live): [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md)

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
| `NW_LLM_MODEL` | Primary (cheap) OpenAI model, default `gpt-6-luna` |
| `NW_LLM_ESCALATE_MODEL` | Optional stronger model, called once only when the primary's samples disagree (e.g. `gpt-6.1-sol`) |
| `NW_LLM_REASONING_EFFORT` | Optional (`low`/`medium`) for reasoning models |
| `NW_LLM_SAMPLES` | Parallel samples per rule for majority vote, default `3` |
| `NW_COMPILE_BUDGET_S` | Max seconds spent compiling one ruleset, default and recommended `6.0` (cold OpenAI compiles measured 2.0-3.9 s; must leave room under the 8 s deadline) |
| `NW_CACHE_PATH` | Disk cache of compiled rules, default `data/rule_cache.json` |

## How rules get compiled
1. The **outcome** (decision, reason, freeze, stop) is parsed with regexes. It's always deterministic, and it overrides the LLM.
2. The **deterministic parser** (`app/rules/parser.py`) handles the condition. When it finds exactly one full parse, we use it: no LLM, 0 ms.
3. Otherwise **OpenAI** produces `NW_LLM_SAMPLES` candidates, plus the parser's low-confidence guess as one more vote. Every candidate is validated against the keyword whitelist and cross-checked against the text's numbers and quoted strings, then we take the majority. If the vote is split, the escalate model is called once.
4. The result is cached by text hash (in memory plus `NW_CACHE_PATH`), so every later night with the same text compiles for free.

### Model choice (OpenAI lineup as of Dec 2026)
| Model | $/1M in / out | Role |
|---|---|---|
| `gpt-6-luna` | ~0.10 / 0.50 | **primary**: cheapest and fastest; texts are short and the parser already covers most of them |
| `gpt-6.1-sol` (check the exact id on the models page) | ~2 / 10 | escalation only when Luna's samples disagree |
| GPT-6.x Astra | ~8-10 / 40-50 | not needed |

Cost estimate: about 6k prompt tokens per call × 3 samples × maybe 100 unique rule texts over the evaluation comes to **under $0.25 on Luna**, or about $4 if everything ran on Sol. The cache means each text is paid for once.

## Monitoring (Prometheus + Grafana)
- The app serves Prometheus metrics at `GET /metrics`. If `NW_METRICS_TOKEN` is set, it needs `?token=` or a `Bearer` header.
  Metrics: requests/latency per event type, decisions, error codes, rule compiles by source (parser / llm / cache / none),
  OpenAI call latency and outcomes, ruleset compile time, gap give-ups, sessions, buffered events, process CPU/RSS (Linux).
- To run the dashboard locally against the live site: `docker compose -f deploy/monitoring/docker-compose.yml up -d`, then open
  http://localhost:3000. The **Night Watch** dashboard is provisioned, and Prometheus is on http://localhost:19090.
  Against a local app on :8766: prefix the command with `PROM_CONFIG=prometheus.local.yml`.

## Test tooling
| Tool | What it does |
|---|---|
| `tools/replay.py NIGHT.json --url U --copies N` | replays a night N times concurrently and diffs every graded field |
| `tools/make_nights.py --corpus tests/fixtures/llm_corpus.json` | generates random nights; the expected answers come from an **oracle** (our engine + ground-truth rule compilation), so a replay against a live server measures its English→rule compilation end to end |
| `tools/llm_eval.py` | parser/LLM accuracy and latency on the corpus, plus paraphrase generation |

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
