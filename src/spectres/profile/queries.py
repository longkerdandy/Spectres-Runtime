"""Focused Profile-facing composition of basic and health context."""

from datetime import date, datetime
from decimal import Decimal
from typing import cast

from pydantic import BaseModel, ConfigDict

from spectres.health.queries import HealthQueryService
from spectres.profile.schemas import Sex
from spectres.profile.services import ProfileService


class ProfileHealthContext(BaseModel):
    """Allowlisted demographic, current health, and latest weight values."""

    model_config = ConfigDict(frozen=True)

    birth_date: date | None = None
    sex: Sex | None = None
    height_cm: Decimal | None = None
    daily_step_goal: int | None = None
    daily_calorie_goal_kcal: int | None = None
    stand_goal: int | None = None
    activity_goal_minutes: int | None = None
    weight_kg: Decimal | None = None
    weight_measured_at: datetime | None = None


class UserProfileQueryService:
    """Compose Profile-owned demographics with Core health values."""

    def __init__(self, *, profiles: ProfileService, health: HealthQueryService) -> None:
        """Inject the existing domain services rather than duplicating their queries."""
        self._profiles = profiles
        self._health = health

    def health_context(self, user_id: str) -> ProfileHealthContext:
        """Return one safe composed context without provider integration details."""
        basic = self._profiles.get(user_id)
        health = self._health.health_context(user_id)
        latest_weight = self._health.latest_body_measurement(user_id)
        return ProfileHealthContext(
            birth_date=basic.birth_date if basic is not None else None,
            sex=cast("Sex | None", basic.sex) if basic is not None else None,
            height_cm=health.height_cm if health is not None else None,
            daily_step_goal=health.daily_step_goal if health is not None else None,
            daily_calorie_goal_kcal=health.daily_calorie_goal_kcal if health is not None else None,
            stand_goal=health.stand_goal if health is not None else None,
            activity_goal_minutes=health.activity_goal_minutes if health is not None else None,
            weight_kg=latest_weight.weight_kg if latest_weight is not None else None,
            weight_measured_at=latest_weight.measured_at if latest_weight is not None else None,
        )
