"""板块按钮提交的原有 OR 分组必须由真实筛选链路执行，而非互斥板块相交。"""

from dataclasses import replace
from itertools import combinations

import pytest

from app.domain.stock import Exchange
from tests.fakes import MappingQuoteProvider
from tests.helpers import cond, field_ref, group, make_quotes
from tests.test_screening_a_share_api import SAMPLE_STOCKS, a_share_client

BOARDS = ("main", "star", "chinext", "beijing")
CASES = [("000001", Exchange.SZSE), ("688001", Exchange.SSE),
         ("300001", Exchange.SZSE), ("920001", Exchange.BSE)]


@pytest.mark.parametrize("selected", [items for count in range(1, 5)
                                     for items in combinations(BOARDS, count)])
def test_board_union_with_technical_conditions_uses_original_dsl(selected):
    stocks = [replace(SAMPLE_STOCKS[0], symbol=symbol, exchange=exchange)
              for symbol, exchange in CASES]
    provider = MappingQuoteProvider({
        f"{symbol}.BJ" if exchange is Exchange.BSE else symbol:
        make_quotes([10.0] * 120 + [20.0]) for symbol, exchange in CASES
    })
    board_group = group(*(cond("board", "=", board) for board in selected), logic="or")
    with a_share_client(provider, stocks=stocks) as client:
        for technical in [cond("ma20", ">", field_ref("ma60")),
                          group(cond("ma20", ">", field_ref("ma60")),
                                cond("ma20", "<", 0), logic="or")]:
            payload = {"universe": "a_share_all", **group(board_group, technical)}
            response = client.post("/screening/run", json=payload)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["matched_count"] == len(selected)
            assert {item["symbol"] for item in body["matched_stocks"]} == {
                stocks[BOARDS.index(board)].symbol for board in selected
            }
            assert body["normalized_rule"]["conditions"][0]["logic"] == "or"
