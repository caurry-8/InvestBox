"""拼音 / 拼音首字母计算。

在数据入库（Provider → 索引）时统一计算一次，查询时不再实时转换，
避免每次搜索都做重复的拼音推导。

已知局限：`pypinyin` 对多音字按词组词典判定，个别品牌名的读音可能与其
官方读法不同（例如「美的」会得到 `meide` 而不是 `meidi`）。这属于拼音
搜索的固有近似，不影响中文简称 / 全称的精确匹配路径。
"""

from __future__ import annotations

import re

from pypinyin import Style, lazy_pinyin

#: 匹配键中允许保留的字符：数字与英文字母（小写）
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def normalize_key(value: str) -> str:
    """把字符串压成用于匹配的键：小写化并去掉所有非字母数字字符。

    注意：纯中文输入会被压成空字符串，调用方必须对空键做短路处理，
    否则 `"" in any_string` 会命中全部数据。
    """
    return _NON_ALNUM.sub("", value.lower())


def to_pinyin(text: str) -> str:
    """整串拼音，无分隔符、小写。例如 贵州茅台 -> guizhoumaotai"""
    return normalize_key("".join(lazy_pinyin(text)))


def to_pinyin_initials(text: str) -> str:
    """拼音首字母，小写。例如 贵州茅台 -> gzmt"""
    return normalize_key("".join(lazy_pinyin(text, style=Style.FIRST_LETTER)))
