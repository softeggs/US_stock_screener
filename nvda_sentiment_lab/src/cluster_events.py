"""按真实交易日和信息可用时段聚类并导出打分分片。"""

import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from hashlib import sha256
from itertools import cycle
from pathlib import Path
from typing import Iterable, Iterator

from sklearn.feature_extraction.text import TfidfVectorizer

from .config import ET, SHARDS_DIR
from .db import connect

MIN_SIMILARITY = 0.42
WINDOW_SECONDS = 24 * 60 * 60
TARGET_COUNT = 540
PRIMARY_SEC = re.compile(r"^form=(8-K|10-K|10-Q);")
IMPORTANT_INSIDER = re.compile(r"open.market|beneficial ownership|director|chief|officer|purchase|sale", re.I)
AUTHORITY = re.compile(r"Reuters|Bloomberg|Associated Press|Financial Times|Wall Street Journal|CNBC|Barron", re.I)
KEYWORDS = (
    ("EARNINGS", re.compile(r"earnings|guidance|revenue|margin", re.I)),
    ("TECH", re.compile(r"blackwell|rubin|gpu|chip|product|launch", re.I)),
    ("EXPORT", re.compile(r"export|china|tariff|restrict|ban", re.I)),
    ("CAPEX", re.compile(r"capex|hyperscaler|data.center|cloud", re.I)),
    ("ANALYST", re.compile(r"analyst|rating|upgrade|downgrade|price target", re.I)),
    ("INSIDER", re.compile(r"form 4|insider|filing", re.I)),
)


@dataclass(frozen=True)
class News:
    id: str
    source_tier: str
    source_name: str
    published_ts_utc: int
    published_et: str
    headline: str
    summary: str
    dedup_hash: str


def map_session(timestamp: int, sessions: list[date]) -> tuple[date, str] | None:
    local = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ET)
    day = local.date()
    i = bisect_left(sessions, day)
    if i < len(sessions) and sessions[i] == day:
        if local.time() < time(9, 30):
            return day, "PRE_MARKET"
        if local.time() < time(16):
            return day, "INTRADAY"
        i = bisect_right(sessions, day)
    # 没有真实下一交易日日线时，不猜测周末/假日归属，也不纳入评分。
    return (sessions[i], "AFTER_HOURS") if i < len(sessions) else None


@dataclass(frozen=True)
class Cluster:
    session: date
    bucket: str
    members: tuple[News, ...]

    @property
    def rep(self) -> News:
        # 成员按时间排序，同权威来源保留最早的一条，避免代表标题被重复转载覆盖。
        return max(self.members, key=lambda item: (item.source_tier == "L1_SEC", bool(AUTHORITY.search(item.source_name))))

    @property
    def required(self) -> bool:
        return self.rep.source_tier == "L1_SEC" and bool(
            PRIMARY_SEC.search(self.rep.summary) or
            (self.rep.summary.startswith("form=4;") and IMPORTANT_INSIDER.search(self.rep.headline))
        )

    @property
    def rank(self) -> tuple[bool, int, bool, str]:
        return (self.rep.source_tier == "L1_SEC", len(self.members),
                any(AUTHORITY.search(item.source_name) for item in self.members), self.cluster_id)

    @property
    def cluster_id(self) -> str:
        # 将成员集合加入 ID，不让旧评分无声地匹配成员已变化的簇。
        digest = sha256(json.dumps(sorted(member.id for member in self.members)).encode()).hexdigest()
        return f"ev_{digest[:24]}"

    @property
    def sources(self) -> list[str]:
        return sorted({item.source_name for item in self.members})

    def json_row(self) -> dict[str, str | int | list[str]]:
        return {"cluster_id": self.cluster_id, "published_et": self.members[-1].published_et,
                "source_tier": self.rep.source_tier, "buzz_count": len(self.members),
                "source_list": self.sources, "headline": self.rep.headline, "summary": self.rep.summary[:240]}

    def db_row(self) -> tuple[str | int, ...]:
        return (self.cluster_id, self.session.isoformat(), self.bucket, self.rep.source_tier,
                self.members[-1].published_ts_utc, self.members[-1].published_et, len(self.members),
                self.rep.headline, self.rep.summary, json.dumps(self.sources, ensure_ascii=False),
                json.dumps([item.id for item in self.members]))


def cluster_bucket(session: date, bucket: str, items: list[News]) -> list[Cluster]:
    # SEC 法定申报不能因模板标题相似而互相合并；其余仅对同一可用时段内的媒体文本拟合 IDF。
    filings = [Cluster(session, bucket, (item,)) for item in items if item.source_tier == "L1_SEC"]
    media = [item for item in items if item.source_tier != "L1_SEC"]
    if len(media) < 2:
        return filings + [Cluster(session, bucket, (item,)) for item in media]
    corpus = [f"{item.headline} {item.headline} {item.summary[:400]}" for item in media]
    try:
        vectors = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), norm="l2").fit_transform(corpus).tocsr()
    except ValueError as exc:
        if "empty vocabulary" not in str(exc):
            raise
        vectors = None
    groups: list[list[News]] = []
    memberships: list[int] = []
    left = 0
    for i, item in enumerate(media):
        while left < i and item.published_ts_utc - media[left].published_ts_utc > WINDOW_SECONDS:
            left += 1
        similarities: dict[int, float] = {}
        if vectors is not None and left < i:
            product = (vectors[left:i] @ vectors[i].T).tocoo()
            similarities = dict(zip(product.row.tolist(), product.data.tolist(), strict=True))
        best: tuple[float, int] | None = None
        for j in range(left, i):
            group_index = memberships[j]
            # 保持整个簇在 24 小时内，防止链式相似把连续数日的报道连在一起。
            if item.published_ts_utc - groups[group_index][0].published_ts_utc > WINDOW_SECONDS:
                continue
            score = 1.0 if item.dedup_hash and item.dedup_hash == media[j].dedup_hash else similarities.get(j - left, 0.0)
            if score >= MIN_SIMILARITY and (best is None or score > best[0]):
                best = (score, group_index)
        if best is None:
            memberships.append(len(groups))
            groups.append([item])
        else:
            memberships.append(best[1])
            groups[best[1]].append(item)
    return filings + [Cluster(session, bucket, tuple(group)) for group in groups]


def round_robin(buckets: Iterable[Iterable[Cluster]]) -> Iterator[Cluster]:
    active = deque(iter(bucket) for bucket in buckets)
    while active:
        bucket = active.popleft()
        if (item := next(bucket, None)) is not None:
            active.append(bucket)
            yield item


def choose_clusters(clusters: list[Cluster]) -> list[Cluster]:
    by_week: dict[tuple[int, int], list[Cluster]] = defaultdict(list)
    required = [item for item in clusters if item.required]
    if len(required) > 600:
        raise ValueError(f"必选 SEC 簇达 {len(required)} 条，超出最大样本 600")
    logged_weeks = {item.session.isocalendar()[:2] for item in required}
    for item in clusters:
        if not item.required:
            by_week[item.session.isocalendar()[:2]].append(item)
    capacity = max(TARGET_COUNT, len(required) + len(set(by_week) - logged_weeks))
    if capacity > 600:
        raise ValueError("必选 SEC 簇与交易周覆盖要求共同超过 600 条")
    choices = required[:]
    buckets = {week: deque(sorted(items, key=lambda item: item.rank, reverse=True))
               for week, items in sorted(by_week.items())}
    for week, bucket in buckets.items():
        if week not in logged_weeks:
            choices.append(bucket.popleft())
    for item in round_robin(buckets.values()):
        if len(choices) == capacity:
            break
        choices.append(item)
    if len(choices) < 450:
        raise ValueError(f"仅有 {len(choices)} 条可聚类事件，不足 450 条；不导出不完整样本")
    return sorted(choices, key=lambda item: (item.members[-1].published_ts_utc, item.cluster_id))


def choose_calibration(clusters: list[Cluster]) -> list[Cluster]:
    strata: dict[int, dict[tuple[str, str], list[Cluster]]] = defaultdict(lambda: defaultdict(list))
    for item in clusters:
        text = f"{item.rep.headline} {item.rep.summary}"
        keyword = next((name for name, pattern in KEYWORDS if pattern.search(text)), "OTHER")
        month = item.session.year * 12 + item.session.month
        strata[month][item.rep.source_tier, keyword].append(item)
    monthly = [round_robin(sorted(group, key=lambda item: item.rank, reverse=True)
                           for _, group in sorted(parts.items())) for _, parts in sorted(strata.items())]
    result: list[Cluster] = []
    for item in round_robin(monthly):
        result.append(item)
        if len(result) == 50:
            break
    return sorted(result, key=lambda item: (item.members[-1].published_ts_utc, item.cluster_id))


def write_jsonl(path: Path, rows: Iterable[Cluster]) -> None:
    target = path.with_suffix(".jsonl.tmp")
    with target.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row.json_row(), ensure_ascii=False) + "\n")
    target.replace(path)


def main() -> None:
    with connect() as conn:
        sessions = [date.fromisoformat(row[0]) for row in conn.execute(
            "SELECT trade_date FROM prices WHERE symbol='NVDA' ORDER BY trade_date")]
        if not sessions:
            raise ValueError("没有 NVDA 交易日历，请先运行 fetch_prices")
        news = [News(*row) for row in conn.execute(
            "SELECT id, source_tier, source_name, published_ts_utc, published_et, headline, summary, dedup_hash "
            "FROM raw_news ORDER BY published_ts_utc, id")]
    by_bucket: dict[tuple[date, str], list[News]] = defaultdict(list)
    for item in news:
        if (session := map_session(item.published_ts_utc, sessions)) is not None:
            by_bucket[session].append(item)
    candidates = [item for (day, bucket), group in by_bucket.items() for item in cluster_bucket(day, bucket, group)]
    clusters = choose_clusters(candidates)
    shards: list[list[Cluster]] = [[], [], []]
    for shard, item in zip(cycle(shards), clusters):
        shard.append(item)
    calibration = choose_calibration(clusters)
    SHARDS_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute("DELETE FROM event_clusters")
        conn.executemany("INSERT INTO event_clusters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         [item.db_row() for item in clusters])
        for index, shard in enumerate(shards, 1):
            write_jsonl(SHARDS_DIR / f"shard_{index}.jsonl", shard)
        write_jsonl(SHARDS_DIR / "calibration_50.jsonl", calibration)
    skipped = len(news) - sum(len(group) for group in by_bucket.values())
    print(f"raw={len(news)}, no_next_session={skipped}, candidates={len(candidates)}, selected={len(clusters)}, "
          f"shards={[len(shard) for shard in shards]}, calibration={len(calibration)}")


if __name__ == "__main__":
    main()
