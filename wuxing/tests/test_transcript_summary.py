def test_apply_summaries_masks_range_and_keeps_latest():
    from wuxing.transcript_summary import apply_summaries
    rows = [{"seq": 1, "kind": "task", "text": "T"},
            {"seq": 2, "kind": "assistant", "text": "old"},
            {"seq": 3, "kind": "unit_end", "unit_id": "U", "status": "ok"},
            {"seq": 4, "kind": "summary", "range": [1, 3], "text": "S1"},
            {"seq": 5, "kind": "summary", "range": [2, 2], "text": "S2"}]
    out = apply_summaries(rows)
    seqs = [r.get("seq") for r in out]
    assert 2 not in seqs and 3 not in seqs
    assert 1 in seqs and 4 in seqs and 5 in seqs


def test_summarize_rows_mechanical_and_capped():
    from wuxing.transcript_summary import summarize_rows
    rows = [{"seq": 1, "kind": "task", "text": "做网站"},
            {"seq": 2, "kind": "unit_end", "unit_id": "E", "domain": "execute",
             "status": "ok", "artifacts": ["a.py"]}]
    text = summarize_rows(rows, 1, 2, max_chars=200)
    assert "做网站" in text and "E" in text
    assert len(text) <= 200


def test_apply_summaries_ignores_malformed_ranges():
    from wuxing.transcript_summary import apply_summaries
    rows = [{"seq": 1, "kind": "task", "text": "T"},
            {"seq": 2, "kind": "summary", "range": [3], "text": "bad"},
            {"seq": 3, "kind": "summary", "range": [5, 2], "text": "bad2"}]
    assert len(apply_summaries(rows)) == 3
