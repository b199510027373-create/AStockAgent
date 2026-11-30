"""事件分单点配置、标注校准与排序对比。

事件分（evidence -> 0..100）的唯一实现位于本模块。``astock.events`` 仅做
re-export，``astock.recommend`` 通过 :func:`event_scoring_params` 把权重快照写进
``run.params``，保证历史推荐可审计。

校准样本来自 ``docs/calibration/event_labels_v1.csv``：标注标签由本模块的
``POSITIVE_WORDS`` / ``NEGATIVE_WORDS`` 规则构造（153 条中 151 条可逐条复现），
另有 2 条人工覆盖（c17 新闻、c36 政策）。因此校准方法记为
``synthetic_labels_grid_search``，不宣称独立人工标注。校准不调用任何 LLM，
也不修改推荐动作/置信度（ADR-009）。
"""

from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

EVENT_SCORING_VERSION = "event-score-v2-20261128"

# 单点权重：所有事件分计算只读取这里。修改后必须重跑
# ``python -m astock.scoring`` 并更新 docs/reports 下的校准报告。
EVENT_TYPE_WEIGHTS = {"公告": 1.2, "研报": 0.8, "新闻": 0.4, "政策": 0.6}
EVENT_RATING_WEIGHT = 0.35
EVENT_POLICY_BONUS = 0.0
EVENT_TIME_DECAY_DAYS = 45.0
EVENT_NEUTRAL_SCORE = 50.0
# 未知事件类型沿用旧 events.py 的 0.7；样本中无未知类型，故不进入校准网格。
EVENT_DEFAULT_TYPE_WEIGHT = 0.7
EVENT_POSITIVE_THRESHOLD = 50.0
EVENT_NEGATIVE_THRESHOLD = 50.0

LEGACY_EVENT_TYPE_WEIGHTS = {"公告": 1.0, "研报": 1.2, "新闻": 0.8, "政策": 0.7}
LEGACY_EVENT_RATING_WEIGHT = 0.35
LEGACY_EVENT_POLICY_BONUS = 0.05

# 同分 tie-break 的固定先验：等权 + 评级 0.35 + 政策加分 0。
# 校准（含 5 折留出）只读取这里的固定先验，不读取当前 EVENT_TYPE_WEIGHTS，
# 避免把“被验证的常量”当成选择依据（rev-20261130-008 P1）。
CALIBRATION_PRIOR_TYPE_WEIGHTS = {"公告": 1.0, "研报": 1.0, "新闻": 1.0, "政策": 1.0}
CALIBRATION_PRIOR_RATING_WEIGHT = 0.35
CALIBRATION_PRIOR_POLICY_BONUS = 0.0

# 标注协议：标签由本模块词表规则生成（153 条中 151 条可逐条复现），仅 c17/c36 人工覆盖。
# 单人标注、无 Kappa；与打分词典同源，因此不能当作独立人工标注的泛化证据。
CALIBRATION_LABEL_PROTOCOL = {
    "annotators": 1,
    "double_annotation": False,
    "kappa": None,
    "derivation": "sentiment_dictionary_rule_with_manual_overrides",
    "rule_consistent_items": 151,
    "manual_overrides": ["c17: 新闻", "c36: 政策"],
    "isolated_from_scoring_dictionary": False,
}
CALIBRATION_METHOD = "synthetic_labels_grid_search"

CALIBRATION_LABELS_FILE = "docs/calibration/event_labels_v1.csv"
CALIBRATION_DATE = "2026-11-28"
CALIBRATION_SAMPLE_COUNT = 153
CALIBRATION_CASE_COUNT = 51
CALIBRATION_EVALUATION = "in_sample+5fold_grouped_holdout"
CALIBRATION_HOLDOUT_FOLDS = 5

# 5 折按 case_id 分组留出（fold 内只做评估，配置只在其余 case 上选）。
# 数值由 astock/scoring.py 的 grouped_holdout_event_config() 复算，测试会锁定。
CALIBRATION_HOLDOUT = {
    "folds": 5,
    "n_items": 153,
    "n_cases": 51,
    "item_accuracy": 0.9869,
    "case_accuracy": 0.9804,
    "macro_f1": 0.975,
    "case_ic": 0.9402,
    "item_ic": 0.9647,
    "legacy_item_accuracy": 0.9477,
    "legacy_case_accuracy": 0.902,
    "legacy_case_ic": 0.9222,
}

POSITIVE_WORDS = list(
    dict.fromkeys(
        [
            "预增", "扭亏", "增长", "回购", "增持", "中标", "签约", "签订", "合同",
            "获批", "投产", "涨价", "提价", "突破", "超预期", "分红", "订单", "合作",
            "买入", "增持", "强烈推荐", "推荐", "上调", "创新高", "放量", "利好",
            "上涨", "大涨", "小涨", "走强", "拉升", "反弹", "涨停",
        ]
    )
)
NEGATIVE_WORDS = [
    "预减", "亏损", "减持", "质押", "诉讼", "仲裁", "处罚", "立案", "问询",
    "终止", "下修", "下调", "风险提示", "退市", "停牌", "冻结", "担保",
    "逾期", "违规", "跌停", "下滑", "不及预期", "卖出", "利空", "解禁",
    "下跌", "大跌", "走弱", "回落", "承压",
]
RATING_WORDS = {
    "强烈推荐": 2.0,
    "买入": 2.0,
    "增持": 1.5,
    "推荐": 1.0,
    "优于大市": 1.0,
    "跑赢行业": 1.0,
    "中性": 0.0,
    "持有": 0.0,
    "减持": -1.5,
    "卖出": -2.0,
}

# 校准网格。时间衰减在样本上没有可识别信号，固定为 45 天。
_TYPE_WEIGHT_GRID = {
    "公告": (0.8, 1.0, 1.2),
    "研报": (0.8, 1.0, 1.2),
    "新闻": (0.4, 0.6, 0.8, 1.0),
    "政策": (0.4, 0.6, 0.8),
}
_RATING_WEIGHT_GRID = (0.0, 0.35, 0.7)
_POLICY_BONUS_GRID = (0.0, 0.05)


def sentiment(text: str) -> tuple[int, int]:
    """返回 (正面词命中数, 负面词命中数)。"""
    text = str(text or "")
    pos = sum(text.count(word) for word in POSITIVE_WORDS)
    neg = sum(text.count(word) for word in NEGATIVE_WORDS)
    return pos, neg


def event_scoring_config() -> dict[str, Any]:
    """当前生效的事件分配置（深拷贝，调用方可安全修改）。"""
    return {
        "version": EVENT_SCORING_VERSION,
        "type_weights": dict(EVENT_TYPE_WEIGHTS),
        "rating_weight": EVENT_RATING_WEIGHT,
        "policy_bonus": EVENT_POLICY_BONUS,
        "time_decay_days": EVENT_TIME_DECAY_DAYS,
        "neutral_score": EVENT_NEUTRAL_SCORE,
        "default_type_weight": EVENT_DEFAULT_TYPE_WEIGHT,
        "positive_threshold": EVENT_POSITIVE_THRESHOLD,
        "negative_threshold": EVENT_NEGATIVE_THRESHOLD,
    }


def legacy_event_config() -> dict[str, Any]:
    """校准前的配置，仅用于前后对比。"""
    return {
        "version": "event-score-v1-legacy",
        "type_weights": dict(LEGACY_EVENT_TYPE_WEIGHTS),
        "rating_weight": LEGACY_EVENT_RATING_WEIGHT,
        "policy_bonus": LEGACY_EVENT_POLICY_BONUS,
        "time_decay_days": EVENT_TIME_DECAY_DAYS,
        "neutral_score": EVENT_NEUTRAL_SCORE,
        "default_type_weight": EVENT_DEFAULT_TYPE_WEIGHT,
        "positive_threshold": EVENT_POSITIVE_THRESHOLD,
        "negative_threshold": EVENT_NEGATIVE_THRESHOLD,
    }


def calibration_prior_params() -> dict[str, Any]:
    """同分 tie-break 固定先验的审计快照（不读取当前生效权重）。"""
    return {
        "type_weights": dict(CALIBRATION_PRIOR_TYPE_WEIGHTS),
        "rating_weight": CALIBRATION_PRIOR_RATING_WEIGHT,
        "policy_bonus": CALIBRATION_PRIOR_POLICY_BONUS,
    }


def _normalize_prior(prior: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """把显式 prior 规范化为 {type_weights, rating_weight, policy_bonus}。"""
    out = calibration_prior_params()
    if prior is None:
        return out
    if "type_weights" in prior:
        weights = dict(out["type_weights"])
        weights.update({str(k): float(v) for k, v in dict(prior["type_weights"]).items()})
        out["type_weights"] = weights
    for key in ("rating_weight", "policy_bonus"):
        if key in prior:
            out[key] = float(prior[key])
    return out


def event_scoring_params() -> dict[str, Any]:
    """写入 run.params 的可审计快照（JSON 可序列化）。"""
    cfg = event_scoring_config()
    return {
        "version": cfg["version"],
        "type_weights": dict(cfg["type_weights"]),
        "rating_weight": cfg["rating_weight"],
        "policy_bonus": cfg["policy_bonus"],
        "time_decay_days": cfg["time_decay_days"],
        "neutral_score": cfg["neutral_score"],
        "default_type_weight": cfg["default_type_weight"],
        "positive_threshold": cfg["positive_threshold"],
        "negative_threshold": cfg["negative_threshold"],
        "calibration": {
            "labels_file": CALIBRATION_LABELS_FILE,
            "samples": CALIBRATION_SAMPLE_COUNT,
            "cases": CALIBRATION_CASE_COUNT,
            "method": CALIBRATION_METHOD,
            "evaluation": CALIBRATION_EVALUATION,
            "prior": calibration_prior_params(),
            "label_protocol": dict(CALIBRATION_LABEL_PROTOCOL),
            "holdout": dict(CALIBRATION_HOLDOUT),
            "calibrated_at": CALIBRATION_DATE,
            "llm_used": False,
        },
    }


def _normalize_config(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    base = event_scoring_config()
    if config is None:
        return base
    out = dict(base)
    if "type_weights" in config:
        weights = dict(base["type_weights"])
        weights.update({str(k): float(v) for k, v in dict(config["type_weights"]).items()})
        out["type_weights"] = weights
    for key in (
        "version",
        "rating_weight",
        "policy_bonus",
        "time_decay_days",
        "neutral_score",
        "default_type_weight",
        "positive_threshold",
        "negative_threshold",
    ):
        if key in config:
            out[key] = config[key]
    return out


def _rating_value(rating: Any) -> float:
    text = str(rating or "")
    for word, value in RATING_WORDS.items():
        if word in text:
            return value
    return 0.0


def _age_days(raw_time: Any, now: pd.Timestamp) -> int | None:
    if raw_time is None or raw_time == "":
        return None
    try:
        published = pd.Timestamp(raw_time)
        return max(0, int((now.normalize() - published.normalize()).days))
    except (TypeError, ValueError):
        return None


def score_events(
    evidence: Sequence[Mapping[str, Any]] | None,
    *,
    config: Mapping[str, Any] | None = None,
    now: Any = None,
) -> tuple[float, dict[str, int]]:
    """把证据列表打成 0..100 的事件分，并返回计数诊断。"""
    cfg = _normalize_config(config)
    neutral = float(cfg["neutral_score"])
    stats = {"pos": 0, "neg": 0, "news": 0, "anns": 0, "reports": 0, "policy": 0, "n": 0}
    if not evidence:
        return neutral, stats

    current = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    weighted_sum = 0.0
    weight_sum = 0.0
    for item in evidence:
        kind = str(item.get("kind") or "")
        stats["n"] += 1
        stats["anns"] += kind == "公告"
        stats["reports"] += kind == "研报"
        stats["news"] += kind == "新闻"
        stats["policy"] += kind == "政策"

        pos, neg = sentiment(str(item.get("title") or ""))
        stats["pos"] += pos
        stats["neg"] += neg
        polarity = (pos - neg) / max(1, pos + neg)
        if kind == "研报":
            polarity += float(cfg["rating_weight"]) * (_rating_value(item.get("rating")) / 2.0)
        elif kind == "政策":
            polarity += float(cfg["policy_bonus"])
        polarity = min(1.0, max(-1.0, polarity))

        age = _age_days(item.get("pub_time") or item.get("date"), current)
        decay = 1.0 if age is None else 1.0 / (1.0 + age / float(cfg["time_decay_days"]))
        type_weight = float(cfg["type_weights"].get(kind, cfg["default_type_weight"]))
        weight = type_weight * decay
        weighted_sum += weight * (neutral + neutral * polarity)
        weight_sum += weight

    score = weighted_sum / weight_sum if weight_sum else neutral
    return round(max(0.0, min(100.0, score)), 1), stats


def _label_for_score(score: float, cfg: Mapping[str, Any]) -> int:
    if score > float(cfg["positive_threshold"]):
        return 1
    if score < float(cfg["negative_threshold"]):
        return -1
    return 0


def _resolve_labels_path(path: str | Path | None) -> Path:
    target = Path(path or CALIBRATION_LABELS_FILE)
    if target.is_absolute():
        return target
    root_candidate = Path(__file__).resolve().parents[1] / target
    return root_candidate if root_candidate.exists() or not target.exists() else target


def load_labeled_samples(path: str | Path | None = None) -> list[dict[str, Any]]:
    """读取人工标注 CSV，返回逐条样本。"""
    target = _resolve_labels_path(path)
    samples: list[dict[str, Any]] = []
    with target.open(encoding="utf-8-sig", newline="") as handle:
        # 允许 CSV 头部用 # 解释 case_strength 口径；注释行不进入数据。
        rows = (line for line in handle if not line.lstrip().startswith("#"))
        for lineno, row in enumerate(csv.DictReader(rows), start=2):
            try:
                sample: dict[str, Any] = {
                    "case_id": str(row["case_id"]),
                    "label": int(row["label"]),
                    "case_strength": float(row["case_strength"]),
                    "item_label": int(row["item_label"]),
                    "kind": str(row["kind"]),
                    "title": str(row["title"]),
                    "rating": str(row.get("rating") or ""),
                    "strength": float(row["strength"]),
                }
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{target}:{lineno}: invalid label row: {exc}") from exc
            if sample["label"] not in (-1, 0, 1) or sample["item_label"] not in (-1, 0, 1):
                raise ValueError(f"{target}:{lineno}: label must be -1, 0 or 1")
            if sample["strength"] < 0 or sample["strength"] > 3:
                raise ValueError(f"{target}:{lineno}: strength must be within 0..3")
            samples.append(sample)
    if not samples:
        raise ValueError(f"{target}: no labeled samples")
    return samples


def _macro_f1(actual: Sequence[int], predicted: Sequence[int]) -> float:
    scores = []
    for label in (-1, 0, 1):
        tp = sum(1 for a, p in zip(actual, predicted, strict=True) if a == label and p == label)
        fp = sum(1 for a, p in zip(actual, predicted, strict=True) if a != label and p == label)
        fn = sum(1 for a, p in zip(actual, predicted, strict=True) if a == label and p != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        scores.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
    return round(sum(scores) / 3.0, 4)


def _rank_corr(left: Sequence[float], right: Sequence[float]) -> float | None:
    x = pd.Series(list(left), dtype=float)
    y = pd.Series(list(right), dtype=float)
    mask = x.notna() & y.notna()
    if int(mask.sum()) < 3:
        return None
    ranked_x = x[mask].rank(method="average")
    ranked_y = y[mask].rank(method="average")
    if ranked_x.std(ddof=0) == 0 or ranked_y.std(ddof=0) == 0:
        return None
    value = ranked_x.corr(ranked_y)
    return None if pd.isna(value) else round(float(value), 4)


def _score_labeled_samples(
    samples: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any] | None,
    now: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把样本逐条打分；返回 item 行与 case 聚合行，供指标/留出复用。"""
    cfg = _normalize_config(config)
    current = pd.Timestamp(now) if now is not None else pd.Timestamp.now()
    item_rows: list[dict[str, Any]] = []
    case_items: dict[str, list[dict[str, Any]]] = {}
    case_meta: dict[str, Mapping[str, Any]] = {}

    for sample in samples:
        evidence = {
            "kind": sample["kind"],
            "title": sample["title"],
            "rating": sample.get("rating") or "",
            "pub_time": current,
        }
        score, _ = score_events([evidence], config=cfg, now=current)
        item_label = int(sample["item_label"])
        item_rows.append(
            {
                "case_id": sample["case_id"],
                "score": score,
                "pred": _label_for_score(score, cfg),
                "label": item_label,
                "target": item_label * float(sample["strength"]) / 3.0,
            }
        )
        case_items.setdefault(str(sample["case_id"]), []).append(evidence)
        case_meta[str(sample["case_id"])] = sample

    case_rows: list[dict[str, Any]] = []
    for case_id, case_evidence in case_items.items():
        score, _ = score_events(case_evidence, config=cfg, now=current)
        case_rows.append(
            {
                "case_id": case_id,
                "score": score,
                "pred": _label_for_score(score, cfg),
                "label": int(case_meta[case_id]["label"]),
                "target": float(case_meta[case_id]["case_strength"]),
            }
        )
    return item_rows, case_rows


def _metrics_from_rows(
    item_rows: Sequence[Mapping[str, Any]],
    case_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    item_actual = [int(r["label"]) for r in item_rows]
    item_pred = [int(r["pred"]) for r in item_rows]
    case_actual = [int(r["label"]) for r in case_rows]
    case_pred = [int(r["pred"]) for r in case_rows]
    item_accuracy = sum(a == p for a, p in zip(item_actual, item_pred, strict=True)) / len(item_rows)
    case_accuracy = sum(a == p for a, p in zip(case_actual, case_pred, strict=True)) / len(case_rows)
    return {
        "item_accuracy": round(item_accuracy, 4),
        "case_accuracy": round(case_accuracy, 4),
        "macro_f1": _macro_f1(case_actual, case_pred),
        "ic": _rank_corr([float(r["score"]) for r in case_rows], [float(r["target"]) for r in case_rows]),
        "item_ic": _rank_corr([float(r["score"]) for r in item_rows], [float(r["target"]) for r in item_rows]),
        "n_items": len(item_rows),
        "n_cases": len(case_rows),
        "confusion": {
            "item": {f"true_{a}_pred_{p}": sum(1 for x, y in zip(item_actual, item_pred, strict=True) if x == a and y == p) for a in (-1, 0, 1) for p in (-1, 0, 1)},
            "case": {f"true_{a}_pred_{p}": sum(1 for x, y in zip(case_actual, case_pred, strict=True) if x == a and y == p) for a in (-1, 0, 1) for p in (-1, 0, 1)},
        },
    }


def evaluate_event_config(
    samples: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any] | None = None,
    *,
    now: Any = None,
) -> dict[str, Any]:
    """在人工标注样本上计算逐条准确率、案例准确率与 Rank IC。"""
    cfg = _normalize_config(config)
    item_rows, case_rows = _score_labeled_samples(samples, cfg, now)
    result = {
        "version": cfg["version"],
        "type_weights": dict(cfg["type_weights"]),
        "rating_weight": cfg["rating_weight"],
        "policy_bonus": cfg["policy_bonus"],
    }
    result.update(_metrics_from_rows(item_rows, case_rows))
    return result


def _fold_case_ids(samples: Sequence[Mapping[str, Any]], folds: int) -> list[set[str]]:
    """按 case label 分层后轮转分折，保证每折都有正/中/负 case。"""
    by_label: dict[int, set[str]] = {-1: set(), 0: set(), 1: set()}
    for sample in samples:
        by_label[int(sample["label"])].add(str(sample["case_id"]))
    fold_cases: list[set[str]] = [set() for _ in range(folds)]
    for label in (-1, 0, 1):
        for idx, case_id in enumerate(sorted(by_label[label])):
            fold_cases[idx % folds].add(case_id)
    return fold_cases


def grouped_holdout_event_config(
    samples: Sequence[Mapping[str, Any]],
    *,
    folds: int = CALIBRATION_HOLDOUT_FOLDS,
    now: Any = None,
    prior: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按 case 分组做 5 折留出：配置只在训练 case 上选，指标只在留出 case 上算。

    每折调用 :func:`calibrate_event_weights` 时传入同一个固定 ``prior``，不读取
    当前生效的 ``EVENT_TYPE_WEIGHTS``。这是对 `evaluate_event_config` 样本内指标的
    泛化补充，不替代全量校准。
    """
    case_ids = {str(sample["case_id"]) for sample in samples}
    folds = max(1, min(int(folds), len(case_ids)))
    if folds < 2:
        return {
            "folds": 0,
            "skipped": "need at least 2 cases for grouped holdout",
            "n_items": len(samples),
            "n_cases": len(case_ids),
        }

    current = pd.Timestamp(now) if now is not None else pd.Timestamp(CALIBRATION_DATE)
    prior_cfg = _normalize_prior(prior)
    fold_cases = _fold_case_ids(samples, folds)
    holdout_items: list[dict[str, Any]] = []
    holdout_cases: list[dict[str, Any]] = []
    legacy_items: list[dict[str, Any]] = []
    legacy_cases: list[dict[str, Any]] = []
    fold_metrics: list[dict[str, Any]] = []

    for fold_no, held_cases in enumerate(fold_cases, start=1):
        train = [s for s in samples if str(s["case_id"]) not in held_cases]
        test = [s for s in samples if str(s["case_id"]) in held_cases]
        if not train or not test:
            continue
        calibrated = calibrate_event_weights(train, now=current, top_k=1, prior=prior_cfg)
        item_rows, case_rows = _score_labeled_samples(test, calibrated["config"], current)
        legacy_item_rows, legacy_case_rows = _score_labeled_samples(
            test, legacy_event_config(), current
        )
        holdout_items.extend(item_rows)
        holdout_cases.extend(case_rows)
        legacy_items.extend(legacy_item_rows)
        legacy_cases.extend(legacy_case_rows)
        fold_result = _metrics_from_rows(item_rows, case_rows)
        legacy_fold = _metrics_from_rows(legacy_item_rows, legacy_case_rows)
        fold_metrics.append(
            {
                "fold": fold_no,
                "train_cases": len({str(s["case_id"]) for s in train}),
                "test_cases": len(held_cases),
                "test_items": len(test),
                "item_accuracy": fold_result["item_accuracy"],
                "case_accuracy": fold_result["case_accuracy"],
                "case_ic": fold_result["ic"],
                "legacy_item_accuracy": legacy_fold["item_accuracy"],
                "legacy_case_accuracy": legacy_fold["case_accuracy"],
                "legacy_case_ic": legacy_fold["ic"],
                "selected": {
                    "type_weights": calibrated["config"]["type_weights"],
                    "rating_weight": calibrated["config"]["rating_weight"],
                    "policy_bonus": calibrated["config"]["policy_bonus"],
                },
            }
        )

    metrics = _metrics_from_rows(holdout_items, holdout_cases)
    legacy_metrics = _metrics_from_rows(legacy_items, legacy_cases)
    return {
        "folds": len(fold_metrics),
        "method": (
            f"{len(fold_metrics)}-fold grouped by case_id; config selected on train folds only "
            "with fixed equal-weight prior"
        ),
        "prior": dict(prior_cfg),
        "n_items": len(holdout_items),
        "n_cases": len(holdout_cases),
        "item_accuracy": metrics["item_accuracy"],
        "case_accuracy": metrics["case_accuracy"],
        "macro_f1": metrics["macro_f1"],
        "case_ic": metrics["ic"],
        "item_ic": metrics["item_ic"],
        "legacy": {
            "item_accuracy": legacy_metrics["item_accuracy"],
            "case_accuracy": legacy_metrics["case_accuracy"],
            "macro_f1": legacy_metrics["macro_f1"],
            "case_ic": legacy_metrics["ic"],
            "item_ic": legacy_metrics["item_ic"],
        },
        "fold_metrics": fold_metrics,
    }


def _config_deviation(config: Mapping[str, Any]) -> float:
    weights = dict(config["type_weights"])
    return sum(abs(float(weights.get(kind, 1.0)) - 1.0) for kind in ("公告", "研报", "新闻", "政策"))


def calibrate_event_weights(
    samples: Sequence[Mapping[str, Any]],
    *,
    now: Any = None,
    top_k: int = 5,
    prior: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """在标注样本上网格搜索权重；准确率优先，其次 IC，同分取离固定先验更近者。

    ``prior`` 缺省为等权固定先验（:func:`calibration_prior_params`）。校准只读取传入
    的 prior，不读取当前 ``EVENT_TYPE_WEIGHTS``，因此留出折与全样本使用同一先验，
    选择结果不依赖被验证的常量。
    """
    current = pd.Timestamp(now) if now is not None else pd.Timestamp(CALIBRATION_DATE)
    prior_cfg = _normalize_prior(prior)
    results: list[dict[str, Any]] = []
    for ann in _TYPE_WEIGHT_GRID["公告"]:
        for report in _TYPE_WEIGHT_GRID["研报"]:
            for news in _TYPE_WEIGHT_GRID["新闻"]:
                for policy in _TYPE_WEIGHT_GRID["政策"]:
                    for rating in _RATING_WEIGHT_GRID:
                        for bonus in _POLICY_BONUS_GRID:
                            cfg: dict[str, Any] = {
                                "version": EVENT_SCORING_VERSION,
                                "type_weights": {
                                    "公告": ann,
                                    "研报": report,
                                    "新闻": news,
                                    "政策": policy,
                                },
                                "rating_weight": rating,
                                "policy_bonus": bonus,
                                "time_decay_days": EVENT_TIME_DECAY_DAYS,
                                "neutral_score": EVENT_NEUTRAL_SCORE,
                                "default_type_weight": EVENT_DEFAULT_TYPE_WEIGHT,
                                "positive_threshold": EVENT_POSITIVE_THRESHOLD,
                                "negative_threshold": EVENT_NEGATIVE_THRESHOLD,
                            }
                            metrics = evaluate_event_config(samples, cfg, now=current)
                            deviation = _config_deviation(cfg)
                            prior_weight_map = dict(prior_cfg["type_weights"])
                            prior_deviation = abs(rating - float(prior_cfg["rating_weight"])) + abs(
                                bonus - float(prior_cfg["policy_bonus"])
                            )
                            for kind, prior_weight in prior_weight_map.items():
                                prior_deviation += abs(
                                    float(cfg["type_weights"][kind]) - float(prior_weight)
                                )
                            objective = (
                                100.0 * metrics["item_accuracy"]
                                + 20.0 * metrics["case_accuracy"]
                                + (metrics["ic"] or -1.0)
                                - 0.002 * deviation
                            )
                            results.append(
                                {
                                    "config": cfg,
                                    "metrics": metrics,
                                    "objective": round(objective, 6),
                                    "deviation": round(deviation, 4),
                                    "prior_deviation": round(prior_deviation, 4),
                                }
                            )
    results.sort(key=lambda row: (row["objective"], -row["prior_deviation"]), reverse=True)
    best = results[0]
    return {
        "config": best["config"],
        "metrics": best["metrics"],
        "objective": best["objective"],
        "grid_points": len(results),
        "prior": dict(prior_cfg),
        "top": [
            {
                "type_weights": row["config"]["type_weights"],
                "rating_weight": row["config"]["rating_weight"],
                "policy_bonus": row["config"]["policy_bonus"],
                "item_accuracy": row["metrics"]["item_accuracy"],
                "case_accuracy": row["metrics"]["case_accuracy"],
                "ic": row["metrics"]["ic"],
                "objective": row["objective"],
            }
            for row in results[:top_k]
        ],
    }


def compare_event_rankings(
    candidates: Sequence[Mapping[str, Any]],
    *,
    old_config: Mapping[str, Any] | None = None,
    new_config: Mapping[str, Any] | None = None,
    now: Any = None,
    top_n: int = 5,
) -> dict[str, Any]:
    """按旧/新事件权重重算复合分，返回排序变化。"""
    old_cfg = _normalize_config(old_config or legacy_event_config())
    new_cfg = _normalize_config(new_config or event_scoring_config())
    current = pd.Timestamp(now) if now is not None else pd.Timestamp("2026-11-28")
    rows: list[dict[str, Any]] = []
    for candidate in candidates:
        evidence = candidate.get("evidence") or []
        technical = float(candidate.get("technical_score") or 0.0)
        old_event, _ = score_events(evidence, config=old_cfg, now=current)
        new_event, _ = score_events(evidence, config=new_cfg, now=current)
        rows.append(
            {
                "code": str(candidate.get("code") or ""),
                "name": str(candidate.get("name") or ""),
                "technical_score": technical,
                "event_score_old": old_event,
                "event_score_new": new_event,
                "composite_old": round(0.65 * technical + 0.35 * old_event, 1),
                "composite_new": round(0.65 * technical + 0.35 * new_event, 1),
            }
        )
    old_order = sorted(rows, key=lambda row: row["composite_old"], reverse=True)
    new_order = sorted(rows, key=lambda row: row["composite_new"], reverse=True)
    old_rank = {row["code"]: idx + 1 for idx, row in enumerate(old_order)}
    for idx, row in enumerate(new_order):
        row["rank_old"] = old_rank[row["code"]]
        row["rank_new"] = idx + 1
        row["rank_delta"] = row["rank_old"] - row["rank_new"]
    return {
        "rows": new_order,
        "rank_correlation": _rank_corr([r["composite_old"] for r in rows], [r["composite_new"] for r in rows]),
        "top_n": top_n,
        "top_n_overlap": len({r["code"] for r in old_order[:top_n]} & {r["code"] for r in new_order[:top_n]}),
        "old_config": old_cfg,
        "new_config": new_cfg,
    }


def load_ranking_scenarios(path: str | Path) -> list[dict[str, Any]]:
    """读取排序对比 fixture；每个 scenario 至少含 id 与 candidates。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    scenarios = payload.get("scenarios") if isinstance(payload, Mapping) else None
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError(f"{path}: scenarios must be a non-empty list")
    for scenario in scenarios:
        if not isinstance(scenario, Mapping) or "id" not in scenario or "candidates" not in scenario:
            raise ValueError(f"{path}: scenario needs id and candidates")
    return [dict(scenario) for scenario in scenarios]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="事件分权重校准")
    parser.add_argument("--labels", default=CALIBRATION_LABELS_FILE)
    parser.add_argument("--now", default=CALIBRATION_DATE)
    parser.add_argument(
        "--compare",
        default="",
        help="排序对比 fixture（docs/calibration/ranking_comparison_v1.json）",
    )
    args = parser.parse_args(argv)
    if args.compare:
        scenarios = load_ranking_scenarios(args.compare)
        comparison = {
            scenario["id"]: compare_event_rankings(
                scenario["candidates"],
                now=scenario.get("now") or args.now,
                top_n=int(scenario.get("top_n") or 5),
            )
            for scenario in scenarios
        }
        print(json.dumps(comparison, ensure_ascii=False, indent=2))
        return 0

    samples = load_labeled_samples(args.labels)
    legacy = evaluate_event_config(samples, legacy_event_config(), now=args.now)
    calibrated = calibrate_event_weights(samples, now=args.now)
    holdout = grouped_holdout_event_config(samples, now=args.now)
    payload = {
        "labels_file": str(_resolve_labels_path(args.labels)),
        "samples": len(samples),
        "method": CALIBRATION_METHOD,
        "prior": calibration_prior_params(),
        "label_protocol": dict(CALIBRATION_LABEL_PROTOCOL),
        "legacy": legacy,
        "calibrated": calibrated["metrics"],
        "holdout": holdout,
        "selected": {
            "type_weights": calibrated["config"]["type_weights"],
            "rating_weight": calibrated["config"]["rating_weight"],
            "policy_bonus": calibrated["config"]["policy_bonus"],
        },
        "grid_points": calibrated["grid_points"],
        "top": calibrated["top"],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
