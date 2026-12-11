"""《因子请求与解析.md》第 7 节 19 条测试用例的可执行版本。

不依赖 pytest / pydantic，直接 python 运行：
    python impl/tests/test_parsing.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from research_ai import ActionError, RequestContext, canonical, handle_response, spec_hash, validate_ast
from research_ai.errors import Code
from research_ai.prompt import build_messages, prompt_hash

FIELDS = {"close", "open", "high", "low", "volume", "amount", "pe_ttm", "pb", "roe", "ret_20"}
CTX = RequestContext(
    known_factors={"momentum_20", "reversal_5", "low_vol_60"},
    base_weights={"momentum_20": 0.4, "reversal_5": 0.3, "low_vol_60": 0.3},
    available_history=500,
    fields=FIELDS,
    existing_canonical={canonical({"op": "ts_mean", "args": [{"field": "close"}, 20]})},
)


def env(action: str, payload: dict, reason: str = "测试") -> str:
    import json

    return json.dumps(
        {"schema_version": "research-action-v1", "action": action, "payload": payload, "reason": reason},
        ensure_ascii=False,
    )


def nested(depth: int) -> dict:
    node: dict = {"field": "close"}
    for _ in range(depth):
        node = {"op": "ts_mean", "args": [node, 5]}
    return node


def case_01_plain_json():
    r = handle_response(env("stop", {"conclusion": "无有效信号"}), CTX)
    assert r.accepted and r.method == "whole" and not r.repaired, r


def case_02_fence():
    r = handle_response("```json\n" + env("stop", {"conclusion": "x"}) + "\n```", CTX)
    assert r.accepted and r.method == "fence", r


def case_03_prose_wrapped():
    r = handle_response("我的分析如下：\n" + env("stop", {"conclusion": "x"}) + "\n以上。", CTX)
    assert r.accepted and r.method == "braces", r


def case_04_trailing_comma():
    raw = '{"schema_version":"research-action-v1","action":"stop","payload":{"conclusion":"x"},"reason":"r",}'
    r = handle_response(raw, CTX)
    assert r.accepted and r.repaired, r


def case_05_cjk_punctuation():
    raw = (
        '{"schema_version"："research-action-v1"，"action":"stop"，'
        '"payload":{"conclusion":"放弃"}，"reason":"r"，}'
    )
    r = handle_response(raw, CTX)
    assert r.accepted and r.repaired, r


def case_06_single_quote():
    raw = "{'schema_version':'research-action-v1','action':'stop','payload':{'conclusion':'x'},'reason':'r'}"
    r = handle_response(raw, CTX)
    assert not r.accepted and r.code == Code.OUTPUT_NOT_JSON.value, r


def case_07_nan():
    raw = (
        '{"schema_version":"research-action-v1","action":"adjust_weights",'
        '"payload":{"weight_deltas":{"momentum_20":NaN}},"reason":"r"}'
    )
    r = handle_response(raw, CTX)
    assert not r.accepted and r.code == Code.OUTPUT_NOT_JSON.value, r


def case_08_duplicate_key():
    raw = (
        '{"schema_version":"research-action-v1","action":"stop","action":"stop",'
        '"payload":{"conclusion":"x"},"reason":"r"}'
    )
    r = handle_response(raw, CTX)
    assert not r.accepted and r.code == Code.OUTPUT_NOT_JSON.value, r


def case_09_truncated():
    raw = '{"schema_version":"research-action-v1","action":"propose_factor","payload":{"name":"x","hypothesis":"h","dsl":{'
    r = handle_response(raw, CTX)
    assert not r.accepted and r.code == Code.OUTPUT_TRUNCATED.value, r


def case_10_extra_envelope_field():
    raw = (
        '{"schema_version":"research-action-v1","campaign_id":"c1","action":"stop",'
        '"payload":{"conclusion":"x"},"reason":"r"}'
    )
    r = handle_response(raw, CTX)
    assert not r.accepted and r.code == Code.UNKNOWN_FIELD.value and r.path == "campaign_id", r


def case_11_patch_frozen():
    r = handle_response(
        env("patch_config", {"ops": [{"op": "set", "path": "backtest.fee_rate", "value": 0.0003}]}), CTX
    )
    assert not r.accepted and r.code == Code.FIELD_FROZEN.value and not r.retryable, r


def case_12_depth():
    r = handle_response(
        env("propose_factor", {"name": "deep", "hypothesis": "h", "dsl": nested(10), "falsify_if": "ic<=0"}),
        CTX,
    )
    assert not r.accepted and r.code == Code.DSL_TOO_DEEP.value, r


def case_13_bad_window():
    r = handle_response(
        env(
            "propose_factor",
            {"name": "w", "hypothesis": "h", "dsl": {"op": "ts_mean", "args": [{"field": "close"}, 300]},
             "falsify_if": "ic<=0"},
        ),
        CTX,
    )
    assert not r.accepted and r.code == Code.DSL_BAD_WINDOW.value, r


def case_14_unknown_field():
    r = handle_response(
        env(
            "propose_factor",
            {"name": "u", "hypothesis": "h",
             "dsl": {"op": "ts_mean", "args": [{"field": "pe_ttm_forecast"}, 20]},
             "falsify_if": "ic<=0"},
        ),
        CTX,
    )
    assert not r.accepted and r.code == Code.FIELD_UNKNOWN.value, r


def case_15_duplicate_factor():
    r = handle_response(
        env(
            "propose_factor",
            {"name": "dup", "hypothesis": "h",
             "dsl": {"op": "ts_mean", "args": [{"field": "close"}, 20]},
             "falsify_if": "ic<=0"},
        ),
        CTX,
    )
    assert not r.accepted and r.code == Code.DUPLICATE_FACTOR.value and not r.retryable, r


def case_16_unfalsifiable():
    r = handle_response(
        env("propose_factor", {"name": "nf", "hypothesis": "h",
                               "dsl": {"op": "ts_std", "args": [{"field": "ret_20"}, 20]}}),
        CTX,
    )
    assert not r.accepted and r.code == Code.HYPOTHESIS_UNFALSIFIABLE.value, r


def case_17_weight_unknown_factor():
    r = handle_response(env("adjust_weights", {"weight_deltas": {"nonexistent": 0.1}}), CTX)
    assert not r.accepted and r.code == Code.FACTOR_NOT_IN_CONFIG.value and not r.retryable, r


def case_18_idempotent_hash():
    raw = env("adjust_weights", {"weight_deltas": {"momentum_20": 0.05, "reversal_5": -0.05}})
    a, b = handle_response(raw, CTX), handle_response(raw, CTX)
    assert a.accepted and b.accepted and a.spec_hash == b.spec_hash, (a, b)


def case_19_float_int_same_hash():
    a = handle_response(
        env("propose_factor", {"name": "t", "hypothesis": "h",
                               "dsl": {"op": "ts_mean", "args": [{"field": "close"}, 30]},
                               "falsify_if": "ic<=0"}),
        CTX,
    )
    b = handle_response(
        env("propose_factor", {"name": "t", "hypothesis": "h",
                               "dsl": {"op": "ts_mean", "args": [{"field": "close"}, 30.0]},
                               "falsify_if": "ic<=0"}),
        CTX,
    )
    assert a.accepted and b.accepted and a.spec_hash == b.spec_hash, (a.spec_hash, b.spec_hash)


# ------------------------------------------------------------- 额外回归用例

def case_20_lookback_nested():
    stats = validate_ast(
        {"op": "ts_mean", "args": [{"op": "ts_std", "args": [{"field": "close"}, 20]}, 60]}, fields=FIELDS
    )
    assert stats.lookback == 79, stats


def case_21_data_insufficient():
    ctx = RequestContext(available_history=30, fields=FIELDS)
    r = handle_response(
        env("propose_factor", {"name": "long", "hypothesis": "h",
                               "dsl": {"op": "ts_mean", "args": [{"field": "close"}, 120]},
                               "falsify_if": "ic<=0"}),
        ctx,
    )
    assert not r.accepted and r.code == Code.DATA_INSUFFICIENT.value, r


def case_22_weight_non_positive():
    r = handle_response(env("adjust_weights", {"weight_deltas": {"reversal_5": -0.3}}), CTX)
    assert not r.accepted and r.code == Code.WEIGHT_NON_POSITIVE.value, r


def case_23_weight_normalized():
    r = handle_response(env("adjust_weights", {"weight_deltas": {"momentum_20": 0.1}}), CTX)
    assert r.accepted, r
    assert abs(sum(r.payload["after"].values()) - 1.0) < 1e-4, r.payload["after"]
    assert r.payload["after"]["momentum_20"] > CTX.base_weights["momentum_20"], r.payload["after"]


def case_24_forbidden_path():
    r = handle_response(env("patch_config", {"ops": [{"op": "set", "path": "engine.slippage", "value": 0}]}), CTX)
    assert not r.accepted and r.code == Code.FIELD_FORBIDDEN.value, r


def case_25_name_normalized():
    r = handle_response(
        env("propose_factor", {"name": "  High PE Reversal!! ", "hypothesis": "h",
                               "dsl": {"op": "neg", "args": [{"field": "pe_ttm"}]},
                               "falsify_if": "ic<=0"}),
        CTX,
    )
    assert r.accepted and r.payload["name"].startswith("ai_high_pe_reversal_"), r.payload["name"]


def case_26_prompt_stable():
    ctx = {"snapshot": {"id": "s1", "trade_date": "2026-12-10", "available_history": 500},
           "stage": {"goal": "IC>0.03", "progress": "0.018", "gap": "0.012"},
           "base_weights": {"momentum_20": 0.4}, "trials": [], "budget": {"trials_left": 20}}
    m1 = build_messages(ctx, "propose_factor")
    m2 = build_messages(ctx, "propose_factor")
    assert m1 == m2
    assert m1[0]["role"] == "system" and "只输出一个 JSON" in m1[1]["content"]
    assert prompt_hash() == prompt_hash()
    assert len(prompt_hash()) == 16


def case_27_feedback_injected():
    ctx = {"snapshot": {}, "stage": {}, "base_weights": {}, "trials": [], "budget": {}}
    fb = ActionError(Code.FIELD_FROZEN, path="backtest.fee_rate", detail="冻结").to_feedback()
    msg = build_messages(ctx, "patch_config", feedback=[fb])[1]["content"]
    assert "上一轮被拒绝" in msg and "FIELD_FROZEN" in msg


CASES = [v for k, v in sorted(globals().items()) if k.startswith("case_")]


def main() -> int:
    failed = 0
    for fn in CASES:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL  {fn.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"ERROR {fn.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
