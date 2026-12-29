"""相关性打分原语：确定性、量化、预算与结构化截断。"""
from wuxing import relevance as R


def test_tokens_drop_punctuation_and_lowercase():
    toks = R.tokens("创建 CSV2JSON.py，读取 data.csv！")
    assert "创建" in toks and "读取" in toks
    assert "csv2json" in "".join(toks)      # 小写化保留
    assert "，" not in toks and "！" not in toks


def test_weighted_jaccard_prefers_rare_tokens():
    docs = ["验证 报告 alpha", "验证 报告 beta", "验证 报告 gamma"]
    idf = R.idf(docs)
    q = R.tokens("alpha")
    a = R.tokens("验证 报告 alpha")
    b = R.tokens("验证 报告 beta")
    assert R.weighted_jaccard(q, a, idf) > R.weighted_jaccard(q, b, idf)


def test_quantize_is_stable():
    assert R.quantize(0.44) == 0.45
    assert R.quantize(0.449) == R.quantize(0.451) == 0.45


def test_combine_saturates_and_clamps():
    parts = {"lex": 1.0, "anc": 1.0, "dom": 1.0, "task": 1.0,
             "art": 1.0, "rec": 1.0, "status": 1.0, "dup": 1.0}
    assert R.combine(parts) == 0.75          # 正值和 1.0 − dup 0.25
    assert R.combine({}) == 0.0


def test_select_reserves_budget_for_guarantee():
    items = [
        R.ScoredItem(key="a", score=0.9, parts={}, chars=100, payload="A"),
        R.ScoredItem(key="b", score=0.8, parts={}, chars=100, payload="B"),
        R.ScoredItem(key="c", score=0.1, parts={}, chars=100, payload="C"),
    ]
    picked, dropped = R.select(items, budget_chars=150, single_cap=100,
                               min_score=0.2, guarantee_keys={"c"})
    assert [x.key for x in picked] == ["a", "c"]   # 保底可超预算（硬需求）
    assert [x.key for x in dropped] == ["b"]
    assert dropped[0].reason == "over_budget"


def test_select_is_deterministic_on_ties():
    items = [R.ScoredItem(key=k, score=0.5, parts={}, chars=10)
             for k in ("b", "a", "c")]
    got = [x.key for x in R.select(items, 100, 10, 0.0)[0]]
    assert got == ["a", "b", "c"]


def test_structured_truncate_keeps_intent_before_body():
    text = ("正文" * 200 + "\n用户意图：做 CSV 转换\n[单元 F-1 状态：ok]\n"
            "产物：a.py、b.json\n错误：无")
    out = R.truncate_structured(text, 120)
    assert "用户意图" in out and "产物：" in out and len(out) <= 120


def test_shingles_and_jaccard():
    a = R.shingles("abcdefghij", 5)
    assert R.jaccard(a, a) == 1.0
    assert R.jaccard(a, R.shingles("zzzzzzzzzz", 5)) == 0.0


def test_domain_value_and_recency():
    assert R.domain_value("execute", "execute") == 1.0
    assert R.domain_value("plan", "execute") == 0.5
    assert R.domain_value("user", "plan") == 0.2
    assert R.recency_value(0) == 1.0
    assert R.recency_value(10) < R.recency_value(1)


def test_idf_sets_matches_idf_on_tokens():
    docs = ["a b c", "a b", "c d"]
    assert R.idf_sets([R.tokens(d) for d in docs]) == R.idf(docs)
