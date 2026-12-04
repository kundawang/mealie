from uuid import UUID

from fastapi import Query
from pydantic import UUID4

from mealie.core import exceptions
from mealie.routes._base import BaseCrudController, controller
from mealie.routes._base.permissions import forbidden, not_found
from mealie.routes._base.routers import MealieCrudRoute, UserAPIRouter
from mealie.schema.recipe.recipe import RecipeOut
from mealie.schema.recipe.recipe_change_proposal import (
    ChangeProposalStatus,
    RecipeChangeProposalCreate,
    RecipeChangeProposalDiff,
    RecipeChangeProposalOut,
    RecipeChangeProposalReview,
)
from mealie.services.recipe.recipe_change_proposal_service import RecipeChangeProposalService

router = UserAPIRouter(route_class=MealieCrudRoute, prefix="/change-proposals")


@controller(router)
class RecipeChangeProposalsController(BaseCrudController):
    @property
    def service(self) -> RecipeChangeProposalService:
        return RecipeChangeProposalService(self.repos, self.user, self.translator)

    def _handle(self, ex: Exception):
        if isinstance(ex, exceptions.PermissionDenied):
            raise forbidden(str(ex))
        if isinstance(ex, exceptions.NoEntryFound):
            raise not_found(str(ex))
        raise ex

    @router.post("", status_code=201, response_model=RecipeChangeProposalOut)
    def create_proposal(self, data: RecipeChangeProposalCreate):
        """Submit a proposed edit to a locked recipe. Only non-owner members use this path."""
        try:
            return self.service.create_proposal(data)
        except Exception as e:
            self._handle(e)

    @router.get("", response_model=list[RecipeChangeProposalOut])
    def get_proposals(
        self,
        recipe_id: UUID4 | None = Query(None),
        status: ChangeProposalStatus | None = Query(None),
    ):
        """List change proposals visible within the caller's group (optionally for one recipe)."""
        try:
            return self.service.get_all(recipe_id, status)
        except Exception as e:
            self._handle(e)

    @router.get("/{proposal_id}", response_model=RecipeChangeProposalOut)
    def get_proposal(self, proposal_id: UUID):
        try:
            return self.service.get_proposal(proposal_id)
        except Exception as e:
            self._handle(e)

    @router.get("/{proposal_id}/diff", response_model=RecipeChangeProposalDiff)
    def get_proposal_diff(self, proposal_id: UUID):
        """Return the live recipe, the proposal, and per-field differences for review."""
        try:
            return self.service.get_diff(proposal_id)
        except Exception as e:
            self._handle(e)

    @router.post("/{proposal_id}/accept", response_model=RecipeOut)
    def accept_proposal(self, proposal_id: UUID, review: RecipeChangeProposalReview):
        """Apply a pending proposal. Re-checks the recipe version and the author's group access."""
        try:
            return self.service.accept_proposal(proposal_id, review)
        except Exception as e:
            self._handle(e)

    @router.post("/{proposal_id}/reject", response_model=RecipeChangeProposalOut)
    def reject_proposal(self, proposal_id: UUID, review: RecipeChangeProposalReview):
        """Reject a pending proposal. The official recipe is unchanged."""
        try:
            return self.service.reject_proposal(proposal_id, review)
        except Exception as e:
            self._handle(e)

    @router.post("/{proposal_id}/withdraw", response_model=RecipeChangeProposalOut)
    def withdraw_proposal(self, proposal_id: UUID):
        """The proposal's author withdraws it. The official recipe is unchanged."""
        try:
            return self.service.withdraw_proposal(proposal_id)
        except Exception as e:
            self._handle(e)
