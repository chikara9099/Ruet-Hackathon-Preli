"""Compiler corpus: the parser must never be confidently wrong; coverage is reported."""
import json

from app.rules.check import canon, clean_rule
from app.rules.outcome import parse_outcome
from app.rules.parser import parse_condition
from tests.helpers import FIXTURES

CORPUS = json.loads((FIXTURES / "compiler_corpus.json").read_text(encoding="utf-8"))


def _truth(item):
    return clean_rule({"when": item["when"], "then": item["then"], "stop": item["stop"]})


def test_outcomes():
    for item in CORPUS:
        assert parse_outcome(item["text"]) == {"then": item["then"], "stop": item["stop"]}, item["text"]


def test_parser_never_confidently_wrong():
    wrong, covered = [], 0
    for item in CORPUS:
        cond, confident = parse_condition(item["text"])
        if confident:
            got = clean_rule({"when": cond, "then": item["then"], "stop": item["stop"]})
            if canon(got) != canon(_truth(item)):
                wrong.append((item["text"], got["when"]))
            else:
                covered += 1
    print(f"\nparser coverage: {covered}/{len(CORPUS)}")
    assert not wrong, json.dumps(wrong, ensure_ascii=False, indent=1)
