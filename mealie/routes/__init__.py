from fastapi import APIRouter, Depends

from mealie.core.dependencies import enforce_api_token_scopes

from . import (
    admin,
    app,
    auth,
    comments,
    explore,
    groups,
    households,
    organizers,
    parser,
    recipe,
    shared,
    unit_and_foods,
    users,
    validators,
)

# The scope guard runs for every API request. It is a no-op for session auth and
# legacy full-access tokens; scoped long-lived tokens are checked against the
# route policy in mealie.core.token_scopes on every request.
router = APIRouter(prefix="/api", dependencies=[Depends(enforce_api_token_scopes)])

router.include_router(app.router)
router.include_router(auth.router)
router.include_router(users.router)
router.include_router(households.router)
router.include_router(groups.router)
router.include_router(recipe.router)
router.include_router(organizers.router)
router.include_router(shared.router)
router.include_router(comments.router)
router.include_router(parser.router)
router.include_router(unit_and_foods.router)
router.include_router(admin.router)
router.include_router(validators.router)
router.include_router(explore.router)
