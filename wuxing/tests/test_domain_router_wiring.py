from golden_ratio.difficulty import compute_shape
from golden_ratio.llm import MockLLM
from golden_ratio.models import DAG, Node
from wuxing.config import EngineConfig
from wuxing.engine_shape import EngineShapeMixin


class _Trace:
    def __init__(self):
        self.rows = []

    def log(self, event, unit_id, domain="", **fields):
        self.rows.append({"event": event, "unit_id": unit_id,
                          "domain": domain, **fields})


class _Dummy(EngineShapeMixin):
    def __init__(self, cfg, trace=None):
        self.cfg = cfg
        self.trace = trace


def _dag():
    node = Node(
        id="n1", text="验收登录流程",
        domain_dist={"用户": 1.0}, trades=["评审"], complexity="low",
        color_weight=0.7, deliverable="decision")
    return DAG([node], [])


def test_segment_carries_profile_and_weights_without_router():
    dummy = _Dummy(EngineConfig(domain_router_enabled=False,
                                domain_router_shadow=False))
    dag = _dag()
    frags = dummy._segment_to_frags(dag, compute_shape(dag), MockLLM(), "task")
    f = frags[0]
    assert f["domain"] == "execute"        # 旧关键词路由保持不变
    assert abs(sum(f["domain_profile"].values()) - 1.0) < 1e-6
    assert f["weight"] == 0.7
    assert f["path_weight"] == 0.7
    assert f["domain_source"] == "keyword"


def test_domain_router_enabled_uses_profile():
    dummy = _Dummy(EngineConfig(domain_router_enabled=True,
                                domain_router_shadow=False))
    dag = _dag()
    f = dummy._segment_to_frags(dag, compute_shape(dag), MockLLM(), "task")[0]
    assert f["domain"] == "verify"
    assert f["domain_source"] in ("combined", "mechanical_fallback")


def test_domain_router_shadow_logs_difference():
    trace = _Trace()
    dummy = _Dummy(EngineConfig(domain_router_enabled=False,
                                domain_router_shadow=True), trace)
    dag = _dag()
    dummy._segment_to_frags(dag, compute_shape(dag), MockLLM(), "task")
    rows = [r for r in trace.rows if r["event"] == "domain_route_shadow"]
    assert rows and rows[0]["old"] == "execute" and rows[0]["new"] == "verify"


class _DummySync(_Dummy):
    def __init__(self, cfg):
        super().__init__(cfg)
        from wuxing.registry import DomainRegistry
        self.registry = DomainRegistry(cfg)


def test_conditional_domain_reroute_uses_router():
    cfg = EngineConfig(domain_router_enabled=True, domain_router_shadow=False)
    dummy = _DummySync(cfg)
    frags = [{
        "fragment_id": "F-1", "domain": "execute",
        "text": "从用户视角优化界面", "deps": [],
        "domain_open_dist": {"用户": 1.0},
        "domain_context": {"deliverable": "", "trades": []},
    }]
    dummy._sync_conditional_domains(frags)
    assert "user" in dummy.registry.active_ids()
    assert frags[0]["domain"] == "user"


def test_new_flags_default_off():
    cfg = EngineConfig()
    assert cfg.domain_router_enabled is False
    assert cfg.weighted_scheduling_enabled is False
