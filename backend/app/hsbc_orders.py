from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .schemas import Symbol

CATEGORY_MAP = {
    '全部執行': 'filled', '全部执行': 'filled',
    '有待處理': 'pending', '有待处理': 'pending',
    '有待執行': 'pending', '有待执行': 'pending',
    '有待取消': 'pending', '部份執行': 'pending', '部分执行': 'pending', '部分執行': 'pending',
    '全部取消': 'invalid', '部份取消': 'invalid', '部分取消': 'invalid', '未能執行': 'invalid', '未能执行': 'invalid',
}


def classify_status(raw_status: str) -> str:
    status = ' '.join(raw_status.split())
    category = CATEGORY_MAP.get(status)
    if category is None:
        raise ValueError(f'未知交易狀態，已阻止同步：{status or "（空）"}')
    return category


def _decimal(value: object, field: str, *, optional: bool = False) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        raise ValueError(f'{field}不能为空')
    try:
        parsed = Decimal(str(value).replace(',', '').replace('$', '').strip())
    except InvalidOperation as exc:
        raise ValueError(f'{field}格式无效') from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f'{field}必须为非负有限数字')
    return float(parsed)


class HsbcOrderInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reference: str = Field(min_length=1, max_length=64)
    symbol: Symbol
    order_date: date
    raw_status: str = Field(min_length=1, max_length=80)
    side: Literal['BUY', 'SELL']
    order_type: Literal['LIMIT', 'MARKET', 'STOP_LOSS_LIMIT']
    price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    ordered_quantity: float = Field(gt=0, allow_inf_nan=False)
    executed_quantity: float = Field(ge=0, allow_inf_nan=False)
    remaining_quantity: float = Field(ge=0, allow_inf_nan=False)
    currency: str = Field(default='USD', min_length=3, max_length=3)

    @field_validator('reference', 'raw_status', 'currency')
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()

    @field_validator('price', 'ordered_quantity', 'executed_quantity', 'remaining_quantity', mode='before')
    @classmethod
    def parse_numeric(cls, value: object, info: object) -> float | None:
        return _decimal(value, getattr(info, 'field_name', '数字'), optional=getattr(info, 'field_name', '') == 'price')

    def get_category(self) -> str:
        return classify_status(self.raw_status)

    def validate_quantities(self) -> None:
        if self.executed_quantity + self.remaining_quantity > self.ordered_quantity + 1e-6:
            raise ValueError(f'{self.reference}: 成交量与剩余量之和超过委托量')
        if self.get_category() == 'filled' and self.remaining_quantity > 0:
            raise ValueError(f'{self.reference}: 全部执行订单仍有剩余量')


def parse_hsbc_orders(rows: list[dict]) -> list[HsbcOrderInput]:
    if not rows:
        raise ValueError('当前页面没有可同步的订单')
    orders = [HsbcOrderInput.model_validate(row) for row in rows]
    refs: set[str] = set()
    for order in orders:
        if order.reference in refs:
            raise ValueError(f'订单编号重复：{order.reference}')
        refs.add(order.reference)
        order.validate_quantities()
        order.get_category()
    return orders


class OrderSyncRequest(BaseModel):
    orders: list[HsbcOrderInput] = Field(min_length=1, max_length=500)


class OrderItem(HsbcOrderInput):
    category: Literal['filled', 'pending', 'invalid']
    first_seen_at: str
    updated_at: str


class OrderSyncResult(BaseModel):
    inserted: int
    updated: int
    unchanged: int
    total: int


class OrderSummary(BaseModel):
    symbol: str
    side: Literal['BUY', 'SELL']
    order_count: int
    ordered_amount: float | None
    executed_amount: float | None
    remaining_quantity: float
