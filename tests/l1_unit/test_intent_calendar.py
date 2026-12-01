"""Step 1 确定性企业日历 Exact Match（RT-04 的 L1 基础）。"""

from __future__ import annotations

from datetime import date

import pytest
from services.core.intent_engine.calendar import CalendarResolver

REF = date(2026, 12, 1)


@pytest.fixture(scope="module")
def resolver() -> CalendarResolver:
    return CalendarResolver(fiscal_year_start_month=4)


@pytest.mark.parametrize(
    ("query", "start", "end", "grain", "calendar_type", "comparison", "mtd"),
    [
        ("上月净收入", "2026-11-01", "2026-11-30", "MONTH", "NATURAL_CALENDAR", "NONE", False),
        ("上个月净收入", "2026-11-01", "2026-11-30", "MONTH", "NATURAL_CALENDAR", "NONE", False),
        ("本月净收入", "2026-12-01", "2026-12-31", "MONTH", "NATURAL_CALENDAR", "NONE", False),
        ("本月至今净收入", "2026-12-01", "2026-12-01", "DAY", "NATURAL_CALENDAR", "NONE", True),
        ("本周净收入", "2026-11-30", "2026-12-06", "WEEK", "NATURAL_CALENDAR", "NONE", False),
        ("上周净收入", "2026-11-23", "2026-11-29", "WEEK", "NATURAL_CALENDAR", "NONE", False),
        ("2026年10月净收入", "2026-10-01", "2026-10-31", "MONTH", "NATURAL_CALENDAR", "NONE", False),
        ("2026-10 净收入", "2026-10-01", "2026-10-31", "MONTH", "NATURAL_CALENDAR", "NONE", False),
        ("2026-10-15 净收入", "2026-10-15", "2026-10-15", "DAY", "NATURAL_CALENDAR", "NONE", False),
        ("近30天净收入", "2026-11-02", "2026-12-01", "DAY", "NATURAL_CALENDAR", "NONE", False),
        ("去年净收入", "2025-01-01", "2025-12-31", "YEAR", "NATURAL_CALENDAR", "NONE", False),
        ("2026年Q2净收入", "2026-04-01", "2026-06-30", "QUARTER", "NATURAL_CALENDAR", "NONE", False),
        ("上季度净收入", "2026-07-01", "2026-09-30", "QUARTER", "NATURAL_CALENDAR", "NONE", False),
        ("财年Q3净收入", "2026-10-01", "2026-12-31", "QUARTER", "FISCAL_CALENDAR", "NONE", False),
        ("2026财年Q3净收入", "2026-10-01", "2026-12-31", "QUARTER", "FISCAL_CALENDAR", "NONE", False),
        ("上月净收入同比", "2026-11-01", "2026-11-30", "MONTH", "NATURAL_CALENDAR", "YOY", False),
        ("上月净收入环比", "2026-11-01", "2026-11-30", "MONTH", "NATURAL_CALENDAR", "MOM", False),
    ],
)
def test_calendar_exact_match(resolver, query, start, end, grain, calendar_type, comparison, mtd) -> None:
    anchors = resolver.resolve(query, reference_date=REF)
    assert len(anchors) == 1
    resolved = anchors[0]
    assert resolved.start.isoformat() == start
    assert resolved.end.isoformat() == end
    assert resolved.grain == grain
    assert resolved.calendar_type == calendar_type
    assert resolved.comparison_offset == comparison
    assert resolved.mtd_aligned is mtd


def test_calendar_default_is_previous_month(resolver) -> None:
    anchors = resolver.resolve("净收入是多少", reference_date=REF)
    assert anchors[0].start.isoformat() == "2026-11-01"
    assert anchors[0].is_default_applied is True


def test_calendar_multi_clause_yoy_and_fiscal_quarter(resolver) -> None:
    anchors = resolver.resolve("上月净收入同比；以及财年Q3销售净收入", reference_date=REF)
    assert len(anchors) == 2
    assert anchors[0].comparison_offset == "YOY"
    assert anchors[0].start.isoformat() == "2026-11-01"
    assert anchors[1].calendar_type == "FISCAL_CALENDAR"
    assert anchors[1].start.isoformat() == "2026-10-01"
    assert anchors[1].end.isoformat() == "2026-12-31"
