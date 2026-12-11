"""校验批次或合并评分，完整校验后事务入库。"""

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .panel_cluster import CALIBRATION, MANIFEST, MODEL_BATCHES
from .panel_db import NEW_SYMBOLS, SCORES_DIR, SHARDS_DIR, connect
from .validate_scores import Score, load_cluster_ids, read_jsonl


def manifest_ids(entry: dict[str, Any], expected_name: str, directory: Path) -> set[str]:
    if entry.get("file") != expected_name:
        raise ValueError(f"清单应包含 {expected_name}")
    ids = entry.get("cluster_ids")
    if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
        raise ValueError(f"{expected_name}: 清单 cluster_ids 无效")
    actual = set(ids)
    if len(actual) != len(ids) or actual != load_cluster_ids(directory / expected_name):
        raise ValueError(f"{expected_name}: 分片内容与清单不一致或包含重复 ID")
    return actual


def load_manifest(directory: Path = SHARDS_DIR) -> dict[str, dict[str, set[str]]]:
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("分片清单版本无效")
    calibration = manifest.get("calibration")
    entries = manifest.get("batches")
    if not isinstance(calibration, dict) or not isinstance(entries, list):
        raise ValueError("分片清单缺少校准集或批次")
    calibration_ids = manifest_ids(calibration, CALIBRATION, directory)
    by_symbol = Counter(item.partition("_ev_")[0] for item in calibration_ids)
    if by_symbol != {symbol.lower(): 9 for symbol in NEW_SYMBOLS}:
        raise ValueError("分片清单未按每股 9 条包含 45 条校准事件")
    expected_batches = {f"{model}_b{i}" for model, count in MODEL_BATCHES.items() for i in range(1, count + 1)}
    batches: dict[str, dict[str, set[str]]] = {model: {} for model in MODEL_BATCHES}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            raise ValueError("批次清单无效")
        name = Path(entry["file"]).stem
        model = name.partition("_")[0]
        if name not in expected_batches or entry.get("model_name") != model or name in batches[model]:
            raise ValueError(f"非法或重复的评分批次：{name}")
        ids = manifest_ids(entry, name + ".jsonl", directory)
        if len(ids) != 330 // MODEL_BATCHES[model]:
            raise ValueError(f"{name}: 清单批次数量不正确")
        batches[model][name] = ids
    if {name for bucket in batches.values() for name in bucket} != expected_batches:
        raise ValueError("分片清单缺失批次")
    exclusive: set[str] = set()
    for model, bucket in batches.items():
        ids = set().union(*bucket.values())
        if len(ids) != 330 or not calibration_ids <= ids:
            raise ValueError(f"{model}: 批次有重复事件或缺少校准 ID")
        current = ids - calibration_ids
        if exclusive & current:
            raise ValueError(f"{model}: 模型间只有校准事件可以重叠")
        exclusive.update(current)
    counts = Counter(item.partition("_ev_")[0] for item in exclusive | calibration_ids)
    if counts != {symbol.lower(): 180 for symbol in NEW_SYMBOLS}:
        raise ValueError("清单没有覆盖每只新股的 180 个事件")
    return batches


def validate_file(path: Path, model: str, expected: set[str]) -> list[Score]:
    rows: dict[str, Score] = {}
    for line, obj in read_jsonl(path):
        try:
            score = Score.model_validate(obj)
        except ValidationError as exc:
            details = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in exc.errors())
            raise ValueError(f"{path.name}:{line}: {details}") from None
        if score.model_name is not None and score.model_name != model:
            raise ValueError(f"{path.name}:{line}: model_name 应为 {model}")
        if score.cluster_id in rows:
            raise ValueError(f"{path.name}:{line}: cluster_id 重复：{score.cluster_id}")
        if score.scored_at is not None:
            try:
                stamp = datetime.fromisoformat(score.scored_at)
                if stamp.utcoffset() is None:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{path.name}:{line}: scored_at 必须为带时区的 ISO 8601 时间") from None
        rows[score.cluster_id] = score
    missing, unexpected = expected - rows.keys(), rows.keys() - expected
    if missing or unexpected:
        raise ValueError(f"{path.name}: 少 {len(missing)} 条 {sorted(missing)[:5]}，"
                         f"多 {len(unexpected)} 条 {sorted(unexpected)[:5]}")
    return list(rows.values())


def validate_batch(directory: Path, batch: str, expected: set[str]) -> list[Score]:
    preferred = directory / f"{batch}_scores.jsonl"
    alternate = directory / f"{batch}.jsonl"
    path = preferred if preferred.exists() or not alternate.exists() else alternate
    return validate_file(path, batch.partition("_")[0], expected)


def validate_model(directory: Path, model: str, expected: dict[str, set[str]]) -> list[Score]:
    merged = directory / f"{model}_scores.jsonl"
    if merged.is_file():
        return validate_file(merged, model, set().union(*expected.values()))
    return [score for name, ids in sorted(expected.items()) for score in validate_batch(directory, name, ids)]


def ingest(validated: dict[str, list[Score]]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connect() as conn:
        # 拿写锁后再确认簇覆盖，避免同时重聚类让刚校验的清单变成陈旧版本。
        conn.execute("BEGIN IMMEDIATE")
        symbols = {row["cluster_id"]: row["symbol"] for row in conn.execute("SELECT cluster_id, symbol FROM event_clusters")
                   if row["symbol"] in NEW_SYMBOLS}
        incoming = {score.cluster_id for scores in validated.values() for score in scores}
        if incoming != symbols.keys():
            raise ValueError(f"数据库与清单不匹配：库中缺少 {len(incoming - symbols.keys())} 簇，"
                             f"清单未覆盖库中 {len(symbols.keys() - incoming)} 簇")
        for model, scores in validated.items():
            for score in scores:
                fields = (score.sentiment, score.novelty, score.impact_horizon, score.category,
                          int(score.is_retrospective), score.rationale)
                stamp = score.scored_at
                if stamp is None:
                    prior = conn.execute(
                        "SELECT scored_at FROM llm_scores WHERE cluster_id=? AND model_name=? AND "
                        "sentiment=? AND novelty=? AND impact_horizon=? AND category=? AND is_retrospective=? AND rationale=?",
                        (score.cluster_id, model, *fields),
                    ).fetchone()
                    # 无原始评分时间时记真实入库时间；相同内容重跑则保留原记录。
                    stamp = prior[0] if prior and prior[0] else now
                conn.execute("INSERT OR REPLACE INTO llm_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (score.cluster_id, symbols[score.cluster_id], model, *fields, stamp))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validator = commands.add_parser("validate")
    scope = validator.add_mutually_exclusive_group()
    scope.add_argument("--model", choices=MODEL_BATCHES)
    scope.add_argument("--batch", choices=[f"{model}_b{i}" for model, count in MODEL_BATCHES.items()
                                           for i in range(1, count + 1)])
    commands.add_parser("ingest")
    args = parser.parse_args()
    try:
        manifest = load_manifest()
        if batch := getattr(args, "batch", None):
            model = batch.partition("_")[0]
            rows = validate_batch(SCORES_DIR, batch, manifest[model][batch])
            print(f"{batch}: {len(rows)} 条评分通过")
            return
        models = (args.model,) if getattr(args, "model", None) else tuple(MODEL_BATCHES)
        validated = {model: validate_model(SCORES_DIR, model, manifest[model]) for model in models}
        if args.command == "ingest":
            ingest(validated)
        for model, scores in validated.items():
            print(f"{model}: {len(scores)} 条评分{'已写入' if args.command == 'ingest' else '通过'}")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
