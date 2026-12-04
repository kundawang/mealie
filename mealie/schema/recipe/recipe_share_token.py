from datetime import UTC, datetime, timedelta

from pydantic import UUID4, ConfigDict, Field, computed_field
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.interfaces import LoaderOption

from mealie.schema._mealie import MealieModel
from mealie.schema._mealie.mealie_model import MealieOutModel

from ...db.models.recipe import RecipeShareTokenModel
from .recipe import RecipeOut


def defaut_expires_at_time() -> datetime:
    return datetime.now(UTC) + timedelta(days=30)


class RecipeShareTokenCreate(MealieModel):
    recipe_id: UUID4
    expires_at: datetime = Field(default_factory=defaut_expires_at_time)
    # Optional maximum number of complete recipe reads the link may serve.
    # None (the default) keeps the historical unlimited-token behavior.
    max_uses: int | None = Field(default=None, ge=1)

    @property
    def is_expired(self) -> bool:
        return self.expires_at < datetime.now(UTC)


class RecipeShareTokenSave(RecipeShareTokenCreate):
    group_id: UUID4


class RecipeShareTokenSummary(RecipeShareTokenSave, MealieOutModel):
    id: UUID4
    created_at: datetime
    # Number of recipe reads already consumed; paired with max_uses to show remaining.
    use_count: int = 0
    model_config = ConfigDict(from_attributes=True)

    @computed_field  # type: ignore[prop-decorator,misc]
    @property
    def remaining_uses(self) -> int | None:
        """Uses left before the token stops serving. None means unlimited."""
        if self.max_uses is None:
            return None
        return max(0, self.max_uses - self.use_count)

    @property
    def is_exhausted(self) -> bool:
        return self.max_uses is not None and self.use_count >= self.max_uses


class RecipeShareTokenOut(RecipeShareTokenSummary):
    recipe: RecipeOut
    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def loader_options(cls) -> list[LoaderOption]:
        # Reuse the recipe's loaders so independent collections are fetched separately,
        # rather than multiplying ingredients, instructions, notes, tags, etc. in one query.
        return [selectinload(RecipeShareTokenModel.recipe).options(*RecipeOut.loader_options())]
