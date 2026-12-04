from datetime import datetime
from enum import StrEnum

from pydantic import UUID4, ConfigDict
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.interfaces import LoaderOption

from mealie.db.models.recipe.change_proposal import RecipeChangeProposalModel
from mealie.schema._mealie import MealieModel
from mealie.schema._mealie.mealie_model import MealieOutModel
from mealie.schema.recipe.recipe import RecipeDraft, RecipeOut
from mealie.schema.response.pagination import PaginationBase


class ChangeProposalUser(MealieModel):
    """Minimal embedded user info, defined locally to avoid a schema-package circular import."""

    id: UUID4
    username: str | None = None
    full_name: str | None = None
    model_config = ConfigDict(from_attributes=True)


class ChangeProposalStatus(StrEnum):
    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"
    withdrawn = "withdrawn"
    stale = "stale"
    """The recipe changed after the proposal was submitted, so it can no longer be accepted."""


TERMINAL_STATUSES = {
    ChangeProposalStatus.accepted,
    ChangeProposalStatus.rejected,
    ChangeProposalStatus.withdrawn,
    ChangeProposalStatus.stale,
}


class RecipeChangeProposalCreate(MealieModel):
    """A member's proposed full-recipe edit to a locked recipe."""

    recipe_id: UUID4
    proposed_recipe: RecipeDraft
    note: str | None = None


class RecipeChangeProposalSave(MealieModel):
    recipe_id: UUID4
    recipe_version: int
    proposed_recipe: dict
    status: ChangeProposalStatus = ChangeProposalStatus.pending
    note: str | None = None
    user_id: UUID4


class RecipeChangeProposalReview(MealieModel):
    """An admin's decision on a pending proposal."""

    note: str | None = None


class RecipeChangeProposalOut(MealieOutModel):
    id: UUID4
    recipe_id: UUID4
    recipe_version: int
    proposed_recipe: dict
    status: ChangeProposalStatus
    note: str | None = None
    review_note: str | None = None
    user_id: UUID4
    user: ChangeProposalUser
    reviewed_by_id: UUID4 | None = None
    reviewed_by: ChangeProposalUser | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def loader_options(cls) -> list[LoaderOption]:
        return [
            joinedload(RecipeChangeProposalModel.user),
            joinedload(RecipeChangeProposalModel.reviewed_by),
        ]


class RecipeChangeProposalPagination(PaginationBase):
    items: list[RecipeChangeProposalOut]


class RecipeChangeFieldDiff(MealieModel):
    """One top-level recipe field whose value differs between the official and proposed recipes."""

    field: str
    current: object | None = None
    proposed: object | None = None


class RecipeChangeProposalDiff(MealieOutModel):
    """The materials an admin reviews: the live recipe, the proposal, and a flattened field diff."""

    proposal: RecipeChangeProposalOut
    current_recipe: RecipeOut
    diffs: list[RecipeChangeFieldDiff]
    is_stale: bool
