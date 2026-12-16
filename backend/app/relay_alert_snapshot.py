from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from .storage import Storage

SnapshotKind = Literal['positions', 'orders']
_BEIJING = timezone(timedelta(hours=8))
_ORDER_LIMIT = 12


def _fonts() -> tuple[ImageFont.FreeTypeFont, ImageFont.FreeTypeFont, bool]:
    candidates = [
        Path('/System/Library/Fonts/PingFang.ttc'),
        Path('/System/Library/Fonts/Supplemental/Songti.ttc'),
        Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc',
    ]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), 36), ImageFont.truetype(str(path), 25), True
            except OSError:
                continue
    return ImageFont.load_default(size=36), ImageFont.load_default(size=25), False


def _stamp(value: str | datetime) -> str:
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    return stamp.astimezone(_BEIJING).strftime('%Y-%m-%d %H:%M:%S BJT')


def render_alert_snapshot(storage: Storage, symbol: str, kind: SnapshotKind, now: datetime) -> bytes:
    # 数据仅放在通知附件内，系统锁屏只显示通用提示。
    heading, text_font, chinese = _fonts()
    if kind == 'positions':
        position = storage.position(symbol)
        title = f'{symbol} 持仓信息' if chinese else f'{symbol} Position'
        if position:
            lines = [
                f'总持仓  {position.shares:,.8g}' if chinese else f'Shares  {position.shares:,.8g}',
                f'可用股数  {position.available_shares:,.8g}' if chinese else f'Available  {position.available_shares:,.8g}',
                f'平均成本  {position.avg_cost:,.6g} USD' if chinese else f'Avg cost  {position.avg_cost:,.6g} USD',
                ('记录更新  ' if chinese else 'Record updated  ') + _stamp(position.updated_at),
            ]
        else:
            lines = ['本机未记录该标的的持仓。' if chinese else 'No local position record for this symbol.']
    else:
        orders = storage.orders(category='pending', symbol=symbol)
        orders = [order for order in orders if order.remaining_quantity > 0]
        title = f'{symbol} 挂单信息' if chinese else f'{symbol} Pending orders'
        sync_stamp = storage.hsbc_sync_times().get('orders')
        lines = [('上次订单同步  ' if chinese else 'Order sync  ') + _stamp(sync_stamp)] if sync_stamp else []
        if orders:
            lines.append(f'本机待成交 {len(orders)} 笔' if chinese else f'Local pending orders: {len(orders)}')
            for order in orders[:_ORDER_LIMIT]:
                side = ('买入' if order.side == 'BUY' else '卖出') if chinese else order.side
                price = f'{order.price:,.6g} {order.currency}' if order.price is not None else order.order_type
                qty = '剩余' if chinese else 'Open'
                lines.append(f'{order.order_date.isoformat()}  {side}  {qty} {order.remaining_quantity:,.8g}  ·  {price}')
            if len(orders) > _ORDER_LIMIT:
                lines.append(f'仅显示最近 {_ORDER_LIMIT} 笔' if chinese else f'Showing the latest {_ORDER_LIMIT}')
        else:
            lines.append('本机未记录该标的的待成交订单。' if chinese else 'No local pending orders for this symbol.')
    subtitle = ('本机记录  ·  ' if chinese else 'Local snapshot  ·  ') + _stamp(now)
    image = Image.new('RGB', (820, 146 + 42 * len(lines)), '#101216')
    draw = ImageDraw.Draw(image)
    draw.rectangle((32, 107, 788, 108), fill='#333a47')
    draw.text((32, 23), title, fill='#eef2ff', font=heading)
    draw.text((32, 70), subtitle, fill='#a6b3c7', font=text_font)
    for index, line in enumerate(lines):
        draw.text((32, 122 + 42 * index), line, fill='#eef2ff', font=text_font)
    with BytesIO() as output:
        image.save(output, format='PNG')
        return output.getvalue()
