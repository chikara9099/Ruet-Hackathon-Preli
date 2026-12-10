# Night Watch — Build Plan (RUET Byte City preli, 6–10 PM)

## Context
The repo is empty, with Python 3.13 and Node 22 installed locally. We must ship a public HTTPS service with `GET /health` and `POST /decide`. It replays simulated banking nights: it reorders messy delivery, keeps a per-night ledger, compiles English fraud rules into exact rules, and returns one deterministic answer per event. Scoring is 100 marks plus Taka saved. The biggest weights are **Facts 18, Rule engine 14, Concurrency 12, OOO 12, Consequences 12**. Almost every mark depends on two things: (a) compiling the rules exactly, and (b) a strictly sequential, deterministic engine per session.

Decisions taken: **Python + FastAPI**, a **hybrid compiler (deterministic parser first, Claude LLM fallback)**, and a **VPS (Docker + Caddy HTTPS)**.

Safety and injection: `memo`, names and rule texts are *data*. Memos never reach an LLM. Rule texts go to the LLM only inside a fenced data block, with a strict JSON schema. A whitelist validator then rejects any fact or operator that is not in the keyword table, so an injected text cannot do anything beyond producing a wrong rule.

---

## Architecture (one process, one uvicorn worker, all state in memory)

```
app/
  main.py         raw-body JSON parse (NO FastAPI model validation → never emits 422), /health, /decide
  validation.py   per-type field schema table → 400 codes
  sequencer.py    per-session ordering: next_seq, buffer, futures, gap timer, dedupe, stale
  session.py      Session state: config, accounts, ruleset, history, stored responses, holds, freezes, capacity
  pipeline.py     money pipeline steps 1–7, verdicts, non-money ACK, explanation text
  features.py     declarative FEATURES table + one generic computer + built-in facts
  evaluator.py    condition tree eval with STRICT JSON typing
  rules/
    keywords.py   keyword table = single source of truth (feeds parser lexicon, LLM prompt, validator)
    outcome.py    regex parser for decision/reason/freeze/stop (always deterministic)
    parser.py     deterministic condition parser (lexicon + grouping grammar)
    llm.py        Claude fallback: structured output, 3 parallel samples, vote
    check.py      cross-checks (numbers, quoted strings, keywords, ops/types)
    compile.py    orchestration, cache (memory + disk JSON), in-flight dedupe, 6.5 s budget
tests/            night0 replay, scenario nights, compiler corpus
tools/replay.py   plays a night file against a URL with waves/ooo/dups/drops; load.py (30-burst)
Dockerfile, Caddyfile, docker-compose.yml
```

Rule: **uvicorn `--workers 1`**. All mutation runs synchronously inside one session's turn (no `await` in the middle of applying an event), so asyncio gives atomicity for free. That takes care of the Concurrency marks, with no locks on balances.

---

## 1. Sequencer (OOO 12, Idempotency 9)
For each session: `next_seq`, `processed{seq→(status, body, payload_hash)}`, `skipped:set`, `pending{seq→(payload_hash, future, arrival_t)}`.

On a valid event with seq `s`:
1. `s` is in `processed`: if the hash is equal, return the stored response (also a stored 422). If not, return `409 PAYLOAD_MISMATCH`.
2. `s` is in `pending`: if the hash is equal, await the same future. If not, return 409.
3. `s` is in `skipped`, or `s < next_seq`: return `409 STALE_SEQ`.
4. `s == next_seq`: process it, then drain the consecutive pending events and resolve their futures.
5. `s > next_seq`: buffer it and await its future. Arm a gap timer with deadline = earliest arrival among buffered events + `gap_timeout_ms`. When it fires, mark every missing seq below the lowest buffered one as skipped and drain. If another gap remains, its deadline is based on *that* buffered event's arrival time. Because of this, no request waits more than about 1.5 s.

Details:
- The payload hash is canonical JSON (sorted keys) **without `received_at`**. That field has no order and "no step uses it".
- An invalid (400) event is never buffered or stored, and it doesn't take the seq's turn. Run validation before the sequencer, except for the 409 checks.
- Start compiling RULES_UPDATE as soon as it arrives, even while it is still buffered, so the result is ready when its turn comes. Its turn `await`s the compile, and later events queue behind it.
- Keep processing inside try/except. On an internal error, store a safe fallback response so the session never wedges.
- GC a session 15 min after SESSION_END.

## 2. Validation (7)
Parse the raw body with `json.loads(parse_constant=reject)`. Anything that isn't an object → `MALFORMED_JSON`. Then check in this order: envelope → `UNKNOWN_TYPE` → `UNKNOWN_SESSION` (anything except SESSION_START with an unknown session) → required fields per type (absent or null → `MISSING_FIELD`, but `memo` is optional and `counterparty.first_seen` must be present and may be null) → types and values → `UNKNOWN_ACCOUNT` (account_id, plus counterparty on INTERNAL).
- Integers are `type(x) is int`, and **bool is rejected**. amount > 0, seq ≥ 1.
- Timestamps must match `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$` and parse to a real date. first_seen must be `YYYY-MM-DD`.
- Enums: rail, entry_mode, verdict, segment, age_band. Booleans: success. Customer block: all fields, typed.
- `received_at < ts` → INVALID_FIELD. Valid events never do this, so flagging it is safe.
- Use one table, `SCHEMA[type] = {field: checker}`, plus nested block schemas.

## 3. Ledger and pipeline (Ledger 10, Consequences 12)
Each account has an `available` balance, a `frozen` flag, `holds{seq→{amount, account, internal_to, open}}`, and `capacity_used[(date,hour)]` keyed on the Dhaka hour of the event's ts.

Steps as in §10.2:
1. Money-in (SALARY_CREDIT, REMITTANCE_IN): credit (even when frozen) → APPROVE `["NONE"]`.
2. Frozen account → DECLINE `["ACCOUNT_FROZEN"]`.
3. `available < amount` → DECLINE `["INSUFFICIENT_FUNDS"]`.
4. Rules.
5. HOLD with capacity used up → APPROVE `["HOLD_CAPACITY_EXCEEDED"]`, keeping matched_rules.
6. Freeze action when the result is DECLINE and any matched DECLINE rule has `freeze:true`.
7. Apply the money effect and store.

APPROVE debits the account. An INTERNAL APPROVE credits the receiver immediately. HOLD reserves the amount, uses one unit of capacity, and opens a hold.

**Verdicts:** these only act when the stored decision is HOLD and the hold is still open. FRAUD releases the reserved amount and LEGIT captures it (plus the INTERNAL credit). Separately, a FRAUD verdict on any *processed* TRANSFER adds its counterparty to `confirmed_fraud_payees` (night-global). A ref_seq that was never processed, is still in the future, or was skipped has no effect.

**Combining decisions (spec is silent; isolate in one function `combine()`):** among matched rules in evaluation order, the final decision is the strictest (DECLINE > HOLD > APPROVE). reason_codes = matched rules' reasons in order, deduplicated, with NONE dropped (if nothing is left → `["NONE"]`). With no match, use the default decision and reason. Keep this behind a constant so it can be changed quickly.

Response: decision, reason_codes, matched_rules, actions, balance_after (available after the event), facts, and explanation. Explanation format: `"HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: k=v, ..."`. Non-money events return the exact plain ACK.

## 4. Facts and features (Facts 18 — highest weight)
- **History** = every valid processed event, in seq order, of every type (logins, SIM swaps and so on included), stored as compact dicts. Nights are small, so each read is a linear scan, computed lazily and only for the keywords live rules read.
- **One generic feature engine** driven by a declarative table. Each row: `kind` (count | sum | max | distinct | last_value | mins_since), `types`, `key` (account_id | customer.id | card_id | device_id | counterparty.account_id), `filter`, `window_min`, `include_current`, `empty` (0 or missing). Write out all ~40 keywords, with the `{N}` families expanded only for the allowed N.
- Key rules: if the current event has no key value, the result is **missing**. Past events with no key value never count. The window is `[t−W, t]` inclusive on ts. "Mins since" uses whole minutes, rounded down.
- Built-ins: `account.balance`; `txn.hour` (Dhaka); `txn.geo_is_home` (only events that have a geo); `txn.amount_pct_of_monthly_avg` (integer `amount*100 // max(1,avg)`); `counterparty.is_new`, `first_seen_days` (Dhaka calendar days), `confirmed_fraud` (bool on every TRANSFER), `mins_since_beneficiary_add` (latest BENEFICIARY_ADD by the same customer with a matching account). Anything outside a fact's applicable event types is **missing**.
- `facts` output = every non-`event.*` keyword read by **any enabled rule** in the live ruleset (including rules skipped by a stop), with null when missing. Unknown keywords are left out.

## 5. Evaluator (Rule engine 14)
- Order rules by priority ascending, then id by codepoint. Python's `str` comparison is codepoint order. Skip disabled rules. Stop applies only when the rule matched.
- Strict typing helper: `jtype(x)` returns bool / int / str / null, **checking bool before int**. `eq`/`neq` need the same jtype. `gt`/`gte`/`lt`/`lte` need int on both sides (no bool). `in`/`not_in` compare elements by jtype and value. `contains_any` applies NFC normalization and `lower()` to both sides, and the fact must be a str. `is_missing`.
- A missing fact or a type mismatch makes the leaf false, `neq` included. `all([])` is true and `any([])` is false.

## 6. Rule compiler (hybrid) — the crux
The output IR is exactly the compiled-rule JSON from Rule Language §1.1. Unknown concepts → fact `"?unknown"`, which is always missing.

1. **Outcome (deterministic, always):** regexes for approve / hold / decline, the 5 reason phrases plus "no fraud reason", "freeze the account", and "don't check any further rules" vs "keep checking the rest". Strip the outcome clause off before the condition is parsed. If this step fails, fall back to the LLM.
2. **Deterministic condition parser:**
   - *Fact linker:* a lexicon keyed by distinctive cues (entity, event kinds, window N, measure words, include-current phrasing), built from `keywords.py`. Example: "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)" + "10 minutes before" + "number" → `f.out_count_10m`.
   - *Comparators* come from the boundary words in §1.7 (`or more`/`at least` → gte, and so on). Values: digits, quoted strings, true/false/null, "the number 1" / "the string "7000"", and plain-word enums ("sent by RTGS", "elderly", "aged 60 or more").
   - *Grouping grammar* from the conventions: "both…and", "either…or", "all of these:", "any one of these:", "N things:", "it is not the case that…", "on top of both of those", and empty-list sentences.
   - Mark the parse **confident** only when every clause is consumed and every number and quoted string in the text is used exactly once.
3. **LLM fallback (Claude, `claude-sonnet-5-5`, temperature 0):** use it when the parser is not confident. The system prompt holds the rule language, conventions, the full keyword table, and the Night 0 example plus about 10 synthetic examples. Output goes through a JSON schema (structured outputs). Run **3 parallel samples** and take the majority of the canonical JSON, preferring candidates that pass `check.py`. Load the `claude-api` skill before writing this, to get the exact SDK and structured-output usage.
4. **check.py validators:** facts must be in the whitelist; op and value types must be legal; the numbers in the text must equal the multiset of numeric values; quoted strings must match exactly; the outcome must equal the deterministic outcome parse (the regex result overrides the LLM).
5. **Ops:** cache by sha256(text) in memory and in `cache.json` on disk. In-flight dedupe, so many nights with the same ruleset share one compile. Compile all rules of a ruleset in parallel. Hard budget of 6.5 s. **Never return 422**, because it is never the expected answer: a rule that cannot be compiled becomes a never-matching rule and we still ACK.

## 7. Deploy
- Dockerfile (`python:3.13-slim`, uvicorn 1 worker), behind Caddy for automatic HTTPS on a domain or sslip.io/nip.io hostname. Run with docker-compose `restart: always`, `ANTHROPIC_API_KEY` in the env, and a volume holding `cache.json`.
- **Deploy a hello-world /health in the first 30 min** so DNS and TLS problems surface early.
- Stretch: an append-only JSONL log of each session's processed events, replayed at startup, so a crash in the middle of a night recovers.

---

## Timeline (adjust tracks to team size)
| Time | Track A: core engine | Track B: compiler | Track C: ops/test |
|---|---|---|---|
| 6:00–6:30 | scaffold, main.py, validation table | keywords.py (full table) | VPS + Docker + Caddy, /health live |
| 6:30–7:45 | sequencer, ledger, pipeline, evaluator | outcome.py, LLM path + check.py (working end-to-end first) | features.py generic engine + table |
| 7:45–8:45 | Night 0 replay passes byte-for-byte | deterministic parser for common patterns, corpus eval | tools/replay.py (ooo/dup/drop/burst), scenario nights |
| 8:45–9:30 | edge cases: verdicts, INTERNAL, capacity, freeze | parser coverage ↑, cache warm, latency check | deploy, load test 30-burst on live URL |
| 9:30–9:50 | **code freeze**, submit form (URL + repo) | — | record video |

## Verification
- `pytest tests/test_night0.py`: replay `Night_Watch_Night_0.json` with its wave order [4,3] and assert that status and body match exactly (facts included: `mins_since_sim_swap=15, is_new=true, out_count_10m=0, failed_logins_45m=2`, HOLD, balance 65000).
- Hand-written scenario nights, each with expected answers: duplicate before and after a RULES_UPDATE; a lost seq → given up after about 1.5 s, then the late copy → STALE_SEQ; PAYLOAD_MISMATCH; a 30-request same-account burst that may not overdraw; INTERNAL approve vs hold+LEGIT; capacity crossing an hour boundary; FRAUD verdict → confirmed_fraud; freeze then money-in; bool vs number strictness; contains_any with Bangla text; is_missing; an unknown concept → missing.
- Compiler corpus: about 60 rule texts (Night 0 plus paraphrases generated *from* random compiled JSON by an LLM, following §1.7), each with ground truth. Measure parser coverage and parser/LLM accuracy; target 100% on the corpus.
- `tools/replay.py` against the live HTTPS URL, run with several nights in parallel; `tools/load.py` bursts. Check p99 latency < 2 s outside compile and SESSION_START < 7 s on a cold cache.
