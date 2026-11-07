"""股票身份分类，不访问行情或外部接口。先认交易所，再核对证券代码段。"""

from app.domain.stock import Exchange

BOARD_LABELS = {"main": "主板", "star": "科创板", "chinext": "创业板", "beijing": "北交所"}


def classify_board(symbol: str, exchange: Exchange) -> str | None:
    if len(symbol) != 6 or not symbol.isascii() or not symbol.isdigit():
        return None
    if exchange is Exchange.BSE:
        return "beijing"
    if exchange is Exchange.SSE:
        # 689 为科创板存托凭证（现库含九号公司）；不将其误归主板。
        if symbol.startswith(("688", "689")):
            return "star"
        if symbol.startswith(("600", "601", "603", "605")):
            return "main"
    if exchange is Exchange.SZSE:
        # 深交所创业板股票代码区间 300000–399999，包含 302132。
        if symbol.startswith("3"):
            return "chinext"
        if symbol.startswith(("000", "001", "002", "003", "004")):
            return "main"
    return None
