# Test results

**Build tested:** `1365d80` (the build that is live for submission)
**Target:** https://sylvan.daftar-e.com
**When:** 10 Dec 2026, 20:56–20:58 BST

Every request in every run got the expected status and body. Request counts and latencies below are summed from the replay logs.

## Final live run

| Run | Nights at once | Requests | Wrong / timeouts | Client latency* p50 | Client latency* p99 |
|---|---|---|---|---|---|
| Cold: each of the 15 test nights once, every rule text translated fresh | 15 | 574 | **0 / 0** | 51–61 ms | 216–2,844 ms (translations) |
| Heavy: 14 generated nights × 10 copies + Night 0 × 20 | 160 | 5,810 | **0 / 0** | 86–196 ms | 365–511 ms (max 1.2 s) |

\* Measured from a laptop in Bangladesh: this includes the network and TLS.

**Server-side numbers** (Prometheus `/metrics`, during the heavy run):

| Metric | Value |
|---|---|
| `/decide` time on the server | p50 16 ms · p95 91 ms · p99 292 ms. The p99 is mostly events deliberately waiting for an earlier out-of-order event. |
| Peak throughput | 485 requests/s |
| Resources at peak | 0.25 CPU cores, 105 MB of memory |
| Error responses / events given up after a gap | 0 / 0 |
| `/health` during load | p50 61 ms, max 303 ms |
| Rule translations since the restart | 39 by OpenAI (all passed the cross-check and were cached), 33 by the parser, 1,826 from cache; 78 OpenAI calls, 0 failures |

## Targeted live checks

| Check | Result |
|---|---|
| Organizer clarification: a HOLD rule (mule activity) and a DECLINE rule (account takeover) both match | `DECLINE`, `reason_codes` = `["ACCOUNT_TAKEOVER"]` ✅ |
| Duplicate that differs only in `received_at` | identical stored answer ✅ |
| A gap-filling request must not wait for later events (build `09841fe`) | it answered in 0.19 s while the RULES_UPDATE behind it spent 2.77 s compiling through OpenAI ✅ |
| LOGIN with stray `account_id` / `amount` fields | plain ACK, not 400 ✅ |
| "the customer's home city is missing or null" on a BILL_PAY (home city present) | APPROVE ✅ (it used to HOLD: wrong fact) |
| Memo rule with `"John’s shop"` (curly apostrophe) | HOLD ✅ (it used to APPROVE: the quote was altered) |
| Cold rule compile through OpenAI (`gpt-6-luna`) | 2.0–3.9 s per ruleset, inside the 6 s budget and the 8 s deadline. OpenAI calls p50 2.3 s, p95 3.7 s, 0 failures. |
| Capacity (an earlier round, Night 0 × 240 from 8 client processes) | 0 wrong, p99 < 1 s. A single Python client saturates on TLS at about 120 nights; that's a test-client limit, not the server's. |

## Local tests

- `pytest -q`: **24 passed**. That covers Night 0, the engine scenarios, the compiler corpus, LLM voting with a fake model, and JSON edge cases.
- Rule-text corpora: the parser is **never confidently wrong** on any of the 180 texts, and the cross-check accepts every correct translation.

| Corpus | Texts | Parser confident and correct | Sent to the LLM | Confident and wrong |
|---|---|---|---|---|
| `compiler_corpus.json` (hand-written, convention edge cases) | 140 | 120 | 20 | 0 |
| `llm_corpus.json` (written to defeat the parser) | 28 | 19 | 9 | 0 |
| `llm_corpus2.json` (rewordings and undefined concepts) | 12 | 7 | 5 | 0 |

## How the live tests work

- The 14 `tests/fixtures/gen*/` nights come from `tools/make_nights.py`. Their expected answers come from an **oracle**: our engine fed the *ground-truth* compilation of every rule text. Replaying them against the live site therefore checks the live English→rule translation (parser + OpenAI) end to end, facts included.
- The nights include out-of-order pairs, a mid-night RULES_UPDATE, holds, verdicts, freezes, INTERNAL transfers, and capacity crossing an hour boundary.

Reproduce:
```bash
for f in tests/fixtures/gen/gen-*.json tests/fixtures/gen2/gen-*.json; do
  python tools/replay.py "$f" --url https://sylvan.daftar-e.com --copies 10 &
done; wait
python tools/replay.py tests/fixtures/night0.json --url https://sylvan.daftar-e.com --copies 20
```
`replay.py` counts any response slower than 8 s as a failure, the same rule the grader uses.

## Bugs found by testing (all fixed and verified live)

| # | Found by | Bug | Fix |
|---|---|---|---|
| 1 | live load test | Under client delay, an out-of-order event that arrived more than 1.5 s late was given up, and later facts were wrong | +1 s grace on the gap timeout (`58162ee`) |
| 2 | live cold run | Cold OpenAI compiles reached 4.96 s, close to the 5 s budget | early-exit voting, 6 s budget, gap clock not reset by compiles (`cabca31`) |
| 3 | new rule texts | Confidently wrong parses: an undefined concept linked to a nearby field; `not` scope over a bare list; "these hold" read as the HOLD decision | `179e091`. The cache key is now versioned by compiler source, so stale entries don't survive a fix. |
| 4 | convention edge cases | "home district is "Dhaka"" was linked to `txn.geo_is_home` | type-consistency check in the linker (`4867714`) |
| 5 | independent spec review | Unlisted fields fed into rules; a huge `seq` froze the loop; a slow compile delayed give-ups | per-type projection, O(1) give-up watermark, give-ups independent of the lock (`ff82514`) |
| 6 | teammate review | A request waited for later events (8.98 s); normalization changed quoted text; undefined feature variants were linked; account checks ran on non-money events | `09841fe` |
| 7 | review | An LLM result that failed the text cross-check was cached | it's used but not cached (`7a232c1`) |
| 8 | organizer clarification | `reason_codes` included reasons from rules whose decision lost | only the winning decision's reasons (`9a2d897`) |
| 9 | test tooling | Two night files with the same session id collided in parallel replays | random per-run suffix (`bcfb295`) |
| 10 | teammate (live) | "home city is missing or null" was linked to `txn.geo_is_home` | home city/district is the profile field unless the text says where the event happened (`1a590b4`) |
| 11 | teammate (live) | `normalize()` turned curly apostrophes inside quoted values into straight ones | quoted values are never altered (`1a590b4`) |
| 12 | live metrics (`llm-unverified`) | The cross-check ignored sentence-final numbers ("…more than 40000."), so correct OpenAI translations were not cached. Warm nights kept calling OpenAI and p99 reached 5.8 s | fixed regex, plus a test that every ground truth passes (`1365d80`). p99 is now 0.5 s. |

*Note:* some request totals quoted in chat during the day were added up by hand and were slightly off. Every figure in this file is summed from the logs.
