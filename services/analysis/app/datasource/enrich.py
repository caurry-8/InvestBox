"""股票数据补全。

补齐拼音、拼音首字母与别名。
Provider 已提供的值优先保留（例如 Tushare 的 `cnspell` 比 pypinyin 更贴合官方读法），
只在字段缺失时才用本地计算补上。
"""

from __future__ import annotations

from dataclasses import replace

from app.datasource.aliases import aliases_for
from app.domain.stock import Stock
from app.search.pinyin import to_pinyin, to_pinyin_initials


def enrich_stock(stock: Stock) -> Stock:
    """返回补齐了拼音 / 首字母 / 别名的股票对象（原对象不会被修改）。"""
    updates: dict[str, object] = {}

    if not stock.pinyin:
        updates["pinyin"] = to_pinyin(stock.name)
    if not stock.pinyin_initials:
        updates["pinyin_initials"] = to_pinyin_initials(stock.name)

    if not stock.aliases:
        aliases = aliases_for(stock.symbol)
        if aliases:
            updates["aliases"] = aliases

    if not updates:
        return stock
    return replace(stock, **updates)  # type: ignore[arg-type]


def enrich_stocks(stocks: list[Stock]) -> list[Stock]:
    """批量补全。"""
    return [enrich_stock(stock) for stock in stocks]
