"""
Lab 06 · Module 5: HarnessDev 多轮去噪评测与多桶防退化晋级门禁（K >= 3）

直接落地 UE_DSH_RSI_Engineering_Spec.md 第 2.3 & 2.4 节的生产级验收红线：
  1. 区分 pass@k（K 次里碰巧对 1 次）与 pass^k（K 次全部稳定通过）：
     线上生产环境关心的是稳定可靠性（mean_score 与 pass^k），绝不能靠单次偶发涨分合代码！
  2. 多桶均衡门禁（Multi-Task Non-Regression）：
     要求总加权分净提升 >= min_score_delta，且【任意单个任务桶】不得出现退化
     （杜绝修了 A 类题却把 B 类题改坏的过拟合）。
  3. Token 成本红线（max_token_cost_ratio）：
     防止靠堆叠 3 倍冗余上下文换取微弱涨分。
  4. 零成本蒙特卡洛仿真（simulate_single_vs_k3_false_positive）：
     用统计数据直观证明：当底模/任务存在自然波动时，K=1 门禁的误晋级率（False Positive）
     高达 ~30%，而 K=3 去噪门禁能大幅压制噪声误判！
"""

from __future__ import annotations

import math
import random
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class TrialOutcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    trial_idx: int = Field(ge=0)
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    tokens: int = Field(ge=0)


class TaskMultiTrialStats(BaseModel):
    model_config = ConfigDict(frozen=True)

    task_id: str
    bucket: str
    k_trials: int
    pass_rate: float
    pass_at_k: bool       # 至少 1 次通过（衡量潜力上限）
    pass_pow_k: bool      # K 次全部通过（衡量生产稳定性）
    mean_score: float
    std_score: float
    avg_tokens: float


class SuiteEvalSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    weighted_score: float
    bucket_scores: dict[str, float]
    avg_tokens: float
    pass_at_k_rate: float
    pass_pow_k_rate: float
    tasks: list[TaskMultiTrialStats]


class GateConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    min_trials_k: int = 3
    min_score_delta: float = 0.03
    max_bucket_regression: float = 0.00
    max_token_cost_ratio: float = 1.25
    bucket_weights: dict[str, float] = Field(
        default_factory=lambda: {"mcp_protocol": 0.5, "log_forensics": 0.5}
    )


class GateDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    decision: Literal["PROMOTE", "REJECT"]
    weighted_delta: float
    token_cost_ratio: float
    bucket_deltas: dict[str, float]
    reasons: list[str]


def aggregate_task_trials(
    task_id: str,
    bucket: str,
    trials: list[TrialOutcome],
) -> TaskMultiTrialStats:
    k = len(trials)
    if k == 0:
        raise ValueError(f"Task '{task_id}' has zero trials")
    scores = [t.score for t in trials]
    mean = sum(scores) / k
    variance = sum((s - mean) ** 2 for s in scores) / k
    std = math.sqrt(variance)
    pass_cnt = sum(1 for t in trials if t.passed)
    return TaskMultiTrialStats(
        task_id=task_id,
        bucket=bucket,
        k_trials=k,
        pass_rate=round(pass_cnt / k, 4),
        pass_at_k=pass_cnt >= 1,
        pass_pow_k=pass_cnt == k,
        mean_score=round(mean, 4),
        std_score=round(std, 4),
        avg_tokens=round(sum(t.tokens for t in trials) / k, 1),
    )


def summarize_suite(
    label: str,
    task_stats: list[TaskMultiTrialStats],
    bucket_weights: dict[str, float],
) -> SuiteEvalSnapshot:
    buckets: dict[str, list[TaskMultiTrialStats]] = {}
    for ts in task_stats:
        buckets.setdefault(ts.bucket, []).append(ts)

    bucket_scores: dict[str, float] = {}
    for b, items in buckets.items():
        bucket_scores[b] = round(sum(x.mean_score for x in items) / len(items), 4)

    total_w = sum(bucket_weights.get(b, 0.0) for b in bucket_scores)
    if total_w > 0:
        weighted = sum(bucket_scores[b] * bucket_weights.get(b, 0.0) for b in bucket_scores) / total_w
    else:
        weighted = sum(bucket_scores.values()) / len(bucket_scores) if bucket_scores else 0.0

    n = len(task_stats)
    return SuiteEvalSnapshot(
        label=label,
        weighted_score=round(weighted, 4),
        bucket_scores=bucket_scores,
        avg_tokens=round(sum(x.avg_tokens for x in task_stats) / n, 1) if n else 0.0,
        pass_at_k_rate=round(sum(1 for x in task_stats if x.pass_at_k) / n, 4) if n else 0.0,
        pass_pow_k_rate=round(sum(1 for x in task_stats if x.pass_pow_k) / n, 4) if n else 0.0,
        tasks=task_stats,
    )


def evaluate_promotion_gate(
    baseline: SuiteEvalSnapshot,
    candidate: SuiteEvalSnapshot,
    config: GateConfig,
) -> GateDecision:
    reasons: list[str] = []

    # 红线 1：K 次重复试验去噪门槛
    min_obs_k = min((t.k_trials for t in candidate.tasks), default=0)
    if min_obs_k < config.min_trials_k:
        reasons.append(
            f"INSUFFICIENT_TRIALS: observed K={min_obs_k} < required min_trials_k={config.min_trials_k}"
        )

    # 红线 2：加权主指标净提升超过噪声下界
    weighted_delta = round(candidate.weighted_score - baseline.weighted_score, 4)
    if weighted_delta < config.min_score_delta:
        reasons.append(
            f"DELTA_TOO_SMALL: weighted_delta={weighted_delta:+.4f} < min_score_delta={config.min_score_delta:+.4f}"
        )

    # 红线 3：多任务桶均衡不偏科（禁止任一子桶退化）
    bucket_deltas: dict[str, float] = {}
    for b, base_s in baseline.bucket_scores.items():
        cand_s = candidate.bucket_scores.get(b, 0.0)
        delta = round(cand_s - base_s, 4)
        bucket_deltas[b] = delta
        if delta < -config.max_bucket_regression:
            reasons.append(
                f"BUCKET_REGRESSION: bucket '{b}' regressed {delta:+.4f} "
                f"(allowed >= {-config.max_bucket_regression:+.4f})"
            )

    # 红线 4：Token 成本护栏
    token_ratio = (
        round(candidate.avg_tokens / baseline.avg_tokens, 4)
        if baseline.avg_tokens > 0
        else 1.0
    )
    if token_ratio > config.max_token_cost_ratio:
        reasons.append(
            f"TOKEN_BUDGET_EXCEEDED: ratio={token_ratio:.2f}x > max_token_cost_ratio={config.max_token_cost_ratio:.2f}x"
        )

    if not reasons:
        return GateDecision(
            decision="PROMOTE",
            weighted_delta=weighted_delta,
            token_cost_ratio=token_ratio,
            bucket_deltas=bucket_deltas,
            reasons=["All HarnessDev denoising, multi-bucket balance, and token cost gates passed."],
        )
    return GateDecision(
        decision="REJECT",
        weighted_delta=weighted_delta,
        token_cost_ratio=token_ratio,
        bucket_deltas=bucket_deltas,
        reasons=reasons,
    )


def simulate_single_vs_k3_false_positive(
    num_experiments: int = 500,
    num_tasks: int = 8,
    true_pass_prob: float = 0.70,
    min_delta: float = 0.05,
    seed: int = 42,
) -> dict[str, float]:
    """
    零成本统计仿真：假设候选版本与基线【真实能力完全相同】（零真实提升），
    对比 K=1 单次评测 vs K=3 / K=5 多轮去噪评测的“误晋级率（False Positive Rate）”。
    """
    rng = random.Random(seed)
    results: dict[str, float] = {}
    for k in (1, 3, 5):
        false_promotes = 0
        for _ in range(num_experiments):
            # 基线固定真值 true_pass_prob，候选跑 K 次采样均值
            cand_hits = sum(1 for _ in range(num_tasks * k) if rng.random() < true_pass_prob)
            cand_rate = cand_hits / (num_tasks * k)
            if cand_rate - true_pass_prob >= min_delta:
                false_promotes += 1
        results[f"k{k}_false_positive_rate_pct"] = round((false_promotes / num_experiments) * 100.0, 1)
    return results
