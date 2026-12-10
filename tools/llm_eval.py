"""Evaluate the compiler on the corpus, and optionally generate new paraphrases with OpenAI.

  OPENAI_API_KEY=... python tools/llm_eval.py                 # parser + LLM accuracy/latency on the corpus
  OPENAI_API_KEY=... python tools/llm_eval.py --paraphrase 2  # + 2 new desk-style wordings per corpus rule
  OPENAI_API_KEY=... python tools/llm_eval.py --save-paraphrases   # append verified paraphrases to the corpus

A paraphrase keeps the ground truth of its source rule, so it tests the parser on wording we did not write.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.rules import llm  # noqa: E402
from app.rules.check import BadRule, canon, clean_rule  # noqa: E402
from app.rules.compile import _compile_text_uncached  # noqa: E402
from app.rules.parser import parse_condition  # noqa: E402

CORPUS = ROOT / "tests" / "fixtures" / "compiler_corpus.json"

PARA_SYSTEM = """You rewrite a bank risk desk's spoken fraud rule in different words, keeping EXACTLY the same meaning.
Conventions you must keep: numbers in digits exactly as given; quoted values unchanged with their quotes;
boundaries only as "X or more"/"at least X" (>=), "X or less"/"no more than X" (<=), "more than X" (>), "less than X" (<);
never use over/under/above/below/within/between/up to/about; groups said as "both ... and ...", "either ... or ...",
"all of these: ...", "any one of these: ...", or "N things: ..."; negation as "it is not the case that ...";
outgoing payments always listed with their four kinds (transfers, MFS cash-outs, card payments or bill payments);
the outcome uses the words approve/hold/decline, the same reason phrase, "freeze the account" only if present,
and "don't check any further rules" or "keep checking the rest" exactly as in the original.
You may move the outcome to the start or the end, split into two sentences, and rephrase the facts' descriptions.
Return JSON: {"texts": ["...", "..."]}"""


async def paraphrase(text: str, n: int) -> list[str]:
    client = llm._get_client()
    r = await client.chat.completions.create(
        model=llm.ESCALATE_MODEL or llm.MODEL, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": PARA_SYSTEM},
                  {"role": "user", "content": f"Give {n} rewrites of:\n{text}"}])
    return json.loads(r.choices[0].message.content).get("texts", [])[:n]


def truth(item):
    return canon(clean_rule({"when": item["when"], "then": item["then"], "stop": item["stop"]}))


async def evaluate(items):
    stats = {"parser_conf": 0, "parser_wrong": 0, "llm_ok": 0, "final_ok": 0}
    lat = []
    for it in items:
        t = truth(it)
        cond, conf = parse_condition(it["text"])
        if conf:
            stats["parser_conf"] += 1
            got = canon(clean_rule({"when": cond, "then": it["then"], "stop": it["stop"]}))
            if got != t:
                stats["parser_wrong"] += 1
                print("PARSER WRONG:", it["text"], "\n   got", got)
        t0 = time.perf_counter()
        raws = await llm.compile_llm(it["text"])
        lat.append(time.perf_counter() - t0)
        ok = False
        for raw in raws[:1]:
            try:
                ok = canon(clean_rule(raw)) == t
            except BadRule:
                pass
        stats["llm_ok"] += ok
        if not ok:
            print("LLM WRONG:", it["text"], "\n   got", json.dumps(raws[:1], ensure_ascii=False))
        final = await _compile_text_uncached(it["text"])
        fin = final is not None and canon({k: final[k] for k in ("when", "then", "stop")}) == t
        stats["final_ok"] += fin
        if not fin:
            print("FINAL WRONG:", it["text"], "\n   got", json.dumps(final, ensure_ascii=False))
    n = len(items)
    lat.sort()
    print(f"\n{n} rules | parser confident {stats['parser_conf']} (wrong {stats['parser_wrong']}) | "
          f"LLM first-sample ok {stats['llm_ok']} | final ok {stats['final_ok']} | "
          f"LLM latency p50 {lat[n // 2]:.2f}s max {lat[-1]:.2f}s (model {llm.MODEL})")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paraphrase", type=int, default=0)
    ap.add_argument("--save-paraphrases", action="store_true")
    a = ap.parse_args()
    if not llm.available():
        print("set OPENAI_API_KEY first")
        return
    items = json.loads(CORPUS.read_text(encoding="utf-8"))
    if a.paraphrase:
        new = []
        for it in items:
            for txt in await paraphrase(it["text"], a.paraphrase):
                new.append({**it, "text": txt})
        print(f"generated {len(new)} paraphrases")
        items = new
        if a.save_paraphrases:
            allc = json.loads(CORPUS.read_text(encoding="utf-8")) + new
            CORPUS.write_text(json.dumps(allc, ensure_ascii=False, indent=1), encoding="utf-8")
    await evaluate(items)


if __name__ == "__main__":
    asyncio.run(main())
