"""[P2] ext_guided_skills：数据团队认证分析技能（Wave 3）。"""

from .attribution import AttributionOutcome, run_attribution
from .definitions import SkillCatalog, SkillDefinition, SlotDefinition, load_skills
from .executor import PlaybookError, PlaybookExecutor
from .matcher import match_skills, score_skill, visible_skills
from .router import build_router
from .service import GuidedSkillsService, SkillError, SkillSession

__all__ = [
    "AttributionOutcome",
    "GuidedSkillsService",
    "PlaybookError",
    "PlaybookExecutor",
    "SkillCatalog",
    "SkillDefinition",
    "SkillError",
    "SkillSession",
    "SlotDefinition",
    "build_router",
    "load_skills",
    "match_skills",
    "run_attribution",
    "score_skill",
    "visible_skills",
]
