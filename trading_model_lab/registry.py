"""跨 Worktree 模型归档注册中心（自动内置纯白盒基线 + 加载共享归档 LightGBM 版本）。"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .config import (
    ALL_TRACKED_SYMBOLS,
    get_repo_manifests_dir,
    get_shared_manifests_dir,
    get_weights_dir,
    resolve_weight_path,
)
from .features import FEATURE_NAMES
from .models import BaseDecisionModel, LightGBMMetaModel, RuleOnlyBaselineModel
from .schemas import ModelManifest
from .strategies import (
    ALL_STRATEGY_IDS,
    CORE_STRATEGY_IDS,
    EXIT_PROFILE_LIGHTWEIGHT_3P,
    EXIT_PROFILE_V2,
    LIGHTWEIGHT_STRATEGY_IDS,
)


def builtin_rule_manifest() -> ModelManifest:
    """内置 V0 纯白盒先验规则基线模型元数据（无需任何权重文件）。"""
    return ModelManifest(
        version='v0.0.0-rule-baseline',
        name='V0 纯白盒先验规则基线',
        model_type='rule_only',
        description='不依赖机器学习，纯粹基于 S1~S5 五要素白盒先验策略与宏观门控评分运行，用于与 ML 模型同台对比验证真实增益。',
        execution_interval='15m',
        symbols=list(ALL_TRACKED_SYMBOLS),
        feature_names=FEATURE_NAMES[:28],
        enabled_strategies=list(ALL_STRATEGY_IDS),
        prob_threshold=0.58,
        external_signal_weight=0.0,
        train_window='纯确定性先验规则（免训练）',
        git_commit='builtin',
        weight_filename=None,
        params={'min_rule_score': 58.0, 'max_single_weight': 0.25, 'max_sector_weight': 0.50},
        eval_summary={'mode': 'rule_only_baseline', 'explainable': '100% 五要素白盒规则'},
        created_at=datetime(2026, 12, 17, 0, 0, tzinfo=UTC),
    )


def builtin_rule_v2_manifest() -> ModelManifest:
    return builtin_rule_manifest().model_copy(update={
        'version': 'v0.0.2-rule-v2',
        'name': 'V2 纯白盒宽止损基线',
        'description': '独立于机器学习的 S1～S5 对照，退出配置与 V2 元标签模型一致。',
        'feature_names': list(FEATURE_NAMES),
        'exit_profile': EXIT_PROFILE_V2.to_manifest_dict(),
    })


def builtin_rule_lightweight_3p_manifest() -> ModelManifest:
    """内置方案 2+ 轻量级纯白盒基线（S6 BOLL+RSI 方案B + S7 日线平台突破 + 三参数追踪止损）。"""
    return builtin_rule_manifest().model_copy(update={
        'version': 'v0.0.5-rule-lightweight-3p',
        'name': '轻量规则 2+ 纯白盒基线（3%/6%/70%）',
        'description': '基于 S6（1h BOLL+RSI 方案B抄底）与 S7（日线平台整理突破），采用 3%/6%/70% 三参数追踪止损。',
        'execution_interval': '1h',
        'enabled_strategies': list(LIGHTWEIGHT_STRATEGY_IDS),
        'feature_names': list(FEATURE_NAMES),
        'exit_profile': EXIT_PROFILE_LIGHTWEIGHT_3P.to_manifest_dict(),
        'prob_threshold': 0.55,
        'params': {'min_rule_score': 55.0, 'max_single_weight': 0.25, 'max_sector_weight': 0.50},
        'eval_summary': {'mode': 'rule_only_lightweight_3p', 'explainable': '100% 五要素白盒规则'},
        'created_at': datetime(2026, 12, 21, 0, 0, tzinfo=UTC),
    })


class ModelRegistry:
    """统一管理模型元数据检索与权重加载（同时扫描代码仓与本地共享归档区）。"""

    def __init__(
        self,
        *,
        repo_manifests_dir: Path | None = None,
        shared_manifests_dir: Path | None = None,
        weights_dir: Path | None = None,
    ) -> None:
        self.repo_manifests_dir = repo_manifests_dir or get_repo_manifests_dir()
        self.shared_manifests_dir = shared_manifests_dir or get_shared_manifests_dir()
        self.weights_dir = weights_dir or get_weights_dir()

    def _scan_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        for root in (self.shared_manifests_dir, self.repo_manifests_dir):
            if root.is_dir():
                dirs.append(root)
        # 单仓整合后直接使用当前仓库根目录的 model_manifests（兼容独立运行）
        repo_root_manifests = Path(__file__).resolve().parents[1] / 'model_manifests'
        if repo_root_manifests.is_dir() and repo_root_manifests not in dirs:
            dirs.append(repo_root_manifests)
        return dirs

    def list_manifests(self) -> list[ModelManifest]:
        found: dict[str, ModelManifest] = {
            'v0.0.0-rule-baseline': builtin_rule_manifest(),
            'v0.0.2-rule-v2': builtin_rule_v2_manifest(),
            'v0.0.3-rule-core-v2': builtin_rule_v2_manifest().model_copy(update={
                'version': 'v0.0.3-rule-core-v2',
                'name': 'V2 精简策略纯白盒基线',
                'description': '仅启用 S1/S4/S5，退出配置与精简版 V2 元标签模型一致。',
                'enabled_strategies': list(CORE_STRATEGY_IDS),
            }),
            'v0.0.4-rule-s5-v2': builtin_rule_v2_manifest().model_copy(update={
                'version': 'v0.0.4-rule-s5-v2',
                'name': 'V2 S5 唐奇安纯白盒基线',
                'description': '只启用 S5 并沿用 V2 退出规则，用于对照 S5 元标签模型。',
                'enabled_strategies': ['S5_DONCHIAN_MOMENTUM'],
            }),
            'v0.0.5-rule-lightweight-3p': builtin_rule_lightweight_3p_manifest(),
        }
        for root in self._scan_dirs():
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                mf_file = child / 'manifest.json'
                if not mf_file.is_file():
                    continue
                try:
                    manifest = ModelManifest.model_validate_json(mf_file.read_text(encoding='utf-8'))
                    params_file = child / 'params.json'
                    eval_file = child / 'eval_summary.json'
                    if params_file.is_file() and not manifest.params:
                        manifest.params = json.loads(params_file.read_text(encoding='utf-8'))
                    if eval_file.is_file() and not manifest.eval_summary:
                        manifest.eval_summary = json.loads(eval_file.read_text(encoding='utf-8'))
                    found[manifest.version] = manifest
                except (OSError, ValueError):
                    continue
        return sorted(found.values(), key=lambda m: m.created_at, reverse=True)

    def get_manifest(self, version: str) -> ModelManifest | None:
        for item in self.list_manifests():
            if item.version == version:
                return item
        return None

    def save_manifest_bundle(self, manifest: ModelManifest) -> list[Path]:
        """将轻量元数据双写至代码仓 model_manifests/ 与共享区 manifests/。"""
        saved: list[Path] = []
        for root in (self.repo_manifests_dir, self.shared_manifests_dir):
            target_dir = root / manifest.version
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / 'manifest.json').write_text(
                manifest.model_dump_json(indent=2),
                encoding='utf-8',
            )
            (target_dir / 'params.json').write_text(
                json.dumps(manifest.params, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            (target_dir / 'eval_summary.json').write_text(
                json.dumps(manifest.eval_summary, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )
            saved.append(target_dir)
        return saved

    def load_model(self, version: str) -> BaseDecisionModel:
        manifest = self.get_manifest(version)
        if manifest is None:
            raise KeyError(f'未找到模型版本: {version}')
        if manifest.model_type == 'rule_only':
            return RuleOnlyBaselineModel(manifest)
        if manifest.model_type == 'lightgbm_meta':
            weight_name = manifest.weight_filename or 'model.txt'
            weight_path = resolve_weight_path(
                manifest.version,
                weight_name,
                weights_dir=self.weights_dir,
                repo_manifests_dir=self.repo_manifests_dir,
            )
            return LightGBMMetaModel(manifest, weight_path)
        raise NotImplementedError(f'当前 V1 暂不支持的模型类型: {manifest.model_type}')
