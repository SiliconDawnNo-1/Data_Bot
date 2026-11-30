"""Step 1 确定性企业日历（自然年 / 财年 / 同比环比 / MTD-QTD）。

真源：``config/guardrails.yaml → calendar``。禁止 LLM 参与任何日期推算
（RT-04：日历 Exact Match 必须 100%）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from contracts.intent_dsl_v3 import CalendarType, ComparisonOffset, TimeAnchor, TimeGrain

from services.core.config import calendar_config

_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _last_day(year: int, month: int) -> int:
    if month == 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0):
        return 29
    return _MONTH_DAYS[month - 1]


def _month_range(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, _last_day(year, month))


def _add_months(value: date, months: int) -> date:
    total = value.year * 12 + (value.month - 1) + months
    year, month = divmod(total, 12)
    return date(year, month + 1, min(value.day, 28))


def _natural_quarter(value: date) -> tuple[date, date]:
    quarter_start_month = ((value.month - 1) // 3) * 3 + 1
    start = date(value.year, quarter_start_month, 1)
    end_month = quarter_start_month + 2
    return start, date(value.year, end_month, _last_day(value.year, end_month))


def _fiscal_quarter(reference: date, fiscal_start_month: int, quarter: int, *, year_label: int | None = None) -> tuple[date, date]:
    # 财年标签 = 财年起始所在自然年；Q1 始于 fiscal_start_month
    fiscal_year = year_label if year_label is not None else (
        reference.year if reference.month >= fiscal_start_month else reference.year - 1
    )
    start_month_index = fiscal_start_month + (quarter - 1) * 3
    start_year = fiscal_year + (start_month_index - 1) // 12
    start_month = (start_month_index - 1) % 12 + 1
    start = date(start_year, start_month, 1)
    end_month_index = start_month_index + 2
    end_year = fiscal_year + (end_month_index - 1) // 12
    end_month = (end_month_index - 1) % 12 + 1
    return start, date(end_year, end_month, _last_day(end_year, end_month))


def _week_range(reference: date, *, offset_weeks: int = 0) -> tuple[date, date]:
    monday = reference - timedelta(days=reference.weekday())
    start = monday + timedelta(weeks=offset_weeks)
    return start, start + timedelta(days=6)


@dataclass(frozen=True)
class ResolvedAnchor:
    anchor_id: str
    raw_phrase: str
    start: date
    end: date
    grain: TimeGrain
    calendar_type: CalendarType
    comparison_offset: ComparisonOffset
    mtd_aligned: bool
    is_default_applied: bool

    def to_contract(self) -> TimeAnchor:
        return TimeAnchor(
            anchor_id=self.anchor_id,
            raw_phrase=self.raw_phrase,
            start_date=self.start.isoformat(),
            end_date=self.end.isoformat(),
            grain=self.grain,
            calendar_type=self.calendar_type,
            comparison_offset=self.comparison_offset,
            mtd_aligned=self.mtd_aligned,
            is_default_applied=self.is_default_applied,
        )


_COMPARISON_PATTERNS: tuple[tuple[str, ComparisonOffset], ...] = (
    ("周同比", "WOW"),
    ("周环比", "WOW"),
    ("日环比", "DOD"),
    ("同比", "YOY"),
    ("环比", "MOM"),
)

_DOMAIN_SPLIT_RE = re.compile(r"[；;]|，以及|,以及|以及|，还有|还有")
_DAY_RE = re.compile(r"(?P<y>20\d{2})[-年](?P<m>1[0-2]|0?[1-9])[-月](?P<d>3[01]|[12]\d|0?[1-9])日?")
_FISCAL_QUARTER_RE = re.compile(
    r"(?:(?P<fy>本|上|20\d{2}))?财年(?:第)?\s*(?P<q>[1-4])\s*季度|(?:(?P<fy2>本|上|20\d{2}))?财年\s*Q(?P<q2>[1-4])"
)
_ABS_QUARTER_RE = re.compile(r"(?P<y>20\d{2})年(?:第)?\s*(?P<q>[1-4])\s*季度|(?P<y2>20\d{2})年\s*Q(?P<q2>[1-4])")
_ABS_MONTH_RE = re.compile(r"(?P<y>20\d{2})年(?P<m>1[0-2]|0?[1-9])月(?:份)?|(?P<y2>20\d{2})-(?P<m2>1[0-2]|0[1-9])(?!-\d)")
_RECENT_DAYS_RE = re.compile(r"(?:近|最近|过去)\s*(?P<n>\d{1,3})\s*天")
_RECENT_MONTHS_RE = re.compile(r"(?:近|最近|过去)\s*(?P<n>\d{1,2})\s*个?月")


class CalendarResolver:
    def __init__(self, *, fiscal_year_start_month: int = 4) -> None:
        self.fiscal_year_start_month = fiscal_year_start_month

    @classmethod
    def from_config(cls) -> CalendarResolver:
        return cls(fiscal_year_start_month=calendar_config().fiscal_year_start_month)

    # ------------------------------------------------------------------

    def resolve(
        self,
        query: str,
        *,
        reference_date: date,
        default_when_missing: bool = True,
    ) -> tuple[ResolvedAnchor, ...]:
        anchors: list[ResolvedAnchor] = []
        for clause in _split_clauses(query):
            anchors.extend(self._resolve_clause(clause, reference_date=reference_date))
        if not anchors and default_when_missing:
            start, end = _month_range(*_previous_month(reference_date))
            anchors.append(
                ResolvedAnchor(
                    "ta_1",
                    "默认上月",
                    start,
                    end,
                    "MONTH",
                    "NATURAL_CALENDAR",
                    "NONE",
                    False,
                    True,
                )
            )
        return tuple(
            ResolvedAnchor(
                anchor_id=f"ta_{index}",
                raw_phrase=anchor.raw_phrase,
                start=anchor.start,
                end=anchor.end,
                grain=anchor.grain,
                calendar_type=anchor.calendar_type,
                comparison_offset=anchor.comparison_offset,
                mtd_aligned=anchor.mtd_aligned,
                is_default_applied=anchor.is_default_applied,
            )
            for index, anchor in enumerate(anchors, start=1)
        )

    def _resolve_clause(self, clause: str, *, reference_date: date) -> list[ResolvedAnchor]:
        comparison = _detect_comparison(clause)
        resolved = self._resolve_absolute(clause, reference_date) or self._resolve_relative(
            clause, reference_date
        )
        if resolved is None:
            return []
        start, end, grain, calendar_type, mtd, phrase = resolved
        return [
            ResolvedAnchor(
                "ta_0",
                phrase,
                start,
                end,
                grain,
                calendar_type,
                comparison,
                mtd,
                False,
            )
        ]

    def _resolve_absolute(self, clause: str, reference: date):
        match = _DAY_RE.search(clause)
        if match:
            value = date(int(match["y"]), int(match["m"]), int(match["d"]))
            return value, value, "DAY", "NATURAL_CALENDAR", False, match.group(0)
        match = _FISCAL_QUARTER_RE.search(clause)
        if match:
            quarter = int(match["q"] or match["q2"])
            label = match["fy"] or match["fy2"]
            year_label = None
            if label and label.isdigit():
                year_label = int(label)
            elif label == "上":
                current = self._current_fiscal_year(reference)
                year_label = current - 1
            start, end = _fiscal_quarter(
                reference, self.fiscal_year_start_month, quarter, year_label=year_label
            )
            return start, end, "QUARTER", "FISCAL_CALENDAR", False, match.group(0)
        match = _ABS_QUARTER_RE.search(clause)
        if match:
            year = int(match["y"] or match["y2"])
            quarter = int(match["q"] or match["q2"])
            start_month = (quarter - 1) * 3 + 1
            start = date(year, start_month, 1)
            end_month = start_month + 2
            return start, date(year, end_month, _last_day(year, end_month)), "QUARTER", "NATURAL_CALENDAR", False, match.group(0)
        match = _ABS_MONTH_RE.search(clause)
        if match:
            year = int(match["y"] or match["y2"])
            month = int(match["m"] or match["m2"])
            start, end = _month_range(year, month)
            return start, end, "MONTH", "NATURAL_CALENDAR", False, match.group(0)
        return None

    def _resolve_relative(self, clause: str, reference: date):
        match = _RECENT_DAYS_RE.search(clause)
        if match:
            days = max(1, int(match["n"]))
            return reference - timedelta(days=days - 1), reference, "DAY", "NATURAL_CALENDAR", False, match.group(0)
        match = _RECENT_MONTHS_RE.search(clause)
        if match:
            months = max(1, int(match["n"]))
            return _add_months(reference, -months), reference, "MONTH", "NATURAL_CALENDAR", False, match.group(0)
        if any(token in clause for token in ("今天", "今日", "当天")):
            return reference, reference, "DAY", "NATURAL_CALENDAR", False, "今天"
        if any(token in clause for token in ("昨天", "昨日")):
            value = reference - timedelta(days=1)
            return value, value, "DAY", "NATURAL_CALENDAR", False, "昨天"
        if "上周" in clause:
            start, end = _week_range(reference, offset_weeks=-1)
            return start, end, "WEEK", "NATURAL_CALENDAR", False, "上周"
        if "本周" in clause or "这周" in clause:
            start, end = _week_range(reference)
            return start, end, "WEEK", "NATURAL_CALENDAR", False, "本周"
        if any(token in clause for token in ("本月至今", "月初至今", "本月累计")):
            start, _ = _month_range(reference.year, reference.month)
            return start, reference, "DAY", "NATURAL_CALENDAR", True, "本月至今"
        if any(token in clause for token in ("上月", "上个月", "上一个")):
            start, end = _month_range(*_previous_month(reference))
            return start, end, "MONTH", "NATURAL_CALENDAR", False, "上月"
        if any(token in clause for token in ("本月", "这个月", "当月")):
            start, end = _month_range(reference.year, reference.month)
            return start, end, "MONTH", "NATURAL_CALENDAR", False, "本月"
        if "上季度" in clause or "上个季度" in clause:
            quarter_start, _ = _natural_quarter(reference)
            previous_end = quarter_start - timedelta(days=1)
            start, end = _natural_quarter(previous_end)
            return start, end, "QUARTER", "NATURAL_CALENDAR", False, "上季度"
        if "本季度" in clause or "这个季度" in clause:
            start, end = _natural_quarter(reference)
            return start, end, "QUARTER", "NATURAL_CALENDAR", False, "本季度"
        if "去年" in clause or "上年" in clause:
            year = reference.year - 1
            return date(year, 1, 1), date(year, 12, 31), "YEAR", "NATURAL_CALENDAR", False, "去年"
        if "今年" in clause or "本年" in clause:
            year = reference.year
            return date(year, 1, 1), date(year, 12, 31), "YEAR", "NATURAL_CALENDAR", False, "今年"
        return None

    def _current_fiscal_year(self, reference: date) -> int:
        return reference.year if reference.month >= self.fiscal_year_start_month else reference.year - 1


def _split_clauses(query: str) -> list[str]:
    parts = [part.strip() for part in _DOMAIN_SPLIT_RE.split(query) if part.strip()]
    return parts or [query]


def _detect_comparison(text: str) -> ComparisonOffset:
    for pattern, offset in _COMPARISON_PATTERNS:
        if pattern in text:
            return offset
    return "NONE"


def _previous_month(reference: date) -> tuple[int, int]:
    total = reference.year * 12 + (reference.month - 1) - 1
    year, month = divmod(total, 12)
    return year, month + 1


__all__ = ["CalendarResolver", "ResolvedAnchor"]
