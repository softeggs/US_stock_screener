"""交易决策模型抽象协议、纯白盒基线模型与 LightGBM 元标签模型（内置 TreeSHAP 归因）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

import lightgbm as lgb
import numpy as np

from .features import FEATURE_NAME_CN, FEATURE_NAMES
from .schemas import CandidateSignal, ModelManifest, ModelScoreResult, ShapContribution


class BaseDecisionModel(ABC):
    """统一决策模型契约（为 V2 深度学习模型与 external_signal_weight 预留统一插槽）。"""

    def __init__(self, manifest: ModelManifest) -> None:
        self.manifest = manifest
        self.version = manifest.version
        self.external_signal_weight = float(manifest.external_signal_weight or 0.0)

    @abstractmethod
    def score_candidate(
        self,
        features: dict[str, float],
        candidate: CandidateSignal,
        *,
        external_score: float = 0.0,
    ) -> ModelScoreResult:
        """评估候选信号是否放行、输出胜率预测与仓位权重及中文特征归因。"""


class RuleOnlyBaselineModel(BaseDecisionModel):
    """V0 纯白盒先验规则基线模型：完全不依赖机器学习，按五要素规则总分直通放行。"""

    def __init__(self, manifest: ModelManifest) -> None:
        super().__init__(manifest)
        self.min_rule_score = float(manifest.params.get('min_rule_score', 60.0))

    def score_candidate(
        self,
        features: dict[str, float],
        candidate: CandidateSignal,
        *,
        external_score: float = 0.0,
    ) -> ModelScoreResult:
        total = candidate.explanation.sub_scores.total
        # 即使在纯白盒模式也按总分映射到 [0.4, 0.9] 的可比置信度，便于同图观察
        prob = max(0.0, min(1.0, total / 100.0))
        approved = total >= self.min_rule_score
        weight = 1.0 if total >= 82.0 else (0.75 if total >= 70.0 else 0.55)
        reject = None if approved else f'纯规则白盒总分 {total:.1f} 低于阈值 {self.min_rule_score:.1f}'
        return ModelScoreResult(
            approved=approved,
            win_probability=round(prob, 4),
            position_weight=weight if approved else 0.0,
            model_version=self.version,
            external_signal_weight=self.external_signal_weight,
            reject_reason=reject,
            shap_top5=[],
        )


class LightGBMMetaModel(BaseDecisionModel):
    """V1 LightGBM 元标签模型（跨平台文本模型格式 + C++ 内置精确 TreeSHAP 中文归因）。"""

    def __init__(self, manifest: ModelManifest, weight_path: Path) -> None:
        super().__init__(manifest)
        if not weight_path.is_file():
            raise FileNotFoundError(f'模型权重文件不存在: {weight_path}')
        # 使用 LightGBM 原生跨平台文本模型文件，绝不使用 pickle
        self.booster = lgb.Booster(model_file=str(weight_path))
        self.feature_names = list(manifest.feature_names) if manifest.feature_names else list(FEATURE_NAMES)
        self.prob_threshold = float(manifest.prob_threshold)

    def score_candidate(
        self,
        features: dict[str, float],
        candidate: CandidateSignal,
        *,
        external_score: float = 0.0,
    ) -> ModelScoreResult:
        vec = np.array([[float(features.get(name, 0.0)) for name in self.feature_names]], dtype=np.float64)
        base_prob = float(self.booster.predict(vec)[0])
        # V1 external_signal_weight 锁定 0.0；预留后期平滑混合接口
        w_ext = max(0.0, min(0.5, self.external_signal_weight))
        prob = max(0.0, min(1.0, (1.0 - w_ext) * base_prob + w_ext * external_score))

        # 计算精确 TreeSHAP 贡献值（最后一列为 base_value，前 len(feature_names) 列为各特征贡献）
        contribs = self.booster.predict(vec, pred_contrib=True)[0]
        ranked: list[tuple[str, float, float]] = []
        for idx, fname in enumerate(self.feature_names):
            c_val = float(contribs[idx]) if idx < len(contribs) else 0.0
            ranked.append((fname, float(features.get(fname, 0.0)), c_val))
        ranked.sort(key=lambda item: abs(item[2]), reverse=True)

        shap_top5 = [
            ShapContribution(
                feature=fname,
                feature_cn=FEATURE_NAME_CN.get(fname, fname),
                value=round(fval, 4),
                contribution=round(cval, 4),
            )
            for fname, fval, cval in ranked[:5]
        ]

        approved = prob >= self.prob_threshold
        if prob >= max(0.70, self.prob_threshold + 0.16):
            weight = 1.0
        elif prob >= self.prob_threshold + 0.07:
            weight = 0.80
        else:
            weight = 0.55

        reject = None if approved else f'LightGBM 预测胜率 {prob*100:.1f}% 低于放行阈值 {self.prob_threshold*100:.1f}%'
        return ModelScoreResult(
            approved=approved,
            win_probability=round(prob, 4),
            position_weight=weight if approved else 0.0,
            model_version=self.version,
            external_signal_weight=self.external_signal_weight,
            reject_reason=reject,
            shap_top5=shap_top5,
        )
