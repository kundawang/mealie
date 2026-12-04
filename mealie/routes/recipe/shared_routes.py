from zipfile import ZipFile

from fastapi import APIRouter, Depends
from pydantic import UUID4
from sqlalchemy.orm.session import Session
from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from mealie.core.dependencies import get_temporary_zip_path
from mealie.core.root_logger import get_logger
from mealie.db.db_setup import generate_session
from mealie.repos.all_repositories import get_repositories
from mealie.routes._base.permissions import not_found
from mealie.schema.recipe import RecipeOut
from mealie.schema.recipe.recipe_image_types import RecipeImageTypes

router = APIRouter()

logger = get_logger()


def get_shared_recipe_or_404(token_id: UUID4, session: Session) -> RecipeOut:
    """Return the recipe behind a share token after enforcing its access policy.

    Exactly one access count is consumed per complete recipe read served through
    this function. Image, timeline and asset requests are served by their own
    media endpoints and never pass through here, so loading a recipe's images or
    re-requesting static resources does not consume uses.

    Every denial — unknown token, expired, actively revoked, or access quota
    exhausted — raises the same opaque 404, so anonymous callers cannot tell why
    a link stopped working and never learn which group/household owns it.
    """
    db = get_repositories(session, group_id=None, household_id=None)

    token_summary = db.recipe_share_tokens.get_one(token_id)
    if token_summary is not None and token_summary.is_expired:
        # Preserve the historical lazy cleanup of expired tokens.
        try:
            db.recipe_share_tokens.delete(token_id)
            session.commit()
        except Exception:
            logger.exception(f"Failed to delete expired token {token_id}")
            session.rollback()
        token_summary = None

    if token_summary is None:
        raise not_found("Token Not Found")

    # Atomic conditional decrement (use_count += 1 gated on remaining quota and
    # expiry). This is the concurrency guard: two visitors racing for the last
    # use can never both be granted. A False result means the token was exhausted
    # by a concurrent read, revoked, or crossed its expiry boundary.
    if not db.recipe_share_tokens.claim_access(token_id):
        raise not_found("Token Not Found")

    return token_summary.recipe


@router.get("/shared/{token_id}", response_model=RecipeOut)
def get_shared_recipe(token_id: UUID4, session: Session = Depends(generate_session)) -> RecipeOut:
    return get_shared_recipe_or_404(token_id, session)


@router.get("/shared/{token_id}/zip", response_class=FileResponse)
def get_shared_recipe_as_zip(token_id: UUID4, session: Session = Depends(generate_session)) -> FileResponse:
    """Get a recipe and its original image as a Zip file"""

    recipe = get_shared_recipe_or_404(token_id, session)
    image_asset = recipe.image_dir.joinpath(RecipeImageTypes.original.value)

    with get_temporary_zip_path(auto_unlink=False) as temp_path:
        with ZipFile(temp_path, "w") as myzip:
            myzip.writestr(f"{recipe.slug}.json", recipe.model_dump_json())

            if image_asset.is_file():
                myzip.write(image_asset, arcname=image_asset.name)

        return FileResponse(
            temp_path, filename=f"{recipe.slug}.zip", background=BackgroundTask(temp_path.unlink, missing_ok=True)
        )
