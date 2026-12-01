"""问法语义检测的单一真源（纯函数，供 Step 2 分类与技能接管门控共用）。

跨部门问法必须是**语义模式**而非字面枚举：业务用户会说“各个部门/每个事业部/
全部团队/两部门/部门之间”，任何一处漏词都会把跨部门问题静默收窄为单域。
"""

from __future__ import annotations

import re

#: 跨部门问法：
#: 1) 部门间/部门之间/跨部门；
#: 2) (量词或 分/按/逐) + ≤4 字短窗口 + 部门/事业部/团队/业务线；
#: 3) 部门/事业部/团队/业务线 + 维度/层面/之间/间。
#: 不收录裸量词“全”，避免把“全部门店”误判为跨部门。
CROSS_DOMAIN_QUERY_PATTERN = re.compile(
    r"(?:部门间|部门之间|跨部门)"
    r"|(?:各|每|所有|全部|哪个|哪些|不同|多个|两|三|四|五|六|七|八|九|十|几|分|按|逐)"
    r"(?:个|的)?[^，。]{0,4}?(?:部门|事业部|团队|业务线)"
    r"|(?:部门|事业部|团队|业务线)(?:维度|层面|之间|间)"
)

#: 归一化：去掉空白与中英文标点，避免“各  个 部门，收入”这类分隔绕过匹配。
_NORMALIZE_PATTERN = re.compile(r"[\s，。？！、,.?!：:；;'\"“”‘’（）()【】\[\]{}]+")


def normalize_query(query: str) -> str:
    return _NORMALIZE_PATTERN.sub("", str(query)).lower()


def asks_cross_domain(query: str) -> bool:
    """问法是否在跨部门/整域范围提问（与意图引擎 Step 2 的 domain_intent 判定同源）。"""

    return bool(CROSS_DOMAIN_QUERY_PATTERN.search(normalize_query(query)))


__all__ = ["CROSS_DOMAIN_QUERY_PATTERN", "asks_cross_domain", "normalize_query"]
