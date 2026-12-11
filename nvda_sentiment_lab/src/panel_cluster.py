"""按股票聚类、分层抽样并导出模型评分分片。"""

import json
import re
from collections import defaultdict, deque
from datetime import date
from hashlib import sha256
from itertools import islice
from math import log2
from pathlib import Path
from typing import Any

from .cluster_events import AUTHORITY, Cluster, News, cluster_bucket, map_session, round_robin
from .panel_db import NEW_SYMBOLS, SHARDS_DIR, connect
from .panel_fetch import MAJOR_FORMS

TARGET_COUNT = 180
FORM4_CAP = 12
MODEL_BATCHES = {"terra": 5, "neon": 2, "sonnet": 2}
CALIBRATION = "panel_calibration_45.jsonl"
MANIFEST = "shard_manifest.json"
COMPANY = {
    "AMD": r"\b(?:AMD|Advanced Micro Devices)\b",
    "AVGO": r"\b(?:AVGO|Broadcom)\b",
    "TSM": r"\b(?:TSM|TSMC|Taiwan Semiconductor(?: Manufacturing)?)\b",
    "MRVL": r"\b(?:MRVL|Marvell(?: Technology)?)\b",
    "SMCI": r"\b(?:SMCI|Super\s?Micro(?: Computer)?)\b",
}
CATALYSTS = {
    "EARNINGS_GUIDANCE": r"\b(?:earnings|guidance|revenue|margins?|outlook)\b",
    "EXPORT_REGULATION": r"\b(?:export\w*|China|tariffs?|bans?|restrictions?)\b",
    "HYPERSCALER_CAPEX": r"\b(?:capex|hyperscalers?|data.centers?|capital expenditure)\b",
    "ANALYST_RATING": r"\b(?:analysts?|upgrades?|downgrades?|price targets?|ratings?)\b",
    "PRODUCT_TECH": r"\b(?:AI|products?|chips?|foundr(?:y|ies)|partnerships?|launch(?:es)?)\b",
    "COMPETITION": r"\b(?:competition|competitors?|market share)\b",
    "MACRO_MARKET": r"\b(?:macro\w*|inflation|treasury|fed|indices)\b",
}
NOISE = re.compile(r"active stocks|stocks on the move|most traded|why are these stocks|"
                   r"(?:conference call|earnings call).*(?:reminder|invitation|transcript)|"
                   r"(?:reminder|invitation).*(?:conference call|earnings call)", re.I)
INSIDER = re.compile(r"\b(?:open.market|purchase|buys?|sales?|sells?|chief|officer|director)\b", re.I)


def filing_form(item: Cluster) -> str | None:
    summary = item.rep.summary
    return summary[5:].split(";", 1)[0] if item.rep.source_tier == "L1_SEC" and summary.startswith("form=") else None


def category(item: Cluster) -> str:
    form = filing_form(item)
    if form in {"10-K", "10-Q"}:
        return "EARNINGS_GUIDANCE"
    if form is not None:
        return "INSIDER_FILING"
    # 标题优先，避免通用摘要中提到 revenue 等词，把产品或监管事件都归入财报。
    return next((label for text in (item.rep.headline, item.rep.summary)
                 for label, pattern in CATALYSTS.items() if re.search(pattern, text, re.I)), "OTHER")


def cluster_id(symbol: str, item: Cluster) -> str:
    # 仅基于稳定成员 ID；成员集合变化不能继续套用原评分。
    digest = sha256(json.dumps(sorted(member.id for member in item.members)).encode()).hexdigest()
    return f"{symbol.lower()}_ev_{digest[:20]}"


def value_key(symbol: str, item: Cluster) -> tuple[float, str]:
    headline, summary = item.rep.headline, item.rep.summary
    text = f"{headline} {summary}"
    mentions_title = bool(re.search(COMPANY[symbol], headline, re.I))
    mentions_body = bool(re.search(COMPANY[symbol], summary, re.I))
    catalysts = sum(bool(re.search(pattern, text, re.I)) for pattern in CATALYSTS.values())
    authority = any(AUTHORITY.search(member.source_name) for member in item.members)
    score = 2.4 * mentions_title + 1.0 * mentions_body + 0.8 * min(catalysts, 4)
    score += min(2.4, log2(len(item.members))) + 1.3 * authority
    if NOISE.search(headline) or ("conference call" in text.casefold() and not (mentions_title or mentions_body)):
        score -= 4.0
    if not (mentions_title or mentions_body):
        score -= 1.5
    return score, cluster_id(symbol, item)


def event_order(item: Cluster) -> tuple[int, str]:
    return item.members[-1].published_ts_utc, item.cluster_id


def select_clusters(symbol: str, candidates: list[Cluster], sessions: list[date]) -> list[Cluster]:
    required = [item for item in candidates if filing_form(item) in MAJOR_FORMS]
    forms4 = sorted((item for item in candidates if filing_form(item) == "4"), reverse=True,
                    key=lambda item: (bool(INSIDER.search(f"{item.rep.headline} {item.rep.summary}")), *event_order(item)))
    # SEC submissions 不包含可验证的交易代码，因此保守使用每股最多 12 条的分支。
    media = [item for item in candidates if item.rep.source_tier == "L2_FINNHUB"]
    by_week: dict[tuple[int, int], list[Cluster]] = defaultdict(list)
    for item in (*media, *forms4[:FORM4_CAP]):
        by_week[item.session.isocalendar()[:2]].append(item)
    covered = {item.session.isocalendar()[:2] for item in required}
    chosen = list(required)
    buckets = {week: deque(sorted(group, key=lambda item: value_key(symbol, item), reverse=True))
               for week, group in sorted(by_week.items())}
    for week, bucket in buckets.items():
        if week not in covered:
            chosen.append(bucket.popleft())
    if len(chosen) > TARGET_COUNT:
        raise ValueError(f"{symbol} 必留申报 {len(required)} 加周覆盖需 {len(chosen)} 条，超出 {TARGET_COUNT}")
    # 先覆盖交易周，再按周轮转消费每周的高价值队列，避免财报密集周吃掉配额。
    chosen.extend(islice(round_robin(buckets.values()), TARGET_COUNT - len(chosen)))
    if len(chosen) != TARGET_COUNT:
        raise ValueError(f"{symbol} 有效候选不足，取得 {len(chosen)}/{TARGET_COUNT} 簇")
    weeks = {day.isocalendar()[:2] for day in sessions}
    absent = sorted(weeks - {item.session.isocalendar()[:2] for item in chosen})
    if absent:
        raise ValueError(f"{symbol} 有 {len(absent)} 个交易周未覆盖：{absent}")
    print(f"{symbol} selected={len(chosen)} major={len(required)} form4={sum(filing_form(c) == '4' for c in chosen)} "
          f"weeks={len(weeks)}/{len(weeks)}", flush=True)
    return sorted(chosen, key=event_order)


def load_clusters(symbol: str) -> list[Cluster]:
    with connect() as conn:
        sessions = [date.fromisoformat(row[0]) for row in conn.execute(
            "SELECT trade_date FROM prices WHERE symbol=? ORDER BY trade_date", (symbol,))]
        rows = [News(*row) for row in conn.execute(
            "SELECT id, source_tier, source_name, published_ts_utc, published_et, headline, summary, dedup_hash "
            "FROM raw_news WHERE symbol=? ORDER BY published_ts_utc, id", (symbol,))]
        baseline = {date.fromisoformat(row[0]) for row in conn.execute("SELECT trade_date FROM prices WHERE symbol='NVDA'")}
    if not sessions or not rows:
        raise ValueError(f"{symbol} 缺少日线或原始新闻；先完成 panel_db 和 panel_fetch")
    if set(sessions) != baseline:
        raise ValueError(f"{symbol} 日线交易日与 NVDA 不一致：少 {sorted(baseline - set(sessions))}，"
                         f"多 {sorted(set(sessions) - baseline)}")
    by_bucket: dict[tuple[date, str], list[News]] = defaultdict(list)
    for row in rows:
        if (key := map_session(row.published_ts_utc, sessions)) is not None:
            by_bucket[key].append(row)
    # 没有下一交易日日线的尾端新闻留在 raw_news，不赋予未知交易日。
    candidates = [item for (day, bucket), news in by_bucket.items() for item in cluster_bucket(day, bucket, news)]
    skipped = len(rows) - sum(len(news) for news in by_bucket.values())
    print(f"{symbol} raw={len(rows)} no_next_session={skipped} candidates={len(candidates)}", flush=True)
    return select_clusters(symbol, candidates, sessions)


def choose_calibration(symbol: str, items: list[Cluster]) -> list[Cluster]:
    strata: dict[str, list[Cluster]] = defaultdict(list)
    for item in items:
        strata[category(item)].append(item)
    buckets = [sorted(group, key=lambda item: value_key(symbol, item), reverse=True)
               for _, group in sorted(strata.items())]
    return list(islice(round_robin(buckets), 9))


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    tmp.replace(path)


def export_shards(clusters: dict[str, list[Cluster]], directory: Path = SHARDS_DIR) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    calibration: list[dict[str, Any]] = []
    exclusive: dict[str, list[dict[str, Any]]] = {model: [] for model in MODEL_BATCHES}
    for symbol, items in clusters.items():
        selected = choose_calibration(symbol, items)
        calibration_ids = {cluster_id(symbol, item) for item in selected}
        calibration.extend({**item.json_row(), "cluster_id": cluster_id(symbol, item), "symbol": symbol} for item in selected)
        remaining = [item for item in items if cluster_id(symbol, item) not in calibration_ids]
        # 171 非校准簇分为每模型每股 57 条；每模型随后加入每股全部 9 条校准簇。
        for index, model in enumerate(MODEL_BATCHES):
            exclusive[model].extend({**item.json_row(), "cluster_id": cluster_id(symbol, item), "symbol": symbol}
                                    for item in remaining[index::len(MODEL_BATCHES)])

    def write_rows(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        atomic_write(directory / name, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        return {"file": name, "cluster_ids": [row["cluster_id"] for row in rows]}

    order = lambda row: (row["published_et"], row["symbol"], row["cluster_id"])
    calibration.sort(key=order)
    manifest: dict[str, Any] = {"version": 1, "calibration": write_rows(CALIBRATION, calibration), "batches": []}
    for model, count in MODEL_BATCHES.items():
        rows = sorted(exclusive[model] + calibration, key=order)
        for i in range(count):
            name = f"{model}_b{i + 1}.jsonl"
            batch = write_rows(name, rows[i::count])
            manifest["batches"].append({"model_name": model, **batch})
            print(f"{name}: {len(batch['cluster_ids'])}", flush=True)
    # 清单最后发布，下游校验器可识别分片集是否完整。
    atomic_write(directory / MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"{CALIBRATION}: {len(calibration)}", flush=True)
    return manifest


def main() -> None:
    result = {symbol: load_clusters(symbol) for symbol in NEW_SYMBOLS}
    with connect() as conn:
        for symbol, clusters in result.items():
            new_ids = {cluster_id(symbol, item) for item in clusters}
            live_ids = {row[0] for row in conn.execute("SELECT DISTINCT cluster_id FROM llm_scores WHERE symbol=?", (symbol,))}
            if not live_ids <= new_ids:
                raise ValueError(f"{symbol} 重聚类将使 {len(live_ids - new_ids)} 条已评分事件失配；停止覆盖")
            conn.execute("DELETE FROM event_clusters WHERE symbol=?", (symbol,))
            rows = ((cluster_id(symbol, item), symbol, *item.db_row()[1:]) for item in clusters)
            conn.executemany("INSERT INTO event_clusters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    export_shards(result)


if __name__ == "__main__":
    main()
