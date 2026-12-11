"""研究区间、凭证与共享 HTTP 客户端。"""

import os
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from curl_cffi import CurlECode, requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "nvda_research.db"
SHARDS_DIR = DATA_DIR / "shards"
SCORES_DIR = DATA_DIR / "scores"
START_DATE = date(2025, 12, 7)
END_DATE = date(2026, 12, 7)
ET = ZoneInfo("America/New_York")
load_dotenv(ROOT / ".env")


def published_et(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ET).isoformat()


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"缺少环境变量 {name}")
    return value


TRANSIENT_CURL_ERRORS = {
    CurlECode.COULDNT_CONNECT, CurlECode.OPERATION_TIMEDOUT, CurlECode.SSL_CONNECT_ERROR,
    CurlECode.GOT_NOTHING, CurlECode.SEND_ERROR, CurlECode.RECV_ERROR,
}


class JsonClient:
    def __init__(self, min_interval: float = 0.0) -> None:
        self.proxy = required_env("PROXY_URL")
        self.session = self._new_session()
        self.min_interval = min_interval
        self.last_request = float("-inf")

    def _new_session(self) -> requests.Session:
        return requests.Session(impersonate="chrome", proxies={"http": self.proxy, "https": self.proxy})

    def get(self, url: str, **kwargs: Any) -> Any:
        for attempt in range(6):
            # 按请求起点计时，切片与重试都共享同一频控，避免触发供应商限速。
            time.sleep(max(0.0, self.last_request + self.min_interval - time.monotonic()))
            self.last_request = time.monotonic()
            try:
                response = self.session.get(url, timeout=35, **kwargs)
            except requests.RequestsError as exc:
                # 握手中断或超时可能暂时发生；新会话避免复用已损坏的连接池，不更换代理或跳过证书验证。
                if exc.code in TRANSIENT_CURL_ERRORS and attempt < 5:
                    self.session.close()
                    time.sleep(2.0 ** attempt)
                    self.session = self._new_session()
                    continue
                # 不输出请求头和代理凭证，也不重试证书校验失败或代理拒绝等永久错误。
                raise RuntimeError(f"请求失败：{url} ({type(exc).__name__}, curl={exc.code})") from None
            if response.headers.get("cf-mitigated", "").lower() == "challenge":
                raise RuntimeError(f"供应商返回访问验证，停止请求：{url}")
            if response.status_code == 429 and attempt < 5:
                if response.headers.get("Content-Type", "").lower().startswith("text/html"):
                    raise RuntimeError(f"收到 HTML 限制页面，停止请求：{url}")
                retry_after = response.headers.get("Retry-After", "")
                time.sleep(max(2.0 ** attempt, float(retry_after) if retry_after.isdecimal() else 0))
                continue
            if not response.ok:
                raise RuntimeError(f"HTTP {response.status_code}：{url}")
            try:
                return response.json()
            except ValueError:
                raise RuntimeError(f"供应商未返回 JSON，停止请求：{url}") from None
        raise RuntimeError(f"重试用尽：{url}")
