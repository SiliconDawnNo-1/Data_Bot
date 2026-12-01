"""认证技能真源加载：``schemas/skills/curated_analytical_skills_v1.yaml``。

该 YAML 是 [P2] 的唯一配置真源（零代码内硬编码技能/触发词/槽位）。
本模块只做解析与结构校验，不含任何匹配或执行逻辑。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from contracts.intent_dsl_v3 import MetricUri, SkillUri
from contracts.security import DomainId
from pydantic import BaseModel, ConfigDict, Field, model_validator

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SKILLS_PATH = _REPO_ROOT / "schemas" / "skills" / "curated_analytical_skills_v1.yaml"

SlotType = Literal["metric_uri", "time_window"]
PlaybookPeriod = Literal["BASELINE", "CURRENT"]
AttributionOperator = Literal["adtributor_surprise", "mix_vs_rate_shift", "cohort_curve_drift"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SlotDefinition(_Model):
    name: str = Field(min_length=1)
    required: bool
    type: SlotType
    default: Any = None


class PlaybookStep(_Model):
    step_id: str = Field(min_length=1)
    period: PlaybookPeriod
    metric_uris: tuple[MetricUri, ...] = Field(min_length=1)


class AttributionKeys(_Model):
    group_key: str | None = None
    value_key: str | None = None
    revenue_key: str | None = None
    profit_key: str | None = None


class SkillDefinition(_Model):
    skill_uri: SkillUri
    display_name: str = Field(min_length=1)
    domain_id: DomainId
    summary: str = Field(min_length=1)
    subject_terms: tuple[str, ...] = Field(min_length=1)
    cue_terms: tuple[str, ...] = Field(min_length=1)
    strong_phrases: tuple[str, ...] = ()
    attribution_operator: AttributionOperator
    attribution_keys: AttributionKeys = Field(default_factory=AttributionKeys)
    default_metric_uri: MetricUri | None = None
    allowed_metric_uris: tuple[MetricUri, ...] = Field(min_length=1)
    max_subqueries: int = Field(ge=1, le=12)
    slots: tuple[SlotDefinition, ...] = Field(min_length=1)
    playbook: tuple[PlaybookStep, ...] = Field(min_length=1)

    @property
    def code(self) -> str:
        """``skill://sales/revenue_drop_diagnosis@v1`` → ``revenue_drop_diagnosis``。"""

        tail = self.skill_uri.rsplit("/", 1)[-1]
        return tail.split("@", 1)[0]

    def slot(self, name: str) -> SlotDefinition | None:
        for slot in self.slots:
            if slot.name == name:
                return slot
        return None

    @model_validator(mode="after")
    def _playbook_bounded(self) -> SkillDefinition:
        if len(self.playbook) > 12:
            raise ValueError(f"{self.skill_uri} 剧本步数 {len(self.playbook)} 超过架构硬上限 12")
        if len(self.playbook) > self.max_subqueries:
            raise ValueError(f"{self.skill_uri} 剧本步数超过 max_subqueries={self.max_subqueries}")
        if self.default_metric_uri is not None and self.default_metric_uri not in self.allowed_metric_uris:
            raise ValueError(f"{self.skill_uri} 默认指标不在 allowed_metric_uris 内")
        names = [slot.name for slot in self.slots]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.skill_uri} 槽位名重复")
        for step in self.playbook:
            unknown = set(step.metric_uris) - set(self.allowed_metric_uris)
            if unknown:
                raise ValueError(f"{self.skill_uri} 剧本步骤 {step.step_id} 引用了未授权指标 {sorted(unknown)}")
        return self


class SkillCatalog(_Model):
    schema_version: str
    skills: tuple[SkillDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_uris(self) -> SkillCatalog:
        uris = [skill.skill_uri for skill in self.skills]
        if len(uris) != len(set(uris)):
            raise ValueError(f"技能 URI 重复: {sorted({u for u in uris if uris.count(u) > 1})}")
        return self

    def get(self, skill_uri: str) -> SkillDefinition | None:
        for skill in self.skills:
            if skill.skill_uri == skill_uri:
                return skill
        return None


@lru_cache(maxsize=1)
def load_skills(path: Path | None = None) -> SkillCatalog:
    """加载并缓存认证技能真源（默认路径可用环境变量/参数覆盖用于测试）。"""

    source = path or DEFAULT_SKILLS_PATH
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"技能真源必须是 YAML 映射: {source}")
    return SkillCatalog.model_validate(data)


__all__ = [
    "AttributionKeys",
    "DEFAULT_SKILLS_PATH",
    "PlaybookStep",
    "SkillCatalog",
    "SkillDefinition",
    "SlotDefinition",
    "load_skills",
]
