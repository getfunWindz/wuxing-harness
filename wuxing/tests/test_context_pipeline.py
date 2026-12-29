"""批6b-part2a（2026-11-23）：ContextPipeline 固定层装配器。"""
from __future__ import annotations

import pytest

from wuxing.context_pipeline import PipelineLayer, assemble


def _layer(name, text, priority=0):
    return PipelineLayer(name=name, priority=priority,
                         messages=({"role": "user", "content": text},))


def _names(result):
    return [m["content"] for m in result.messages]


def test_assemble_fixed_order():
    layers = [
        _layer("prompt", "P"),
        _layer("t1", "T"),
        _layer("system", "S"),
        _layer("header", "H"),
        _layer("skills", "K"),
        _layer("supplements", "U"),
        _layer("extensions", "E"),
        _layer("shared", "D"),
        _layer("handoff", "F"),
        _layer("artifact_index", "I"),
        _layer("manifest", "M"),
    ]
    out = assemble(layers)
    # shared 先于 extensions——与 T1 现有装配顺序对齐；新层在 t1 之后。
    assert _names(out) == ["S", "H", "K", "T", "F", "U", "I", "D", "E",
                           "M", "P"]
    assert out.over_budget is False


def test_order_is_extended():
    from wuxing.context_pipeline import ORDER
    assert ORDER == ("system", "header", "skills", "t1", "handoff",
                     "supplements", "artifact_index", "shared",
                     "extensions", "manifest", "prompt")


def test_new_layers_sit_between_t1_and_prompt():
    layers = [_layer("prompt", "P"), _layer("manifest", "M"),
              _layer("handoff", "H"), _layer("artifact_index", "I"),
              _layer("t1", "T"), _layer("system", "S")]
    assert _names(assemble(layers)) == ["S", "T", "H", "I", "M", "P"]


def test_budget_drops_new_layers_in_priority_order():
    layers = [
        _layer("system", "S" * 10, priority=100),
        _layer("manifest", "M" * 10, priority=5),
        _layer("shared", "D" * 10, priority=10),
        _layer("extensions", "E" * 10, priority=15),
        _layer("artifact_index", "I" * 10, priority=20),
        _layer("supplements", "U" * 10, priority=30),
        _layer("handoff", "F" * 10, priority=40),
        _layer("skills", "K" * 10, priority=50),
        _layer("t1", "T" * 10, priority=60),
    ]
    out = assemble(layers, budget_tokens=55,
                   estimator=lambda s: len(str(s)))
    assert out.omitted == ("manifest", "shared", "extensions",
                           "artifact_index")
    assert out.over_budget is False
    assert [m["content"][0] for m in out.messages] == ["S", "K", "T", "F", "U"]


def test_assemble_no_budget_keeps_all():
    out = assemble([_layer("system", "S"), _layer("shared", "D")])
    assert len(out.messages) == 2
    assert out.omitted == ()


def test_budget_drops_low_priority_first():
    layers = [
        _layer("system", "S" * 10, priority=100),
        _layer("shared", "D" * 10, priority=10),
        _layer("extensions", "E" * 10, priority=20),
        _layer("supplements", "U" * 10, priority=30),
    ]
    out = assemble(layers, budget_tokens=25, estimator=lambda s: len(str(s)))
    assert out.omitted == ("shared", "extensions")
    assert [m["content"][0] for m in out.messages] == ["S", "U"]
    assert out.over_budget is False


def test_pinned_never_dropped_and_over_budget_visible():
    layers = [
        _layer("system", "S" * 20, priority=100),
        _layer("header", "H" * 20, priority=100),
        _layer("prompt", "P" * 20, priority=100),
        _layer("shared", "D" * 20, priority=10),
    ]
    out = assemble(layers, budget_tokens=30, estimator=lambda s: len(str(s)))
    assert out.omitted == ("shared",)
    assert out.over_budget is True
    assert [m["content"][0] for m in out.messages] == ["S", "H", "P"]


def test_prompt_must_stay_last(monkeypatch):
    import wuxing.context_pipeline as cp
    monkeypatch.setattr(cp, "ORDER", ("prompt", "system", "shared"))
    with pytest.raises(ValueError):
        assemble([_layer("system", "S"), _layer("shared", "D"),
                  _layer("prompt", "P")])


def test_system_must_stay_first(monkeypatch):
    import wuxing.context_pipeline as cp
    monkeypatch.setattr(cp, "ORDER", ("shared", "system", "prompt"))
    with pytest.raises(ValueError):
        assemble([_layer("system", "S"), _layer("shared", "D"),
                  _layer("prompt", "P")])


def test_unknown_layer_rejected():
    with pytest.raises(ValueError):
        assemble([_layer("mystery", "X")])


def test_trace_payload():
    out = assemble([_layer("system", "S"), _layer("shared", "D")],
                   budget_tokens=1, estimator=lambda s: len(str(s)))
    payload = out.to_trace()
    assert payload["order"] == ["system", "shared"]
    assert payload["omitted"] == ["shared"]
    assert payload["over_budget"] is False
    assert payload["layer_tokens"]["system"] == 1


def test_t1_never_omitted_by_budget():
    layers = [_layer("system", "S" * 10, priority=100),
              _layer("t1", "T" * 10, priority=60),
              _layer("shared", "D" * 10, priority=10)]
    out = assemble(layers, budget_tokens=5, estimator=lambda s: len(str(s)))
    assert out.omitted == ("shared",)
    assert [m["content"] for m in out.messages] == ["S" * 10, "T" * 10]
    assert out.over_budget is True


def test_layer_cap_trims_oldest_unprotected():
    msgs = ({"role": "user", "content": "P" * 10, "_pinned": True},
            {"role": "user", "content": "A" * 10},
            {"role": "user", "content": "B" * 10},
            {"role": "user", "content": "C" * 10})
    layers = [PipelineLayer("t1", msgs)]
    out = assemble(layers, layer_caps={"t1": 25},
                   estimator=lambda s: len(str(s)))
    assert [m["content"] for m in out.messages] == ["P" * 10, "C" * 10]
    assert out.layer_tokens["t1"] == 20
    assert out.trimmed["t1"] == {"dropped": 2, "tokens": 20,
                                 "over_cap": False}


def test_pinned_over_cap_is_visible_and_kept():
    msgs = ({"role": "user", "content": "P" * 30, "_checkpoint": True},)
    out = assemble([PipelineLayer("t1", msgs)], layer_caps={"t1": 10},
                   estimator=lambda s: len(str(s)))
    assert [m["content"] for m in out.messages] == ["P" * 30]
    assert out.trimmed["t1"]["over_cap"] is True
    assert out.trimmed["t1"]["dropped"] == 0


def test_capped_layer_not_whole_dropped():
    msgs = tuple({"role": "user", "content": f"M{i}" * 5}
                 for i in range(3))
    layers = [_layer("system", "S" * 10, priority=100),
              PipelineLayer("t1", msgs, priority=60),
              _layer("shared", "D" * 10, priority=10)]
    out = assemble(layers, budget_tokens=5, layer_caps={"t1": 10},
                   estimator=lambda s: len(str(s)))
    assert out.omitted == ("shared",)
    assert [m["content"] for m in out.messages][1] == "M2" * 5
    assert out.trimmed["t1"]["dropped"] == 2
    assert out.over_budget is True


def test_cap_on_pinned_rejected():
    with pytest.raises(ValueError):
        assemble([_layer("system", "S")], layer_caps={"system": 10})


def test_cap_on_unknown_layer_rejected():
    with pytest.raises(ValueError):
        assemble([_layer("t1", "T")], layer_caps={"mystery": 10})


def test_trace_includes_trimmed_and_caps():
    out = assemble([PipelineLayer("t1", (
        {"role": "user", "content": "A" * 10},
        {"role": "user", "content": "B" * 10},))],
        layer_caps={"t1": 10}, estimator=lambda s: len(str(s)))
    payload = out.to_trace()
    assert payload["layer_caps"] == {"t1": 10}
    assert payload["trimmed"]["t1"]["dropped"] == 1
