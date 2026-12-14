from collections import defaultdict
from decimal import Decimal
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class Execution(BaseModel):
    model_config = ConfigDict(extra='forbid')
    date: date
    quantity: Decimal = Field(gt=0, max_digits=16, decimal_places=6)
    price: Decimal = Field(gt=0, max_digits=16, decimal_places=6)
    brokerage: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=6)


class ExecutionDetail(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reference: str = Field(min_length=1, max_length=64)
    symbol: str = Field(pattern=r'^[A-Z0-9.^=-]{1,15}$')
    executions: list[Execution] = Field(min_length=1, max_length=200)
    fee_total: Decimal | None = Field(default=None, ge=0, max_digits=16, decimal_places=6)
    fees_complete: StrictBool = False


def calculate_realized(orders: list[dict[str, Any]], positions: dict[str, Decimal]) -> dict[str, Any]:
    """按实际成交和移动加权成本计算，缺少实收费用时应用 Trade25 暂估规则。"""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for order in orders:
        if Decimal(str(order['executed_quantity'])) > 0:
            grouped[order['symbol']].append(order)
    results = []
    for symbol in sorted(set(grouped) | set(positions)):
        items = grouped.get(symbol, [])
        reason = ''
        estimated_fees = False
        estimated_price = False
        estimated_order = False
        if not items:
            reason = '缺少已成交订单及期初成本'
        elif any(item.get('currency', 'USD') != 'USD' for item in items):
            reason = '包含非美元成交'
        events: list[tuple[str, str, Decimal, Decimal, Decimal]] = []
        if not reason and not any(item['side'] == 'SELL' for item in items):
            # 记录中没有卖出，且持仓股数能对上时，买入价格缺失不影响已实现盈亏。
            shares = sum(Decimal(str(item['executed_quantity'])) for item in items)
            if abs(shares - positions.get(symbol, Decimal(0))) > Decimal('0.000001'):
                reason = '成交记录与当前持仓数量不一致'
            results.append({'symbol': symbol, 'realized': None if reason else Decimal(0),
                            'reason': reason, 'estimated_fees': False,
                            'estimated_price': False, 'estimated_order': False})
            continue
        if not reason:
            for item in items:
                executions = item.get('executions')
                if not executions:
                    if item.get('order_type') != 'LIMIT' or not item.get('price') or not item.get('order_date'):
                        reason = '缺少实际成交价，且无可用委托限价'
                        break
                    executions = [{'date': item['order_date'], 'quantity': item['executed_quantity'], 'price': item['price']}]
                    estimated_price = True
                quantity = sum((Decimal(str(x['quantity'])) for x in executions), Decimal(0))
                if quantity != Decimal(str(item['executed_quantity'])):
                    reason = '成交详情数量与订单不一致'
                    break
                if item.get('fee_total') is None:
                    # 按订单估算一次，分笔成交按股数分摊，避免对同一订单重复计费。
                    fee = Decimal('0.01') if item['side'] == 'SELL' else Decimal(0)
                    estimated_fees = True
                else:
                    fee = Decimal(str(item['fee_total']))
                for execution in executions:
                    amount = Decimal(str(execution['quantity']))
                    events.append((execution['date'], item['side'], amount, Decimal(str(execution['price'])), fee * amount / quantity))
        if not reason:
            sides_by_date: dict[str, set[str]] = defaultdict(set)
            for day, side, *_ in events:
                sides_by_date[day].add(side)
            estimated_order = any(len(sides) > 1 for sides in sides_by_date.values())
        shares = cost = realized = Decimal(0)
        if not reason:
            # 仅有日期时同日先买后卖，避免把订单编号当作成交时间。
            for _, side, quantity, price, fee in sorted(events, key=lambda event: (event[0], event[1] != 'BUY')):
                if side == 'BUY':
                    shares += quantity
                    cost += quantity * price + fee
                elif quantity > shares:
                    reason = '历史买入记录或期初成本不完整'
                    break
                else:
                    sold_cost = cost * quantity / shares
                    realized += quantity * price - fee - sold_cost
                    shares -= quantity
                    cost -= sold_cost
        if not reason and abs(shares - positions.get(symbol, Decimal(0))) > Decimal('0.000001'):
            reason = '成交记录与当前持仓数量不一致'
        amount = None if reason else realized.quantize(Decimal('0.01'))
        results.append({'symbol': symbol, 'realized': amount, 'reason': reason,
                        'estimated_fees': amount is not None and estimated_fees,
                        'estimated_price': amount is not None and estimated_price,
                        'estimated_order': amount is not None and estimated_order})
    for item in results:
        item['estimated'] = any(item[key] for key in ('estimated_fees', 'estimated_price', 'estimated_order'))
    complete = bool(results) and all(item['realized'] is not None for item in results)
    total = float(sum(item['realized'] for item in results)) if complete else None
    return {'method': 'moving_average', 'realized': total,
            'estimated_fees': complete and any(item['estimated_fees'] for item in results),
            'estimated': complete and any(item['estimated'] for item in results),
            'items': [{**item, 'realized': float(item['realized']) if item['realized'] is not None else None} for item in results],
            'coverage': '仅根据已同步记录计算，历史完整性需与银行对账确认'}
