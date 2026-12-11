"""模型输出 → ActionReceipt 的七步流水线。

    extract → decode → schema → semantic → normalize → hash → (persist 由外部完成)

每一步只做一件事，失败即返回该步错误码，不跳步、不猜测。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from .dsl import canonical, validate_ast
from .errors import ActionError, Code

FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)

#: 一次响应只允许一个动作；批量会让幂等、部分失败、审计三件事同时变复杂
ACTIONS = (
    "propose_factor",
    "mutate_factor",
    "adjust_weights",
    "patch_config",
    "drop_factor",
    "request_diagnostics",
    "stop",
)

ENVELOPE_FIELDS = {"schema_version", "action", "payload", "reason"}

#: action -> (required, optional)；类型用 dict 描述，bool 不算 int
PAYLOAD_SPECS: dict[str, tuple[dict[str, type], dict[str, type]]] = {
    "propose_factor": (
        {"name": str, "hypothesis": str, "dsl": dict},
        {"falsify_if": str, "expected_direction": str,
         "expected_ic_range": list, "related_factors": list},
    ),
    "mutate_factor": (
        {"parent_trial_id": int, "dsl": dict, "mutation_reason": str},
        {"falsify_if": str},
    ),
    "adjust_weights": ({"weight_deltas": dict}, {"note": str}),
    "patch_config": ({"ops": list}, {"note": str}),
    "drop_factor": ({"factor_name": str}, {"reason": str}),
    "request_diagnostics": ({"trial_id": int}, {"metric_names": list}),
    "stop": ({"conclusion": str}, {"unresolved": list}),
}

DEFAULT_ALLOWED_PREFIXES = (
    "factors",
    "selection.",
    "filters.",
    "portfolio.",
    "exit_rules.",
    "risk.",
    "confirm.",
)
DEFAULT_FROZEN_PATHS = (
    "backtest.",
    "universe",
    "degraded",
    "degraded_reason",
    "name",
    "version",
    "status",
    "origin",
    "last_editor",
)


@dataclass
class RequestContext:
    """服务端事实。模型填的任何计数、快照、权限都不采信。"""

    known_factors: set[str] = field(default_factory=set)
    base_weights: dict[str, float] = field(default_factory=dict)
    available_history: int = 0
    fields: set[str] | None = None
    ops: set[str] | None = None
    allowed_prefixes: tuple[str, ...] = DEFAULT_ALLOWED_PREFIXES
    frozen_paths: tuple[str, ...] = DEFAULT_FROZEN_PATHS
    existing_canonical: set[str] = field(default_factory=set)


@dataclass
class Receipt:
    accepted: bool
    code: str | None = None
    path: str | None = None
    detail: Any = None
    retryable: bool = False
    repaired: bool = False
    method: str | None = None
    action: str | None = None
    spec_hash: str | None = None
    payload: dict | None = None
    stats: dict | None = None


# ---------------------------------------------------------------- 1. extract

def extract_json_text(text: str) -> tuple[str, str]:
    """取出 JSON 片段，返回 (json_text, method)。"""
    s = text.strip().lstrip("\ufeff")
    m = FENCE_RE.search(s)
    if m:
        return m.group(1).strip(), "fence"
    i, j = s.find("{"), s.rfind("}")
    if i == 0 and j == len(s) - 1:
        return s, "whole"
    if i != -1 and j > i:
        return s[i : j + 1], "braces"
    return s, "whole"


def _unbalanced(s: str) -> bool:
    return s.count("{") > s.count("}") or s.count("[") > s.count("]")


# ---------------------------------------------------------------- 2. decode

def _reject_constant(x: str) -> Any:
    # json.loads 默认接受 NaN / Infinity，不拦会一路传进回测
    raise ValueError(f"illegal constant {x}")


def _no_duplicate(pairs: list[tuple[str, Any]]) -> dict:
    seen: dict[str, Any] = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError(f"duplicate key {k}")
        seen[k] = v
    return seen


def decode_strict(text: str) -> dict:
    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_no_duplicate)


def decode_lenient(text: str) -> dict:
    """只修中文标点与尾逗号。

    不自动改单引号：字符串内部可能真的含单引号，替换会把合法内容搞坏，
    宁可报 OUTPUT_NOT_JSON 让模型重试。
    """
    s = (
        text.replace("，", ",")
        .replace("：", ":")
        .replace("“", '"')
        .replace("”", '"')
        .replace("（", "(")
        .replace("）", ")")
        .replace("\u00a0", " ")
    )
    s = re.sub(r",\s*([}\]])", r"\1", s)  # 尾逗号
    return decode_strict(s)


# ---------------------------------------------------------------- 3. schema

def _type_ok(value: Any, expected: type) -> bool:
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if expected is str:
        return isinstance(value, str)
    return isinstance(value, expected)


def validate_schema(obj: Any) -> tuple[str, dict]:
    if not isinstance(obj, dict):
        raise ActionError(Code.SCHEMA_INVALID, detail="顶层必须是 JSON 对象")

    extra = set(obj) - ENVELOPE_FIELDS
    if extra:
        raise ActionError(Code.UNKNOWN_FIELD, path=sorted(extra)[0], detail=f"多余字段 {sorted(extra)}")
    missing = ENVELOPE_FIELDS - set(obj)
    if missing:
        raise ActionError(Code.SCHEMA_INVALID, path=sorted(missing)[0], detail=f"缺少字段 {sorted(missing)}")

    if obj["schema_version"] != "research-action-v1":
        raise ActionError(Code.INVALID_VALUE, path="schema_version", detail="必须是 research-action-v1")

    action = obj["action"]
    if action not in ACTIONS:
        raise ActionError(Code.INVALID_VALUE, path="action", detail=f"未知动作 {action}")

    if not isinstance(obj["reason"], str):
        raise ActionError(Code.SCHEMA_INVALID, path="reason", detail="reason 必须是字符串")

    payload = obj["payload"]
    if not isinstance(payload, dict):
        raise ActionError(Code.SCHEMA_INVALID, path="payload", detail="payload 必须是对象")

    required, optional = PAYLOAD_SPECS[action]
    allowed = set(required) | set(optional)
    extra = set(payload) - allowed
    if extra:
        raise ActionError(
            Code.UNKNOWN_FIELD, path=f"payload.{sorted(extra)[0]}", detail=f"payload 多余字段 {sorted(extra)}"
        )
    for name, typ in required.items():
        if name not in payload:
            raise ActionError(Code.SCHEMA_INVALID, path=f"payload.{name}", detail="缺少必填字段")
        if not _type_ok(payload[name], typ):
            raise ActionError(
                Code.INVALID_VALUE, path=f"payload.{name}", detail=f"类型应为 {typ.__name__}"
            )
    for name, typ in optional.items():
        if name in payload and not _type_ok(payload[name], typ):
            raise ActionError(
                Code.INVALID_VALUE, path=f"payload.{name}", detail=f"类型应为 {typ.__name__}"
            )
    return action, payload


# -------------------------------------------------------------- 4. semantic

def _check_path(path: str, ctx: RequestContext) -> None:
    p = path.strip()
    for frozen in ctx.frozen_paths:
        if p == frozen or p.startswith(frozen if frozen.endswith(".") else frozen + "."):
            raise ActionError(Code.FIELD_FROZEN, path=p, detail=f"{p} 属于冻结区，不可修改")
    if not any(p == pre.rstrip(".") or p.startswith(pre) for pre in ctx.allowed_prefixes):
        raise ActionError(Code.FIELD_FORBIDDEN, path=p, detail=f"{p} 不在可调白名单")


def validate_semantics(action: str, payload: dict, ctx: RequestContext) -> dict:
    info: dict[str, Any] = {}

    if action in ("propose_factor", "mutate_factor"):
        stats = validate_ast(payload["dsl"], fields=ctx.fields, ops=ctx.ops)
        if ctx.available_history and stats.lookback > ctx.available_history:
            raise ActionError(
                Code.DATA_INSUFFICIENT,
                path="payload.dsl",
                detail=f"需要 {stats.lookback} 天历史，快照只有 {ctx.available_history} 天",
            )
        if action == "propose_factor":
            falsify = payload.get("falsify_if")
            if not falsify or not str(falsify).strip():
                raise ActionError(
                    Code.HYPOTHESIS_UNFALSIFIABLE,
                    path="payload.falsify_if",
                    detail="必须给出可判定的证伪条件",
                )
            if canonical(payload["dsl"]) in ctx.existing_canonical:
                raise ActionError(Code.DUPLICATE_FACTOR, path="payload.dsl", detail="与既有因子规范化后完全相同")
        info["stats"] = {
            "nodes": stats.nodes,
            "depth": stats.depth,
            "windows": list(stats.windows),
            "lookback": stats.lookback,
        }

    elif action == "adjust_weights":
        deltas = payload["weight_deltas"]
        for name, delta in deltas.items():
            if name not in ctx.base_weights:
                raise ActionError(
                    Code.FACTOR_NOT_IN_CONFIG, path=f"payload.weight_deltas.{name}", detail=f"配置中没有因子 {name}"
                )
            if not isinstance(delta, (int, float)) or isinstance(delta, bool):
                raise ActionError(Code.INVALID_VALUE, path=f"payload.weight_deltas.{name}", detail="delta 必须是数值")
            if ctx.base_weights[name] + float(delta) <= 0:
                raise ActionError(
                    Code.WEIGHT_NON_POSITIVE,
                    path=f"payload.weight_deltas.{name}",
                    detail="权重降为 0 或负数，请改用 drop_factor",
                )

    elif action == "patch_config":
        if not payload["ops"]:
            raise ActionError(Code.SCHEMA_INVALID, path="payload.ops", detail="ops 不能为空")
        for i, op in enumerate(payload["ops"]):
            if not isinstance(op, dict) or op.get("op") not in ("set", "unset"):
                raise ActionError(Code.INVALID_VALUE, path=f"payload.ops.{i}", detail="只允许 set / unset")
            if not isinstance(op.get("path"), str):
                raise ActionError(Code.INVALID_VALUE, path=f"payload.ops.{i}.path", detail="path 必须是字符串")
            if op["op"] == "set" and "value" not in op:
                raise ActionError(Code.SCHEMA_INVALID, path=f"payload.ops.{i}.value", detail="set 必须带 value")
            _check_path(op["path"], ctx)

    elif action == "drop_factor":
        if payload["factor_name"] not in ctx.base_weights:
            raise ActionError(
                Code.FACTOR_NOT_IN_CONFIG, path="payload.factor_name", detail="配置中没有该因子"
            )

    elif action == "request_diagnostics":
        if payload["trial_id"] <= 0:
            raise ActionError(Code.INVALID_VALUE, path="payload.trial_id", detail="trial_id 必须为正整数")

    return info


# ------------------------------------------------------------- 5. normalize

def normalize_name(raw: str) -> str:
    s = re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower()).strip("_")
    if not s or s[0].isdigit():
        s = "f_" + s
    return s[:40]


def normalize(action: str, payload: dict) -> dict:
    out = {k: v for k, v in payload.items()}

    if action == "propose_factor":
        out["dsl"] = json.loads(canonical(payload["dsl"]))
        slug = normalize_name(payload["name"])
        # 名字用规范化 AST 的哈希做后缀，天然防重名
        digest = hashlib.sha256(
            canonical({"action": action, "payload": {**out, "name": slug}}).encode()
        ).hexdigest()[:8]
        out["name"] = f"ai_{slug}_{digest}"
        out["hypothesis"] = str(payload["hypothesis"]).strip()[:500]
        if payload.get("falsify_if"):
            out["falsify_if"] = str(payload["falsify_if"]).strip()[:300]

    elif action == "mutate_factor":
        out["dsl"] = json.loads(canonical(payload["dsl"]))

    elif action == "adjust_weights":
        deltas = {k: round(float(v), 6) for k, v in payload["weight_deltas"].items()}
        after = {k: round(v + deltas.get(k, 0.0), 6) for k, v in payload.get("_base_weights", {}).items()}
        if after:
            total = sum(after.values())
            out["before"] = {k: round(v, 6) for k, v in payload["_base_weights"].items()}
            out["after"] = {k: round(v / total, 6) for k, v in after.items()}
            out.pop("_base_weights", None)
        out["weight_deltas"] = deltas

    elif action == "patch_config":
        out["ops"] = [
            {"op": o["op"], "path": o["path"].strip(), **({"value": o["value"]} if "value" in o else {})}
            for o in payload["ops"]
        ]

    return out


# ------------------------------------------------------------------ 6. hash

def spec_hash(action: str, payload: dict) -> str:
    body = {k: v for k, v in payload.items() if not k.startswith("_") and k not in ("before", "after")}
    canon = json.dumps({"action": action, "payload": body}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode()).hexdigest()


# ------------------------------------------------------------- 7. pipeline

def _reject(err: ActionError, *, repaired: bool, method: str, action: str | None) -> Receipt:
    return Receipt(
        accepted=False,
        code=err.code.value,
        path=err.path,
        detail=err.detail,
        retryable=err.retryable,
        repaired=repaired,
        method=method,
        action=action,
    )


def handle_response(raw: str, ctx: RequestContext | None = None) -> Receipt:
    ctx = ctx or RequestContext()
    text, method = extract_json_text(raw)
    action: str | None = None
    repaired = False

    # [2] 解码。截断单独判：补括号会把"模型没说完"伪装成"模型说错了"
    try:
        obj = decode_strict(text)
    except ValueError:
        if _unbalanced(text):
            return _reject(
                ActionError(Code.OUTPUT_TRUNCATED, detail="JSON 未闭合，疑似被 max_tokens 截断"),
                repaired=False, method=method, action=None,
            )
        try:
            obj = decode_lenient(text)
            repaired = True
        except ValueError as exc:
            return _reject(
                ActionError(Code.OUTPUT_NOT_JSON, detail=str(exc)),
                repaired=False, method=method, action=None,
            )

    # [3] 结构
    try:
        action, payload = validate_schema(obj)
    except ActionError as exc:
        return _reject(exc, repaired=repaired, method=method, action=None)

    # [4] 语义（把服务端权重注入，供归一化使用）
    if action == "adjust_weights":
        payload = {**payload, "_base_weights": dict(ctx.base_weights)}
    try:
        info = validate_semantics(action, payload, ctx)
    except ActionError as exc:
        return _reject(exc, repaired=repaired, method=method, action=action)

    # [5] 归一化 → [6] 哈希
    norm = normalize(action, payload)
    h = spec_hash(action, norm)

    return Receipt(
        accepted=True,
        repaired=repaired,
        method=method,
        action=action,
        spec_hash=h,
        payload=norm,
        stats=info.get("stats"),
    )
