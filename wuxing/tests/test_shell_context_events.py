"""4B-4：壳侧 PlanReused / ContextManifest 事件与协议映射。"""
from wuxing import events
from wuxing.shell.web.contracts import ENGINE_EVENT_TYPE_MAP


def test_plan_reused_and_context_manifest_mapped():
    assert ENGINE_EVENT_TYPE_MAP["PlanReused"] == "plan_reused"
    assert ENGINE_EVENT_TYPE_MAP["ContextManifestReady"] == "context_manifest"

    plan = events.PlanReused(unit_id="P-1", domain_id="plan",
                            artifact="plan.md", goal="做网站")
    assert plan.unit_id == "P-1" and plan.artifact == "plan.md"

    manifest = events.ContextManifestReady(
        unit_id="E-1", domain_id="execute", profile="execute",
        prefix_fp="abcdef123456", total_tokens=4200,
        omitted=["history"], retrieval=["transcript_read"],
        layer_sizes={"system": 2000, "unit": 2200})
    assert manifest.profile == "execute"
    assert manifest.total_tokens == 4200
    assert manifest.layer_sizes["system"] == 2000
