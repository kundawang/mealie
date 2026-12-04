from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.orm import Mapped, mapped_column

from mealie.db.models._model_base import BaseMixins, FilterableColumn, SqlAlchemyBase
from mealie.db.models._model_utils.auto_init import auto_init
from mealie.db.models._model_utils.guid import GUID

if TYPE_CHECKING:
    from ..users import User
    from . import RecipeModel


class RecipeChangeProposalModel(SqlAlchemyBase, BaseMixins):
    """A member's proposed edit to a locked recipe, awaiting an admin's review."""

    __tablename__ = "recipe_change_proposals"
    id: FilterableColumn[GUID] = mapped_column(GUID, primary_key=True, default=GUID.generate)

    # Parent recipe; a proposal is always scoped to the recipe's group
    recipe_id: FilterableColumn[GUID] = mapped_column(GUID, sa.ForeignKey("recipes.id"), nullable=False, index=True)
    recipe: Mapped[RecipeModel] = sa.orm.relationship(
        "RecipeModel", back_populates="change_proposals", foreign_keys=[recipe_id]
    )

    group_id: AssociationProxy[GUID] = association_proxy("recipe", "group_id")

    # The recipe's version at the time the proposal was submitted. An accept is only
    # valid while this still matches the live recipe's version; edits in between stale it.
    recipe_version: FilterableColumn[int] = mapped_column(sa.Integer, nullable=False, default=1)

    # The full proposed recipe, serialized from a RecipeDraft
    proposed_recipe: FilterableColumn[dict] = mapped_column(sa.JSON, nullable=False)

    status: FilterableColumn[str] = mapped_column(sa.String, nullable=False, index=True, default="pending")
    note: FilterableColumn[str | None] = mapped_column(sa.String, nullable=True)
    review_note: FilterableColumn[str | None] = mapped_column(sa.String, nullable=True)

    # Member who submitted the proposal
    user_id: FilterableColumn[GUID] = mapped_column(GUID, sa.ForeignKey("users.id"), nullable=False, index=True)
    user: Mapped[User] = sa.orm.relationship(
        "User", back_populates="recipe_change_proposals", single_parent=True, foreign_keys=[user_id]
    )

    # Admin who accepted/rejected the proposal
    reviewed_by_id: FilterableColumn[GUID | None] = mapped_column(
        GUID, sa.ForeignKey("users.id"), nullable=True, index=True
    )
    reviewed_by: Mapped[User | None] = sa.orm.relationship("User", foreign_keys=[reviewed_by_id])
    reviewed_at: FilterableColumn[sa.DateTime | None] = mapped_column(sa.DateTime, nullable=True)

    @auto_init()
    def __init__(self, **_) -> None:
        pass
