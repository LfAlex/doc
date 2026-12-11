"""四段式 prompt 组装：SYS / CTX / TASK / OUT。

稳定的部分（规则、算子表、输出契约）放前面以便命中前缀缓存；
每轮变化的部分（试验台账、配置、预算）放后面，且按重要性降序裁剪。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

PROMPT_VERSION = "v1.3"

SYSTEM_PROMPT = """你是 A 股日频量化研究助手。你只能通过提交 JSON 动作来推进研究，不能写代码、不能调参以外地改变系统行为。

硬性约束：
1. 每次回复只输出一个 JSON 对象，schema 见 OUTPUT CONTRACT。不要输出任何 JSON 之外的文字。
2. 你提出的因子必须能被证伪：给出 falsify_if，写明什么条件下你认输。
3. 你只能使用 CTX 中列出的字段与算子。字段不存在就是不存在，不要编。
4. 你看到的收益、IC、回撤都是研究快照上的数字，不是实盘结果。不要在 reason 里把它们说成"已验证"。
5. 你不能修改回测区间、费用、滑点、基准、股票池、因子名、版本号、状态。这些属于冻结区，提交会被拒绝。
6. 权重调整用 adjust_weights，删除因子用 drop_factor；不要用 patch_config 绕过。
7. 连续两次提交相同内容会被判定为无效迭代，直接消耗预算。
8. 不知道就提交 request_diagnostics 或 stop，不要猜着改。"""

OUTPUT_CONTRACT = {
    "schema_version": "research-action-v1",
    "action": "propose_factor | mutate_factor | adjust_weights | patch_config | "
              "drop_factor | request_diagnostics | stop",
    "payload": {"...": "按 action 取对应字段"},
    "reason": "一句话说明为什么做这个动作，会进审计",
}

TASK_BODIES: dict[str, str] = {
    "propose_factor": """提出一个新因子。
payload 字段：name, hypothesis（经济学含义，20-200 字）, dsl（见算子表）,
falsify_if（可判定条件，例如 "样本外 IC 均值 <= 0 或 ICIR < 0.2"）,
expected_direction（正向/负向）, expected_ic_range（如 [0.02, 0.05]）。
dsl 只能用算子表里的算子，窗口 2-250，嵌套不超过 8 层。""",
    "mutate_factor": """在上一轮因子的基础上做单点变异。
payload 字段：parent_trial_id, dsl, mutation_reason（说明只改了什么）。
一次只改一处：换窗口、换算子、加中性化，三选一。""",
    "adjust_weights": """调整现有因子权重。
payload 字段：weight_deltas（{因子名: 增量}，可正可负）。
只能调整配置里已有的因子；增量后权重必须仍为正，要删因子请用 drop_factor。
单轮单因子增量绝对值不超过 0.15。""",
    "patch_config": """按路径修改配置的非冻结字段。
payload 字段：ops（[{op: set|unset, path, value}]）。
path 用点号，例如 selection.top_n、exit_rules.0.stop_loss。""",
    "drop_factor": """移除一个因子。
payload 字段：factor_name, reason。移除后权重需重新归一，系统会自动处理。""",
    "request_diagnostics": """请求更多诊断数据再决定下一步。
payload 字段：trial_id, metric_names（如 ["ic_by_year", "turnover", "industry_exposure"]）。""",
    "stop": """结束本轮研究。
payload 字段：conclusion（结论，含"没找到"这种负结果）, unresolved（遗留问题列表）。""",
}


def build_system_block() -> str:
    return "\n\n".join(
        [
            SYSTEM_PROMPT,
            "【算子表】\n"
            "时序：ts_mean/ts_std/ts_sum/ts_min/ts_max/ts_rank/ts_delay/ts_delta/"
            "ts_pct_change/decay_linear(expr, window)\n"
            "双序列：ts_corr/ts_cov(expr, expr, window)\n"
            "截面：rank/zscore/neutralize_industry(expr)\n"
            "变换：winsorize(expr, k=1-5)/log1p/abs/sign/neg\n"
            "算术：add/sub/mul/div(expr, expr)\n"
            "叶子：{\"field\": \"<CTX.fields 中的字段>\"}",
            "【OUTPUT CONTRACT】\n" + json.dumps(OUTPUT_CONTRACT, ensure_ascii=False, indent=2),
        ]
    )


def _spend(ctx: dict) -> str:
    budget = ctx.get("budget", {})
    return (
        f"本轮预算：剩余试验 {budget.get('trials_left', '?')} 次，"
        f"剩余 token {budget.get('tokens_left', '?')}，"
        f"已用 DSR 修正次数 {budget.get('dsr_corrections', 0)}"
    )


def build_context_block(ctx: dict, *, max_trials: int = 12, max_weights: int = 60) -> str:
    """按重要性降序拼装，超长时先丢尾部（试验台账 -> 因子列表）。"""
    parts: list[str] = []

    snapshot = ctx.get("snapshot", {})
    parts.append(
        f"【快照】snapshot_id={snapshot.get('id')} 交易日={snapshot.get('trade_date')} "
        f"可用历史={snapshot.get('available_history')} 天 股票池={ctx.get('universe_size')} 只"
    )

    stage = ctx.get("stage", {})
    parts.append(
        f"【阶段目标】{stage.get('goal')} 当前进度：{stage.get('progress')} "
        f"距达标：{stage.get('gap')}"
    )

    weights = list(ctx.get("base_weights", {}).items())[:max_weights]
    parts.append("【当前配置】" + json.dumps(
        {
            "strategy": ctx.get("strategy_name"),
            "weights": dict(weights),
            "top_n": ctx.get("selection", {}).get("top_n"),
            "exit_rules": ctx.get("exit_rules", []),
        },
        ensure_ascii=False,
    ))

    trials = ctx.get("trials", [])[:max_trials]
    rows = [
        {
            "trial_id": t.get("trial_id"),
            "action": t.get("action"),
            "spec": t.get("spec_summary"),
            "ic": t.get("ic"),
            "icir": t.get("icir"),
            "verdict": t.get("verdict"),
        }
        for t in trials
    ]
    parts.append(f"【试验台账（最近 {len(rows)} 条，越靠前越新）】" + json.dumps(rows, ensure_ascii=False))

    if ctx.get("failures"):
        parts.append("【已失败假设，不要重复】" + json.dumps(ctx["failures"][:8], ensure_ascii=False))

    parts.append(_spend(ctx))
    return "\n\n".join(parts)


def build_task_block(action: str) -> str:
    if action not in TASK_BODIES:
        # 由调用方决定本轮该做什么，模型无权自选；这里只做兜底
        action = "propose_factor"
    return f"【本轮任务】\n{TASK_BODIES[action]}"


def build_messages(
    ctx: dict,
    action: str,
    *,
    feedback: list[dict] | None = None,
) -> list[dict]:
    """feedback 来自上一轮的 Receipt.to_feedback()，用于定向修复。"""
    user_parts = [build_context_block(ctx), build_task_block(action)]
    if feedback:
        user_parts.append(
            "【上一轮被拒绝的原因，请只修这些点】\n" + json.dumps(feedback, ensure_ascii=False)
        )
    user_parts.append("现在只输出一个 JSON 对象。")
    return [
        {"role": "system", "content": build_system_block()},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def prompt_hash() -> str:
    """prompt 冻结校验：内容变了，历史试验的可比性就断了。"""
    body = build_system_block() + json.dumps(TASK_BODIES, sort_keys=True, ensure_ascii=False) + PROMPT_VERSION
    return hashlib.sha256(body.encode()).hexdigest()[:16]
