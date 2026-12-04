from datetime import UTC, datetime

import sqlalchemy as sa
from pydantic import UUID4

from mealie.db.models.recipe.shared import RecipeShareTokenModel
from mealie.schema.recipe.recipe_share_token import RecipeShareTokenOut

from .repository_generic import GroupRepositoryGeneric


class RepositoryRecipeShareTokens(GroupRepositoryGeneric[RecipeShareTokenOut, RecipeShareTokenModel]):
    """Share tokens with atomic access-count enforcement."""

    def claim_access(self, token_id: UUID4) -> bool:
        """Atomically reserve one complete recipe read for a share token.

        The conditional ``UPDATE`` is the single source of truth for the access
        limit. It increments ``use_count`` only when the row:

        * still exists (revocation deletes the row),
        * has not passed ``expires_at``, and
        * is unlimited (``max_uses IS NULL``) or still has uses left
          (``use_count < max_uses``).

        The update is atomic and takes a row lock, so concurrent callers on both
        SQLite and PostgreSQL can never collectively consume more than
        ``max_uses``: only the call whose ``WHERE`` matches gets ``rowcount == 1``.

        Returns ``True`` when this call consumed one use and the recipe may be
        served, ``False`` when the token is missing, expired, revoked, or its
        quota is exhausted.
        """
        # The column is a naive UTC DateTime (see NaiveDateTime), so bind naive UTC.
        now = datetime.now(UTC).replace(tzinfo=None)

        statement = (
            sa.update(RecipeShareTokenModel)
            .where(RecipeShareTokenModel.id == token_id)
            .where(RecipeShareTokenModel.expires_at > now)
            .where(
                sa.or_(
                    RecipeShareTokenModel.max_uses.is_(None),
                    RecipeShareTokenModel.use_count < RecipeShareTokenModel.max_uses,
                )
            )
            .values(use_count=RecipeShareTokenModel.use_count + 1)
        )

        result = self.session.execute(statement)
        self.session.commit()

        return result.rowcount == 1
