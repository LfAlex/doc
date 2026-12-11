"""声明式因子 AST：静态校验、回看窗口估计、规范化哈希输入。

只做静态判断，不执行任何表达式——这是"不许 AI 写 Python"的落点。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from .errors import ActionError, Code

#: 算子签名：expr=子节点，window=整数窗口，k=常数倍数
OP_SIGNATURES: dict[str, tuple[str, ...]] = {
    "ts_mean": ("expr", "window"),
    "ts_std": ("expr", "window"),
    "ts_sum": ("expr", "window"),
    "ts_min": ("expr", "window"),
    "ts_max": ("expr", "window"),
    "ts_rank": ("expr", "window"),
    "ts_delay": ("expr", "window"),
    "ts_delta": ("expr", "window"),
    "ts_pct_change": ("expr", "window"),
    "decay_linear": ("expr", "window"),
    "ts_corr": ("expr", "expr", "window"),
    "ts_cov": ("expr", "expr", "window"),
    "rank": ("expr",),
    "zscore": ("expr",),
    "neutralize_industry": ("expr",),
    "winsorize": ("expr", "k"),
    "add": ("expr", "expr"),
    "sub": ("expr", "expr"),
    "mul": ("expr", "expr"),
    "div": ("expr", "expr"),
    "neg": ("expr",),
    "abs": ("expr",),
    "log1p": ("expr",),
    "sign": ("expr",),
}

MAX_NODES = 64
MAX_DEPTH = 8
MIN_WINDOW = 2
MAX_WINDOW = 250
MAX_WINDOWS = 8
FORBIDDEN_KEYS = frozenset({"code", "expr", "import", "path", "__class__", "eval", "lambda"})


@dataclass(frozen=True)
class AstStats:
    nodes: int
    depth: int
    windows: tuple[int, ...]
    lookback: int


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _as_int(x: Any) -> int | None:
    """30.0 与 30 视为同一个窗口——模型经常这么写，没必要报错。"""
    if _is_int(x):
        return x
    if isinstance(x, float) and x.is_integer():
        return int(x)
    return None


def validate_ast(
    ast: Any,
    *,
    fields: Iterable[str] | None = None,
    ops: Iterable[str] | None = None,
) -> AstStats:
    """校验 AST 并返回统计量。任一违规直接抛 ActionError。"""
    field_set = set(fields) if fields is not None else None
    op_set = set(ops) if ops is not None else None

    state = {"nodes": 0, "depth": 0, "windows": []}

    def walk(node: Any, depth: int) -> int:
        if depth > MAX_DEPTH:
            raise ActionError(Code.DSL_TOO_DEEP, detail=f"嵌套深度超过 {MAX_DEPTH}")
        state["nodes"] += 1
        if state["nodes"] > MAX_NODES:
            raise ActionError(Code.DSL_TOO_LARGE, detail=f"节点数超过 {MAX_NODES}")
        state["depth"] = max(state["depth"], depth)

        if not isinstance(node, dict):
            raise ActionError(Code.SCHEMA_INVALID, detail="AST 节点必须是 JSON 对象")

        for key in node:
            if key in FORBIDDEN_KEYS:
                raise ActionError(Code.DSL_FORBIDDEN_KEY, detail=f"禁止的键 {key}")

        # 叶子：字段引用
        if set(node) == {"field"}:
            name = node["field"]
            if not isinstance(name, str):
                raise ActionError(Code.INVALID_VALUE, path="field", detail="字段名必须是字符串")
            if field_set is not None and name not in field_set:
                raise ActionError(Code.FIELD_UNKNOWN, path=f"field:{name}", detail=f"未知字段 {name}")
            return 1  # 当天数据即可，回看 1 天

        if "op" not in node:
            raise ActionError(Code.SCHEMA_INVALID, detail="节点必须含 field 或 op")
        extra = set(node) - {"op", "args"}
        if extra:
            raise ActionError(Code.SCHEMA_INVALID, detail=f"算子节点只允许 op / args，多出 {sorted(extra)}")

        op = node["op"]
        sig = OP_SIGNATURES.get(op) if isinstance(op, str) else None
        if sig is None:
            raise ActionError(Code.OP_UNKNOWN, path="op", detail=f"未知算子 {op}")
        if op_set is not None and op not in op_set:
            raise ActionError(Code.OP_UNKNOWN, path="op", detail=f"算子 {op} 未开放")

        args = node.get("args")
        if not isinstance(args, list) or len(args) != len(sig):
            raise ActionError(Code.OP_ARITY, path="args", detail=f"{op} 需要 {len(sig)} 个参数")

        if op == "div" and _is_num(args[1]) and float(args[1]) == 0.0:
            raise ActionError(Code.DSL_DIV_ZERO, detail="除数不能为 0")

        lookbacks: list[int] = []
        for spec, arg in zip(sig, args):
            if spec == "expr":
                lookbacks.append(walk(arg, depth + 1))
            elif spec == "window":
                w = _as_int(arg)
                if w is None:
                    raise ActionError(Code.INVALID_VALUE, path="args", detail=f"{op} 的窗口必须是整数")
                if not (MIN_WINDOW <= w <= MAX_WINDOW):
                    raise ActionError(
                        Code.DSL_BAD_WINDOW, detail=f"窗口须在 {MIN_WINDOW}-{MAX_WINDOW}，收到 {w}"
                    )
                state["windows"].append(w)
            elif spec == "k":
                if not _is_num(arg) or not (1 <= float(arg) <= 5):
                    raise ActionError(Code.INVALID_VALUE, detail="winsorize 的 k 须在 1-5")

        if len(state["windows"]) > MAX_WINDOWS:
            raise ActionError(Code.DSL_TOO_MANY_WINDOWS, detail=f"窗口数超过 {MAX_WINDOWS}")

        base = max(lookbacks) if lookbacks else 1
        if "window" in sig:
            # 保守估计：嵌套窗口相加。ts_mean(ts_std(close,20),60) 的真实回看是 79 天
            base += _as_int(args[sig.index("window")]) - 1
        return base

    lookback = walk(ast, 1)
    return AstStats(
        nodes=state["nodes"],
        depth=state["depth"],
        windows=tuple(state["windows"]),
        lookback=lookback,
    )


def ast_lookback(ast: Any, **kwargs: Any) -> int:
    """只要回看天数时的便捷入口。"""
    return validate_ast(ast, **kwargs).lookback


def _canon(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _canon(v) for k, v in sorted(node.items())}
    if isinstance(node, list):
        return [_canon(x) for x in node]
    # 30 与 30.0 必须规范化成同一个值，否则幂等失效
    if isinstance(node, float) and node.is_integer():
        return int(node)
    return node


def canonical(ast: Any) -> str:
    """规范化字符串，用于去重与比对。"""
    return json.dumps(_canon(ast), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
