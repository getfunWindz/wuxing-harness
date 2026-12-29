import json

from wuxing.arbiter.journal import DecisionJournal, canonical_hash


def test_canonical_hash_stable_and_sensitive():
    a = canonical_hash({"b": 2, "a": 1})
    b = canonical_hash({"a": 1, "b": 2})
    assert a == b and a.startswith("sha256:")
    assert canonical_hash({"a": 2}) != a


def test_journal_append_lookup_replay(tmp_path):
    path = tmp_path / "decisions.jsonl"
    journal = DecisionJournal(path)
    record = {"model": "jev-1.14.0", "state_hash": "sha256:s",
              "questions_hash": "sha256:q", "criteria_hash": "sha256:c",
              "answers": {"p1": 0.8}, "applied": {"p1": "merge"},
              "fallback": [], "latency_ms": 12, "usage": {}, "ts": "t"}
    assert journal.append(record) is True
    got = journal.lookup("jev-1.14.0", "sha256:s", "sha256:q", "sha256:c")
    assert got and got["answers"] == {"p1": 0.8}
    assert journal.lookup("jev-1.13.0", "sha256:s", "sha256:q",
                          "sha256:c") is None


def test_journal_ignores_corrupt_lines(tmp_path):
    path = tmp_path / "decisions.jsonl"
    path.write_text("{bad json}\n" + json.dumps(
        {"model": "m", "state_hash": "s", "questions_hash": "q",
         "criteria_hash": "c", "answers": {"p": 0.1}}) + "\n",
        encoding="utf-8")
    journal = DecisionJournal(path)
    assert journal.lookup("m", "s", "q", "c")["answers"] == {"p": 0.1}


def test_journal_append_failure_is_fail_open(tmp_path, monkeypatch):
    journal = DecisionJournal(tmp_path / "x" / "y.jsonl")

    def boom(*args, **kwargs):
        raise OSError("denied")

    monkeypatch.setattr("builtins.open", boom)
    assert journal.append({"model": "m"}) is False
