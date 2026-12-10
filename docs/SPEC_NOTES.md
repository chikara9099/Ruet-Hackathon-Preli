# Spec notes: decisions, interpretations, gotchas

This is the one place for every interpretation of the Problem Statement (PS) and Rule Language (RL) that the code relies on.
**If you change a behaviour, update this file in the same commit.**

## Ordering and idempotency (PS §6, §8.4)
- Each `session_id` has its own `next_seq`. An event runs only when `seq == next_seq`. Later seqs are buffered, and their HTTP request waits.
- **Gap timeout:** the deadline is `earliest arrival among buffered events + gap_timeout_ms + 500 ms grace`. Events that arrive while a slow compile holds the session are registered immediately, so the clock doesn't restart after a compile (`NW_GAP_GRACE_MS`). The grace absorbs network jitter. It's safe because a late copy arrives at least 4 s after its slot is given up. When it passes, every missing seq below the lowest buffered one is **given up** (skipped), and processing continues.
- A seq that was given up → `409 STALE_SEQ`. Give-ups are kept as a **watermark** (`giveup_below`): every unprocessed, non-pending seq below it was given up, so a huge seq costs O(1). The gap timer runs **independently of the session lock**, so a slow ruleset compile never delays a give-up (otherwise a lost event's late copy could be processed instead of returning STALE_SEQ).
- Duplicate (same session_id, seq and payload; **only `received_at` may differ**, confirmed by the organizers) → **byte-identical stored response**, even after a rules change. A stored 422 also repeats.
- Same seq with a different payload → `409 PAYLOAD_MISMATCH`. The payload hash is canonical JSON **without `received_at`**.
- A duplicate of a seq that is still buffered waits on the same future.
- An invalid event (400) is never stored and doesn't take its seq's turn.

## Validation order
MALFORMED_JSON → envelope (session_id, seq, type, ts, received_at) → UNKNOWN_TYPE → per-type MISSING_FIELD / INVALID_FIELD → UNKNOWN_SESSION → UNKNOWN_ACCOUNT → sequencer 409s. (Order rarely matters: each invalid test event has exactly one problem.)
- Ints are `type(x) is int` (**bool is not an int**). amount > 0.
- Timestamps: exactly `YYYY-MM-DDTHH:MM:SS+06:00` and a real date. `first_seen` is `YYYY-MM-DD` or null (the key is required).
- `memo` may be absent or null.
- `received_at < ts` → INVALID_FIELD (valid events never do this).

## Unlisted fields (PS §7.2 "Ignore them")
- The engine sees each event **projected onto the fields the spec lists for its type** (`validation.project`), nested blocks included. A stray `geo` on a CARD_TXN is therefore missing for `txn.geo_is_home`, `event.geo` and device-keyed features. Validation and the duplicate/payload hash still use the raw body.

## Money (PS §10)
- Money-in: SALARY_CREDIT, REMITTANCE_IN. Every other type with an amount is money-out: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
- Pipeline: 1 money-in credit → 2 frozen → 3 funds (`available < amount`) → 4 rules → 5 hold capacity → 6 freeze → 7 apply and store.
- APPROVE debits. HOLD reserves (the available balance drops). DECLINE changes nothing. An approved INTERNAL transfer credits the receiver immediately. A held one credits the receiver only on a LEGIT verdict.
- Capacity is counted per Dhaka **date+hour of the event's ts**. Only final HOLDs use it, and it never comes back.
- Verdicts: they act only when the stored decision is HOLD and the hold is still open. FRAUD releases the amount. LEGIT captures it (plus the INTERNAL credit).
- A FRAUD verdict on any processed TRANSFER marks its `counterparty.account_id` as confirmed fraud for the rest of the night, whatever we decided about that transfer.
- `balance_after` = available balance after the event (money events only).

## Combining matched rules (`pipeline.combine`), confirmed by the organizers
- Final decision = the **strictest** decision among matched rules (DECLINE > HOLD > APPROVE).
- `reason_codes` = reasons of the matched rules **whose decision equals the winning decision** (organizer clarification), in evaluation order, de-duplicated, with NONE dropped when there are other reasons (organizer clarification). If nothing is left → `["NONE"]`. (De-duplication is still our reading.)
- No rule matched → the ruleset default `{decision, reason}`.
- Freeze when the final decision is DECLINE and any matched DECLINE rule has freeze.

## Facts (RL §1.5, §1.6, PS §8.2)
- Output = every **non-`event.*`** keyword that any **enabled** rule of the live ruleset reads (including rules a stop skipped), and only for events that reached the rule engine. Missing → `null`.
- History = every valid processed event (all types), in seq order. Window = `[t-W, t]` on ts, both ends included. "Minutes since" = floor(seconds / 60).
- If the current event has no value at the feature's key → the feature is **missing**.
- Built-ins are missing on event types they don't apply to (e.g. `counterparty.*` on anything but TRANSFER, `txn.geo_is_home` on CARD_TXN/BILL_PAY).

## Evaluator (RL §1.4)
- Strict JSON types: bool, number, string, null. `True != 1`.
- Every operator except `is_missing` is **false** on a missing or null fact or a type mismatch, **including `neq` and `not_in`**. A surrounding `not` flips that.
- `contains_any`: NFC-normalise and lower-case both sides. The fact must be a string. An empty string element matches any string.
- Rule order: priority ascending, then id by codepoint. Disabled rules are skipped completely. Stop applies only when the rule matched.

## Compiler
- Order: outcome regex → deterministic parser. If it finds **exactly one** full parse and every quoted string is used → done.
  Otherwise OpenAI samples plus the parser's guess vote, and the escalate model breaks a split vote. Results are cached by text hash.
- The parser allows bare lists ("A, B, and C") only at the top level of a condition. Nested groups must be introduced
  (both / either / all of these / any one of these / N things / it is not the case that), as §1.7 guarantees.
- A leaf never contains a bare "and"/"or"/comma (after protecting quoted strings, parentheticals, value lists,
  "or more"/"or less", "missing or null", "including this one").
- A window that **no** feature defines (e.g. failed logins in 50 minutes) → `?unknown` (always missing). A defined window
  the parser can't link is handed to the LLM instead.
- When the text states the shared key (device / card / account / customer / payee) or the current-event inclusion
  ("including this one" / "not counting this one"), a feature that contradicts it is a different, **undefined** feature:
  the parser never links it, and the leaf goes to the LLM (which answers `?unknown` when nothing fits).
- A rule whose full compile misses the ruleset budget uses the **parser's best guess** for that night (src
  `parser-timeout`, not cached); the full compile keeps running and is cached for later nights. Only a rule the
  parser can't read at all never matches.
- An LLM majority whose winner fails the text cross-check is not accepted directly: the escalate model is asked
  first. An unverified result is still used if nothing better exists (not cached).
- `normalize()` never touches text inside double quotes: quoted values keep their exact spacing and words.
- A response is sent as soon as **its own** event is processed; the session's pump runs in the background, so the request
  that fills a gap does not also wait for the later events it unblocks (e.g. a slow RULES_UPDATE compile).
- A history phrase whose threshold is a Taka amount ("sent more than 80000 Taka in outgoing payments") is a **sum**, not a
  count. Taka figures that only define a count feature's filter (device "10000 Taka or more", card "100 Taka or less")
  don't trigger this.
- Outcome words are parsed with regexes (always deterministic).
- The condition goes to the deterministic parser first. When it isn't confident, the LLM (OpenAI, `OPENAI_API_KEY`) takes it, with a strict JSON output and a whitelist validator.
- **We never return 422.** A rule that can't be compiled becomes "never matches", and we still ACK.
- Anything that is not in the keyword table compiles to an unknown fact, which is always missing.

## Other judgment calls (kept deliberately)
- A non-string `type` (e.g. `5`) → INVALID_FIELD, not UNKNOWN_TYPE.
- The 1 s gap grace: the grader's timings have wide margins (stagger ≤100 ms, late copies ≥4 s after give-up), so 2.5 s is safe both ways and absorbs network jitter.
