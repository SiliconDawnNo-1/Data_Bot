"""确定性技能路由：主体词 × 诊断线索词 + 整句强触发短语（零 LLM）。

命中规则（POLA，可解释）：

- 必须同时出现至少一个 ``subject_terms`` 与至少一个 ``cue_terms``，
  否则返回 0 —— 普通查数（“2026年10月各销售大区的净收入”）绝不会被技能劫持；
- 命中基线 **0.80**（高于 ``match_min_score = 0.75`` 门禁）；
- 整句强触发短语 +0.10、多主体词 +0.05、多线索词 +0.03，封顶 0.99；
- 同分时按用户主域优先，再按 YAML 声明顺序稳定排序。
"""

from __future__ import annotations

from collections.abc import Sequence

from contracts.intent_dsl_v3 import SkillMatchCandidate
from contracts.security import UserSecurityContext

from .definitions import SkillDefinition

BASE_SCORE = 0.80
STRONG_PHRASE_BONUS = 0.10
MULTI_SUBJECT_BONUS = 0.05
MULTI_CUE_BONUS = 0.03
MAX_SCORE = 0.99


def normalize_text(text: str) -> str:
    return "".join(str(text).lower().split())


def score_skill(skill: SkillDefinition, query: str) -> float:
    text = normalize_text(query)
    if not text:
        return 0.0
    subjects = {term for term in skill.subject_terms if normalize_text(term) in text}
    cues = {term for term in skill.cue_terms if normalize_text(term) in text}
    if not subjects or not cues:
        return 0.0
    score = BASE_SCORE
    if any(normalize_text(phrase) in text for phrase in skill.strong_phrases):
        score += STRONG_PHRASE_BONUS
    if len(subjects) >= 2:
        score += MULTI_SUBJECT_BONUS
    if len(cues) >= 2:
        score += MULTI_CUE_BONUS
    return round(min(score, MAX_SCORE), 4)


def visible_domains(ctx: UserSecurityContext) -> frozenset[str]:
    """技能可见域：主域 + 副域；executive_cross_domain 视为全域可见。"""

    if ctx.primary_domain_id == "executive_cross_domain":
        return frozenset()
    return frozenset({ctx.primary_domain_id, *ctx.secondary_domains})


def visible_skills(
    skills: Sequence[SkillDefinition], ctx: UserSecurityContext
) -> tuple[SkillDefinition, ...]:
    allowed = visible_domains(ctx)
    if not allowed:
        return tuple(skills)
    return tuple(skill for skill in skills if skill.domain_id in allowed)


def match_skills(
    skills: Sequence[SkillDefinition], query: str, ctx: UserSecurityContext
) -> tuple[SkillMatchCandidate, ...]:
    candidates: list[tuple[float, int, int, SkillDefinition]] = []
    for order, skill in enumerate(visible_skills(skills, ctx)):
        score = score_skill(skill, query)
        if score <= 0.0:
            continue
        domain_rank = 0 if skill.domain_id == ctx.primary_domain_id else 1
        candidates.append((score, domain_rank, order, skill))
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    return tuple(
        SkillMatchCandidate(skill_uri=skill.skill_uri, match_score=score)
        for score, _, _, skill in candidates
    )


__all__ = [
    "normalize_text",
    "match_skills",
    "score_skill",
    "visible_domains",
    "visible_skills",
]
