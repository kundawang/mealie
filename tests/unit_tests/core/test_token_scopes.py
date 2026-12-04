import pytest

from mealie.core.token_scopes import (
    DENY_REQUIREMENT,
    REQUIREMENT_ANY,
    TokenScope,
    normalize_scopes,
    resolve_requirement,
    scope_covers,
    unrestricted_scopes,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("recipes:read", ["recipes:read"]),
        ("recipes:write", ["recipes:write"]),
        ("recipe:read", ["recipes:read"]),
        ("recipe:write", ["recipes:write"]),
        ("RECIPES_READ", ["recipes:read"]),
        ("recipes_read", ["recipes:read"]),
        ("recipes.read", ["recipes:read"]),
        ("recipes.write", ["recipes:write"]),
        ("recipe-read", ["recipes:read"]),
        ("read:recipes", ["recipes:read"]),
        ("recipes:readonly", ["recipes:read"]),
        ("shopping-lists:write", ["shopping-lists:write"]),
        ("shopping-list:write", ["shopping-lists:write"]),
        ("shopping_lists_write", ["shopping-lists:write"]),
        ("shopping:read", ["shopping-lists:read"]),
        ("meal-plan:read", ["meal-plans:read"]),
        ("meal_plans:write", ["meal-plans:write"]),
        ("users:manage", ["users:manage"]),
        ("admin:manage", ["admin:manage"]),
        ("*", ["*"]),
        ("all", ["*"]),
    ],
)
def test_normalize_scope_aliases(raw: str, expected: list[str]):
    assert normalize_scopes([raw]) == expected


def test_normalize_scopes_deduplicates_and_preserves_order():
    assert normalize_scopes(["recipes:write", "recipe:write", "recipes:read"]) == ["recipes:write", "recipes:read"]


def test_wildcard_dominates_other_scopes():
    assert normalize_scopes(["recipes:read", "*"]) == ["*"]
    assert unrestricted_scopes(["*"]) is True
    assert unrestricted_scopes([]) is True
    assert unrestricted_scopes(None) is True
    assert unrestricted_scopes(["recipes:read"]) is False


def test_unknown_scope_raises():
    from mealie.core.token_scopes import UnknownTokenScope

    with pytest.raises(UnknownTokenScope):
        normalize_scopes(["not-a-scope"])


def test_write_scope_implies_read():
    granted = frozenset({TokenScope.RECIPES_WRITE.value})
    assert scope_covers(granted, TokenScope.RECIPES_READ.value)
    assert scope_covers(granted, TokenScope.RECIPES_WRITE.value)
    assert not scope_covers(granted, TokenScope.SHOPPING_LISTS_READ.value)

    shopping = frozenset({TokenScope.SHOPPING_LISTS_WRITE.value})
    assert scope_covers(shopping, TokenScope.SHOPPING_LISTS_READ.value)
    assert not scope_covers(shopping, TokenScope.RECIPES_READ.value)

    read_only = frozenset({TokenScope.RECIPES_READ.value})
    assert not scope_covers(read_only, TokenScope.RECIPES_WRITE.value)


@pytest.mark.parametrize(
    "method,path,expected",
    [
        ("GET", "/api/recipes", TokenScope.RECIPES_READ.value),
        ("POST", "/api/recipes", TokenScope.RECIPES_WRITE.value),
        ("PATCH", "/api/recipes", TokenScope.RECIPES_WRITE.value),
        ("GET", "/api/recipes/some-slug", TokenScope.RECIPES_READ.value),
        ("POST", "/api/recipes/some-slug/duplicate", TokenScope.RECIPES_WRITE.value),
        ("DELETE", "/api/recipes/some-slug", TokenScope.RECIPES_WRITE.value),
        ("GET", "/api/organizers/categories", TokenScope.RECIPES_READ.value),
        ("POST", "/api/organizers/tags", TokenScope.RECIPES_WRITE.value),
        ("GET", "/api/foods", TokenScope.RECIPES_READ.value),
        ("POST", "/api/foods/merge", TokenScope.RECIPES_WRITE.value),
        ("GET", "/api/households/shopping/lists", TokenScope.SHOPPING_LISTS_READ.value),
        ("POST", "/api/households/shopping/lists", TokenScope.SHOPPING_LISTS_WRITE.value),
        ("POST", "/api/households/shopping/items", TokenScope.SHOPPING_LISTS_WRITE.value),
        (
            "POST",
            "/api/households/shopping/lists/123/recipe/456",
            TokenScope.SHOPPING_LISTS_WRITE.value,
        ),
        ("GET", "/api/households/mealplans/today", TokenScope.MEAL_PLANS_READ.value),
        ("POST", "/api/households/mealplans/random", TokenScope.MEAL_PLANS_WRITE.value),
        ("GET", "/api/admin/users", TokenScope.ADMIN_MANAGE.value),
        ("DELETE", "/api/admin/users/98d3c1aa-8b9e-42d2-bcd5-6edbcb771216", TokenScope.ADMIN_MANAGE.value),
        ("POST", "/api/admin/backups", TokenScope.ADMIN_MANAGE.value),
        ("GET", "/api/admin/email", TokenScope.ADMIN_MANAGE.value),
        ("DELETE", "/api/groups/members/someone", TokenScope.GROUPS_MANAGE.value),
        ("PUT", "/api/households/permissions", TokenScope.HOUSEHOLDS_MANAGE.value),
        ("POST", "/api/households/invitations", TokenScope.HOUSEHOLDS_MANAGE.value),
        ("GET", "/api/households/webhooks", TokenScope.HOUSEHOLDS_MANAGE.value),
        ("POST", "/api/users/api-tokens", TokenScope.TOKENS_MANAGE.value),
        ("DELETE", "/api/users/api-tokens/7", TokenScope.TOKENS_MANAGE.value),
        ("GET", "/api/users/api-tokens/scopes", REQUIREMENT_ANY),
        ("GET", "/api/users/self", TokenScope.USERS_READ.value),
        ("PUT", "/api/users/password", TokenScope.USERS_MANAGE.value),
        ("POST", "/api/users/register", DENY_REQUIREMENT),
        ("POST", "/api/auth/token", DENY_REQUIREMENT),
        ("GET", "/api/explore/groups/demo/recipes", REQUIREMENT_ANY),
        ("GET", "/api/app/about", REQUIREMENT_ANY),
        ("POST", "/api/parser/ingredients", TokenScope.RECIPES_WRITE.value),
        ("GET", "/api/some/future/route", DENY_REQUIREMENT),
    ],
)
def test_route_policy(method: str, path: str, expected: str | None):
    assert resolve_requirement(method, path) == expected


def test_every_headline_scope_is_in_catalog():
    from mealie.core.token_scopes import SCOPE_CATALOG

    keys = {definition.key for definition in SCOPE_CATALOG}
    assert {
        TokenScope.RECIPES_READ.value,
        TokenScope.RECIPES_WRITE.value,
        TokenScope.SHOPPING_LISTS_WRITE.value,
    }.issubset(keys)
