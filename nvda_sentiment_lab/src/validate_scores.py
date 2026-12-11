"""严格验证三个评分文件与分片、校准集的覆盖关系。"""

import argparse
import json
from pathlib import Path
from typing import Any, Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import SCORES_DIR, SHARDS_DIR

MODEL_SHARDS = {"terra": 1, "neon": 2, "sonnet": 3}
Horizon = Literal["INTRADAY", "SWING_3_15D", "STRUCTURAL"]
Category = Literal["EARNINGS_GUIDANCE", "PRODUCT_TECH", "HYPERSCALER_CAPEX", "EXPORT_REGULATION",
                   "ANALYST_RATING", "COMPETITION", "MACRO_MARKET", "INSIDER_FILING", "OTHER"]


class Score(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    cluster_id: str = Field(min_length=1)
    sentiment: float = Field(ge=-1.0, le=1.0)
    novelty: float = Field(ge=0.0, le=1.0)
    impact_horizon: Horizon
    category: Category
    is_retrospective: bool
    rationale: str = Field(min_length=1)
    model_name: str | None = None
    scored_at: str | None = None

    @field_validator("sentiment", "novelty", mode="before")
    @classmethod
    def validate_numeric(cls, value: Any) -> Any:
        # Python bool 是 int 的子类，但 JSON true 不能当作数值评分。
        if type(value) not in (int, float):
            raise ValueError("评分必须是 JSON 数值")
        return value

    @field_validator("rationale")
    @classmethod
    def validate_rationale(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("rationale 不能为空白")
        return value.strip()


def read_jsonl(path: Path) -> Iterator[tuple[int, Any]]:
    with path.open(encoding="utf-8-sig") as file:
        for line_no, line in enumerate(file, 1):
            if not line.strip():
                continue
            try:
                yield line_no, json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path.name}:{line_no}: 非法 JSON：{exc}") from None


def load_cluster_ids(path: Path) -> set[str]:
    ids: set[str] = set()
    for line_no, obj in read_jsonl(path):
        cluster_id = obj.get("cluster_id") if isinstance(obj, dict) else None
        if not isinstance(cluster_id, str) or not cluster_id or cluster_id in ids:
            raise ValueError(f"{path.name}:{line_no}: cluster_id 无效或重复")
        ids.add(cluster_id)
    if not ids:
        raise ValueError(f"{path.name}: 缺少任何事件")
    return ids


def validate_model(model: str, scores_dir: Path = SCORES_DIR,
                   shards_dir: Path = SHARDS_DIR) -> list[Score]:
    path = scores_dir / f"{model}_scores.jsonl"
    expected = load_cluster_ids(shards_dir / f"shard_{MODEL_SHARDS[model]}.jsonl") | load_cluster_ids(
        shards_dir / "calibration_50.jsonl")
    scores: dict[str, Score] = {}
    for line_no, obj in read_jsonl(path):
        try:
            score = Score.model_validate(obj)
        except ValidationError as exc:
            detail = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in exc.errors())
            raise ValueError(f"{path.name}:{line_no}: {detail}") from None
        if score.model_name is not None and score.model_name != model:
            raise ValueError(f"{path.name}:{line_no}: model_name 需为 {model}")
        if score.cluster_id in scores:
            raise ValueError(f"{path.name}:{line_no}: cluster_id 重复：{score.cluster_id}")
        scores[score.cluster_id] = score
    missing = expected - scores.keys()
    unexpected = scores.keys() - expected
    if missing or unexpected:
        raise ValueError(f"{path.name}: 缺少 {len(missing)} 条 {sorted(missing)[:5]}；"
                         f"多余 {len(unexpected)} 条 {sorted(unexpected)[:5]}")
    return list(scores.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODEL_SHARDS, help="不指定时检查全部模型")
    args = parser.parse_args()
    for model in (args.model,) if args.model else MODEL_SHARDS:
        try:
            scores = validate_model(model)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
        print(f"{model}: {len(scores)} 条评分通过")


if __name__ == "__main__":
    main()
