"""LightGBM 训练器 —— Walk-Forward 滚动窗口，严格时间序列切分（禁随机打乱）。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from loguru import logger


@dataclass
class TrainResult:
    """训练结果。"""

    predictions: pd.DataFrame  # index=(date,symbol), columns=pred
    ic: float
    rank_ic: float
    feature_importance: pd.Series
    n_windows: int


def calc_ic(pred: pd.Series, label: pd.Series) -> tuple[float, float]:
    """计算 IC 与 RankIC（按日截面）。"""
    df = pd.DataFrame({"pred": pred, "label": label}).dropna()
    if df.empty:
        return 0.0, 0.0
    ic = df.groupby(level="date").apply(
        lambda g: g["pred"].corr(g["label"]) if len(g) > 2 else np.nan
    ).mean()
    rank_ic = df.groupby(level="date").apply(
        lambda g: g["pred"].corr(g["label"], method="spearman") if len(g) > 2 else np.nan
    ).mean()
    return float(ic) if not np.isnan(ic) else 0.0, float(rank_ic) if not np.isnan(rank_ic) else 0.0


class WalkForwardTrainer:
    """滚动训练：train_window 训练、test_window 预测，窗口向后滑动。"""

    def __init__(
        self,
        train_window: int = 252,
        test_window: int = 21,
        topk: int = 50,
        n_drop: int = 5,
        label_mode: str = "raw",
    ) -> None:
        if label_mode not in {"raw", "rank"}:
            raise ValueError("label_mode 只能是 raw 或 rank")
        self.train_window = train_window
        self.test_window = test_window
        self.topk = topk
        self.n_drop = n_drop
        self.label_mode = label_mode

    def fit_predict(self, features: pd.DataFrame) -> TrainResult:
        """输入 (date,symbol) 因子表含 label，输出样本外预测。"""
        import lightgbm as lgb

        dates = sorted(features.index.get_level_values("date").unique())
        feature_cols = [c for c in features.columns if c != "label"]
        raw_label = features["label"]
        # rank 标签只用于训练：每日截面百分位，强化相对排序；
        # 对外 IC 仍按原始 T+1 收益计算，保证各版本口径可比。
        train_label = (
            raw_label.groupby(level="date").rank(pct=True) - 0.5
            if self.label_mode == "rank"
            else raw_label
        )
        all_preds: list[pd.Series] = []
        importance = pd.Series(0.0, index=feature_cols)
        n_windows = 0

        for i in range(self.train_window, len(dates), self.test_window):
            train_dates = dates[i - self.train_window : i]
            test_dates = dates[i : i + self.test_window]
            if not test_dates:
                break

            train = features.loc[features.index.get_level_values("date").isin(train_dates)]
            test = features.loc[features.index.get_level_values("date").isin(test_dates)]
            X_train = train[feature_cols].replace([np.inf, -np.inf], np.nan).fillna(0)
            y_train = train_label.reindex(train.index).clip(-0.2, 0.2)
            X_test = test[feature_cols].replace([np.inf, -np.inf], np.nan).fillna(0)

            if X_train.empty or X_test.empty or y_train.nunique() < 2:
                continue

            model = lgb.LGBMRegressor(
                n_estimators=200, learning_rate=0.05, num_leaves=31,
                min_child_samples=40, subsample=0.8, colsample_bytree=0.8,
                random_state=42, verbosity=-1, n_jobs=-1,
            )
            model.fit(X_train, y_train)
            pred = pd.Series(model.predict(X_test), index=test.index, name="pred")
            all_preds.append(pred)
            importance = pd.Series(model.feature_importances_, index=feature_cols)
            n_windows += 1
            logger.info(f"窗口 {n_windows}: 训练 {len(train)} 条，预测 {len(test)} 条")

        if not all_preds:
            raise RuntimeError("Walk-Forward 未产出任何预测，请检查数据量与 train_window")

        predictions = pd.concat(all_preds)
        joined = raw_label.to_frame("label").join(predictions, how="inner")
        ic, rank_ic = calc_ic(joined["pred"], joined["label"])
        logger.info(
            f"Walk-Forward 完成：{n_windows} 个窗口，label={self.label_mode}，"
            f"IC={ic:.4f}, RankIC={rank_ic:.4f}"
        )
        return TrainResult(predictions, ic, rank_ic, importance, n_windows)
