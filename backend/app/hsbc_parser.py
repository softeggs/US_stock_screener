"""香港汇丰（HSBC One）网页版美股持仓表格文本解析器。"""

from __future__ import annotations

import re

from .schemas import PositionParseCandidate, PositionParseResponse

# 常见的非股票代码英文词，避免全选网页时把表头或公司后缀误判为代码。
NON_SYMBOL_WORDS = frozenset({
    'USD', 'HKD', 'CNY', 'RMB', 'US', 'HK', 'BUY', 'SELL', 'LIMIT', 'MARKET',
    'HSBC', 'ONE', 'CORP', 'CORPORATION', 'INC', 'LTD', 'LIMITED', 'HOLDINGS',
    'GROUP', 'CLASS', 'ETF', 'ADR', 'PLC', 'CO', 'NV', 'SA', 'AG', 'TOTAL',
    'STOCK', 'PRICE', 'QTY', 'QUANTITY', 'VALUE', 'PNL', 'STATUS', 'OPEN',
    'PENDING', 'EXECUTED', 'FAILED', 'CANCELLED', 'ACTION', 'TYPE', 'DATE',
})

# 股票代码行：行首为 1~6 位美股代码（可带 .B / -A 等），后面可跟 Tab、空格或换行。
SYMBOL_LINE_RE = re.compile(r'^\s*([A-Z]{1,5}(?:[.\-][A-Z])?)(?:\s*\(US\))?(?:\s+|$)')
# 数量 (可交易) 形态，例如 "4 (2)" 或跨行 "4\n(2)"。
QTY_PAIR_RE = re.compile(r'(?<![\d.,+-])(\d+(?:,\d{3})*(?:\.\d+)?)\s*\(\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*\)')
# 市值：带币种前缀（美元 / USD），如 "美元 373.000" 或 "美元\n373.000"。
CURRENCY_VALUE_RE = re.compile(r'(?:美元|美金|USD|US\$)\s*([0-9,]+(?:\.\d+)?)', re.IGNORECASE)
# 带正负号的金额（非百分比），支持符号与数字之间存在空格，如 "+ 14.760"、"-73.930"。
SIGNED_MONEY_RE = re.compile(r'([+-])\s*(\d+(?:,\d{3})*(?:\.\d+)?)(?!\s*%)')
# 普通无符号数字（非百分比）。
UNSIGNED_NUM_RE = re.compile(r'(?<![\d.,+-])(\d+(?:,\d{3})*(?:\.\d+)?)(?!\s*%)')


def _to_float(raw: str) -> float:
    return float(raw.replace(',', ''))


def _is_candidate_symbol_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped:
        return None
    # 纯大写英文公司名行（如 "NVIDIA CORP" / "SANDISK US" / "INTEL CORPORA..."）不能当作新的代码锚点。
    match = SYMBOL_LINE_RE.match(stripped)
    if not match:
        return None
    sym = match.group(1)
    if sym in NON_SYMBOL_WORDS:
        return None
    rest = stripped[match.end():].strip()
    if not rest:
        return sym
    # 单行 Tab 分隔（如 "SNDK\t93.250 +3.650\t4 (2)\t美元 373.000\t+14.760 +4.12%"）含数字则视为有效代码行。
    if '\t' in line and re.search(r'\d', rest):
        return sym
    # 若同行后面紧跟价格数字也视为有效代码行；若全是英文单词则很可能是公司名行，跳过。
    if re.match(r'^\d+(?:,\d{3})*(?:\.\d+)?', rest):
        return sym
    return None


def _parse_block(symbol: str, block: str, warnings: list[str]) -> PositionParseCandidate | None:
    qty_match = QTY_PAIR_RE.search(block)
    if not qty_match:
        return None

    shares = _to_float(qty_match.group(1))
    available = _to_float(qty_match.group(2))
    if shares <= 0:
        return None
    if available > shares:
        warnings.append(f'{symbol}: 解析到可交易股数 ({available}) 大于总股数 ({shares})，已自动截断为总股数')
        available = shares

    before_qty = block[:qty_match.start()]
    after_qty = block[qty_match.end():]

    # 现价通常位于数量字段前的第一个无符号数字。
    current_price: float | None = None
    price_match = UNSIGNED_NUM_RE.search(before_qty)
    if price_match:
        current_price = _to_float(price_match.group(1))

    # 市值：优先匹配带"美元/USD"标签的金额，否则取数量之后的第一个无符号数字。
    market_value: float | None = None
    after_mv = after_qty
    mv_match = CURRENCY_VALUE_RE.search(after_qty)
    if mv_match:
        market_value = _to_float(mv_match.group(1))
        after_mv = after_qty[mv_match.end():]
    else:
        fallback_mv = UNSIGNED_NUM_RE.search(after_qty)
        if fallback_mv:
            market_value = _to_float(fallback_mv.group(1))
            after_mv = after_qty[fallback_mv.end():]

    # 未变现盈亏：市值之后的第一个带正负号非百分比金额。
    unrealized_pnl: float | None = None
    pnl_match = SIGNED_MONEY_RE.search(after_mv)
    if pnl_match:
        sign = -1.0 if pnl_match.group(1) == '-' else 1.0
        unrealized_pnl = sign * _to_float(pnl_match.group(2))
    elif re.search(r'(?<![\d.,])0(?:\.0+)?(?!\s*%)', after_mv):
        unrealized_pnl = 0.0

    if market_value is None and current_price is not None:
        market_value = round(current_price * shares, 4)
        warnings.append(f'{symbol}: 未识别到市值，已按现价 × 股数估算')

    # 通过 市值 - 未变现盈亏 反推精确持仓成本均价（与汇丰页面口径一致）。
    avg_cost: float | None = None
    if market_value is not None and unrealized_pnl is not None:
        inferred = (market_value - unrealized_pnl) / shares
        if inferred > 0:
            avg_cost = round(inferred, 4)
        else:
            warnings.append(f'{symbol}: 反推成本非正数 ({inferred:.4f})，已回退使用现价')
    if avg_cost is None:
        if current_price and current_price > 0:
            avg_cost = round(current_price, 4)
            warnings.append(f'{symbol}: 未识别到未变现盈亏，暂以现价作为成本参考，请手动核对')
        elif market_value and market_value > 0:
            avg_cost = round(market_value / shares, 4)
            warnings.append(f'{symbol}: 未识别到未变现盈亏，暂以市值/股数作为成本参考，请手动核对')
        else:
            warnings.append(f'{symbol}: 缺少价格与市值信息，已跳过')
            return None

    return PositionParseCandidate(
        symbol=symbol,
        shares=shares,
        available_shares=available,
        avg_cost=avg_cost,
        current_price=current_price,
        market_value=market_value,
        unrealized_pnl=unrealized_pnl,
    )


def parse_hsbc_positions(raw_text: str) -> PositionParseResponse:
    """从汇丰香港网银持仓页复制的文本中提取美股持仓列表。"""
    lines = raw_text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    anchors: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        sym = _is_candidate_symbol_line(line)
        if sym:
            anchors.append((idx, sym))

    warnings: list[str] = []
    parsed_by_symbol: dict[str, PositionParseCandidate] = {}

    for pos, (start_idx, sym) in enumerate(anchors):
        end_idx = anchors[pos + 1][0] if pos + 1 < len(anchors) else len(lines)
        block = '\n'.join(lines[start_idx:end_idx])
        candidate = _parse_block(sym, block, warnings)
        if candidate is not None:
            parsed_by_symbol[candidate.symbol] = candidate

    items = list(parsed_by_symbol.values())
    if not items:
        warnings.append('未识别到有效持仓记录，请确认复制内容包含「股票代码、数量(可交易)、市值、未变现赚/蚀」。')
    return PositionParseResponse(items=items, warnings=warnings)
