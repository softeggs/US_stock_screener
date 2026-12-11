"""以单个事务写入覆盖完整且格式合法的评分。"""

import argparse
from datetime import datetime, timezone

from .db import connect
from .validate_scores import MODEL_SHARDS, validate_model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=MODEL_SHARDS, help="不指定时校验并写入全部模型")
    args = parser.parse_args()
    models = (args.model,) if args.model else tuple(MODEL_SHARDS)
    try:
        # 先完成全部文件校验，再开启写事务，避免个别失败后残留半套评分。
        validated = {model: validate_model(model) for model in models}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with connect() as conn:
            existing = {row[0] for row in conn.execute("SELECT cluster_id FROM event_clusters")}
            for model, scores in validated.items():
                unknown = {score.cluster_id for score in scores} - existing
                if unknown:
                    raise ValueError(f"{model} 的 {len(unknown)} 条评分无法匹配 SQLite 事件簇")
                conn.execute("DELETE FROM llm_scores WHERE model_name=?", (model,))
                conn.executemany("INSERT INTO llm_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 [(s.cluster_id, model, s.sentiment, s.novelty, s.impact_horizon,
                                   s.category, int(s.is_retrospective), s.rationale, s.scored_at or now) for s in scores])
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    for model, scores in validated.items():
        print(f"{model}: {len(scores)} 条评分已写入")


if __name__ == "__main__":
    main()
