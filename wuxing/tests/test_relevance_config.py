"""相关性打分配置默认值：全部默认关，旧路径不变。"""


def test_relevance_config_defaults_are_off():
    from wuxing.config import EngineConfig
    cfg = EngineConfig()
    assert cfg.fsc_l1_scoring_enabled is False
    assert cfg.fsc_l1_supplement_single_chars == 2000
    assert cfg.fsc_l1_supplement_budget_ratio == 0.30
    assert cfg.fsc_l1_min_score == 0.45
    assert cfg.fsc_l1_dup_jaccard == 0.60
    assert cfg.fsc_l1_recency_tau == 10
    assert cfg.fsc_l1_scoring_weights == {}
    assert cfg.relevance_idf_enabled is True
    assert cfg.shared_scoring_enabled is True   # 2026-12-05 标定后默认开
    assert cfg.artifact_index_scoring_enabled is True   # 2026-12-05 对照后默认开


def test_shared_max_chars_default():
    from wuxing.config import EngineConfig
    assert EngineConfig().shared_max_chars == 2048
