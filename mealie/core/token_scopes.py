"""Scope model and per-route policy for limited-scope long-lived API tokens.

Mealie's long-lived API tokens are JWTs whose raw string is stored in
``long_live_tokens`` and matched on every request (see
:func:`mealie.core.dependencies.dependencies.validate_long_live_token`).

A token created without an explicit, non-empty scope list keeps the historical
behavior: it is indistinguishable from a full-access token owned by the same user.
A token carrying one or more canonical scopes is restricted by the policy in this
module. The scope check is an *additional* gate: the normal authentication
dependency still resolves the token's owner and every route's own user-permission
checks (admin flags, ``RequirePermission``, group/household repository scoping)
still run. Effective access is therefore the intersection of the token's scopes
and the user's own permissions -- a scoped token can never do more than its owner
could with a session, and a user's admin rights never bypass a missing scope.

The policy is evaluated server-side from the matched request path/method; clients
never declare which scope a request needs.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

# A rule requirement of ``None`` means the route only needs an authenticated
# principal (or is itself public); any valid token, scoped or not, may reach it.
REQUIREMENT_ANY: str | None = None
# Sentinel returned when a restricted token hits a route with no scope rule.
# Restricted tokens fail closed: unknown API surface is not granted by default.
DENY_REQUIREMENT = "__deny__"

WILDCARD_SCOPE = "*"


class TokenScope(StrEnum):
    """Canonical token scopes. String values are the stable API contract."""

    RECIPES_READ = "recipes:read"
    RECIPES_WRITE = "recipes:write"
    SHOPPING_LISTS_READ = "shopping-lists:read"
    SHOPPING_LISTS_WRITE = "shopping-lists:write"
    MEAL_PLANS_READ = "meal-plans:read"
    MEAL_PLANS_WRITE = "meal-plans:write"
    USERS_READ = "users:read"
    USERS_MANAGE = "users:manage"
    GROUPS_MANAGE = "groups:manage"
    HOUSEHOLDS_MANAGE = "households:manage"
    TOKENS_MANAGE = "tokens:manage"
    ADMIN_MANAGE = "admin:manage"
    # Granting ``*`` (or an equivalent alias) makes a token unrestricted, matching
    # the behavior of legacy tokens. It is accepted for compatibility with clients
    # that model a full-access scope explicitly.
    ALL = WILDCARD_SCOPE


# A write scope implicitly grants the matching read scope.
_SCOPE_IMPLIES: dict[TokenScope, frozenset[TokenScope]] = {
    TokenScope.RECIPES_WRITE: frozenset({TokenScope.RECIPES_READ}),
    TokenScope.SHOPPING_LISTS_WRITE: frozenset({TokenScope.SHOPPING_LISTS_READ}),
    TokenScope.MEAL_PLANS_WRITE: frozenset({TokenScope.MEAL_PLANS_READ}),
}


@dataclass(frozen=True)
class ScopeDefinition:
    key: str
    group: str
    label: str
    description: str
    implies: tuple[str, ...] = ()


# Catalog exposed by ``GET /api/users/api-tokens/scopes`` and rendered by the
# token creation UI. The ``sync`` groups are the scopes the recipe-sync use case
# needs; administration scopes exist for completeness and are intentionally not
# offered as quick picks in the UI.
SCOPE_CATALOG: tuple[ScopeDefinition, ...] = (
    ScopeDefinition(
        TokenScope.RECIPES_READ,
        "recipes",
        "Recipes: read-only",
        "Read recipes, their images and comments, and recipe reference data (categories, tags, tools, foods, units).",
    ),
    ScopeDefinition(
        TokenScope.RECIPES_WRITE,
        "recipes",
        "Recipes: read and write",
        "Create, update, delete and import recipes and recipe content. Includes recipe read access.",
        implies=(TokenScope.RECIPES_READ,),
    ),
    ScopeDefinition(
        TokenScope.SHOPPING_LISTS_READ,
        "shopping",
        "Shopping lists: read-only",
        "Read shopping lists and their items.",
    ),
    ScopeDefinition(
        TokenScope.SHOPPING_LISTS_WRITE,
        "shopping",
        "Shopping lists: read and write",
        "Create, update and delete shopping lists and items. Includes shopping list read access.",
        implies=(TokenScope.SHOPPING_LISTS_READ,),
    ),
    ScopeDefinition(
        TokenScope.MEAL_PLANS_READ,
        "meal-plans",
        "Meal plans: read-only",
        "Read meal plans and their rules.",
    ),
    ScopeDefinition(
        TokenScope.MEAL_PLANS_WRITE,
        "meal-plans",
        "Meal plans: read and write",
        "Create, update and delete meal plans and rules. Includes meal plan read access.",
        implies=(TokenScope.MEAL_PLANS_READ,),
    ),
    ScopeDefinition(
        TokenScope.USERS_READ,
        "administration",
        "Users: read",
        "Read the current user's profile.",
    ),
    ScopeDefinition(
        TokenScope.USERS_MANAGE,
        "administration",
        "Users and accounts: manage",
        "Update accounts and change passwords.",
    ),
    ScopeDefinition(
        TokenScope.GROUPS_MANAGE,
        "administration",
        "Groups and members: manage",
        "Manage groups, members, invitations, labels settings and group preferences.",
    ),
    ScopeDefinition(
        TokenScope.HOUSEHOLDS_MANAGE,
        "administration",
        "Households: manage",
        "Manage households, permissions, webhooks and notifications.",
    ),
    ScopeDefinition(
        TokenScope.TOKENS_MANAGE,
        "administration",
        "API tokens: manage",
        "Create and revoke API tokens. Scoped sync tokens should never hold this scope.",
    ),
    ScopeDefinition(
        TokenScope.ADMIN_MANAGE,
        "administration",
        "Administration: full access",
        "Every admin endpoint, including creating and deleting users and managing groups/households.",
    ),
)

CANONICAL_SCOPES: frozenset[str] = frozenset(scope.key for scope in SCOPE_CATALOG)


class UnknownTokenScope(ValueError):
    """Raised when a token request names a scope the server does not know."""


_WILDCARD_ALIASES = frozenset({"*", "all", "full", "fullaccess", "full-access", "unrestricted", "admin-all"})
_READ_TOKENS = frozenset({"read", "readonly", "ro", "view", "views", "get", "r"})
_WRITE_TOKENS = frozenset(
    {
        "write",
        "writable",
        "rw",
        "readwrite",
        "create",
        "update",
        "delete",
        "mutate",
        "mutation",
        "w",
        "edit",
        "modify",
        "manage",
        "management",
    }
)

_RESOURCE_FAMILIES: tuple[tuple[str, frozenset[str]], ...] = (
    # (canonical resource family, tokens that identify it)
    ("shopping-lists", frozenset({"shopping", "shoppinglist", "shoppinglists"})),
    ("meal-plans", frozenset({"mealplan", "mealplans", "meal", "plan", "plans"})),
    ("cookbooks", frozenset({"cookbook", "cookbooks"})),
    ("recipes", frozenset({"recipe", "recipes"})),
    (
        "reference-data",
        frozenset(
            {
                "category",
                "categories",
                "tag",
                "tags",
                "tool",
                "tools",
                "food",
                "foods",
                "unit",
                "units",
                "label",
                "labels",
                "organizer",
                "organizers",
            }
        ),
    ),
    ("users", frozenset({"user", "users", "member", "members", "account", "accounts"})),
    ("groups", frozenset({"group", "groups"})),
    ("households", frozenset({"household", "households", "home", "homes"})),
    ("tokens", frozenset({"token", "tokens", "apitoken", "apitokens"})),
    ("admin", frozenset({"admin", "administrator", "administrators", "administration"})),
    ("webhooks", frozenset({"webhook", "webhooks"})),
)

_FAMILY_SCOPE: dict[str, tuple[TokenScope, TokenScope]] = {
    # family -> (read scope, write scope); families without a read/write split
    # map both actions to their management scope.
    "recipes": (TokenScope.RECIPES_READ, TokenScope.RECIPES_WRITE),
    "cookbooks": (TokenScope.RECIPES_READ, TokenScope.RECIPES_WRITE),
    "reference-data": (TokenScope.RECIPES_READ, TokenScope.RECIPES_WRITE),
    "shopping-lists": (TokenScope.SHOPPING_LISTS_READ, TokenScope.SHOPPING_LISTS_WRITE),
    "meal-plans": (TokenScope.MEAL_PLANS_READ, TokenScope.MEAL_PLANS_WRITE),
    "users": (TokenScope.USERS_READ, TokenScope.USERS_MANAGE),
    "groups": (TokenScope.GROUPS_MANAGE, TokenScope.GROUPS_MANAGE),
    "households": (TokenScope.HOUSEHOLDS_MANAGE, TokenScope.HOUSEHOLDS_MANAGE),
    "tokens": (TokenScope.TOKENS_MANAGE, TokenScope.TOKENS_MANAGE),
    "admin": (TokenScope.ADMIN_MANAGE, TokenScope.ADMIN_MANAGE),
    "webhooks": (TokenScope.HOUSEHOLDS_MANAGE, TokenScope.HOUSEHOLDS_MANAGE),
}

_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def parse_scope(value: str) -> str:
    """Normalize a client-supplied scope string to a canonical scope key.

    Accepts the canonical ``resource:action`` form as well as common variants
    (singular/plural resources, ``_``/``.``/``-`` separators, ``action:resource``
    ordering and short aliases) so clients and tests using natural naming keep
    working. Unknown scopes raise :class:`UnknownTokenScope`.
    """

    if not isinstance(value, str):  # pragma: no cover - Pydantic guards the type
        raise UnknownTokenScope(f"Invalid API token scope: {value!r}")

    raw = value.strip().lower()
    if not raw:
        raise UnknownTokenScope("API token scopes must be non-empty strings")

    if raw in _WILDCARD_ALIASES:
        return TokenScope.ALL

    tokens = [token for token in _SPLIT_RE.split(raw) if token]
    token_set = frozenset(tokens)
    joined = "".join(tokens)

    if joined in _WILDCARD_ALIASES:
        return TokenScope.ALL

    action_is_write = bool(token_set & _WRITE_TOKENS)
    # Explicit write/management words win; a resource named without an action
    # (e.g. just "recipes") defaults to the least-privilege read scope.
    is_write = action_is_write

    family: str | None = None
    for family_name, markers in _RESOURCE_FAMILIES:
        if token_set & markers or joined in markers:
            family = family_name
            break

    if family is None:
        raise UnknownTokenScope(f"Unknown API token scope: {value!r}")

    read_scope, write_scope = _FAMILY_SCOPE[family]
    return write_scope.value if is_write else read_scope.value


def normalize_scopes(values: Iterable[str] | None) -> list[str]:
    """Validate and canonicalize a scope list, de-duplicating while preserving order."""

    if not values:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    has_wildcard = False
    for value in values:
        scope = parse_scope(value)
        if scope == TokenScope.ALL.value:
            has_wildcard = True
            continue
        if scope not in seen:
            seen.add(scope)
            normalized.append(scope)

    if has_wildcard:
        return [TokenScope.ALL.value]
    return normalized


def unrestricted_scopes(scopes: Iterable[str] | None) -> bool:
    """True when the stored scope list grants the token full access.

    Empty/``None`` is the legacy-token case; an explicit wildcard is equivalent.
    """

    if not scopes:
        return True
    return TokenScope.ALL.value in scopes


def scope_covers(granted: frozenset[str], required: str) -> bool:
    """Whether ``granted`` includes ``required``, honoring read/write implications."""

    if required in granted:
        return True
    for scope_value in granted:
        try:
            scope = TokenScope(scope_value)
        except ValueError:
            continue
        implied = _SCOPE_IMPLIES.get(scope)
        if implied and required in {item.value for item in implied}:
            return True
    return False


@dataclass(frozen=True)
class PolicyRule:
    methods: frozenset[str] | None
    pattern: re.Pattern[str]
    requirement: str | None

    def matches(self, method: str, path: str) -> bool:
        if self.methods is not None and method.upper() not in self.methods:
            return False
        return self.pattern.match(path) is not None


def _compile_pattern(template: str) -> re.Pattern[str]:
    """Compile a path template.

    ``{name}`` matches a single path segment; a literal ``...`` matches any
    number of remaining segments (including none). Everything else is escaped.
    """

    parts = [r"\A"]
    index = 0
    while index < len(template):
        char = template[index]
        if char == "{":
            end = template.index("}", index)
            parts.append(r"[^/]+")
            index = end + 1
        elif template.startswith("...", index):
            parts.append(r".*")
            index += 3
        else:
            parts.append(re.escape(char))
            index += 1
    parts.append(r"\Z")
    return re.compile("".join(parts))


def _rule(methods: frozenset[str] | None, template: str, requirement: str | None) -> PolicyRule:
    return PolicyRule(methods=methods, pattern=_compile_pattern(template), requirement=requirement)


_SAFE = frozenset({"GET", "HEAD", "OPTIONS"})
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Order is significant: the first matching rule wins. Specific routes and
# sensitive domains are declared before broad prefix catch-alls.
POLICY_RULES: tuple[PolicyRule, ...] = (
    # --- Token lifecycle: a scoped token can never mint or revoke tokens ---
    _rule(frozenset({"GET"}), "/api/users/api-tokens/scopes", REQUIREMENT_ANY),
    _rule(None, "/api/users/api-tokens", TokenScope.TOKENS_MANAGE.value),
    _rule(None, "/api/users/api-tokens/{token_id}", TokenScope.TOKENS_MANAGE.value),
    # --- Authentication/registration flows are never used with API tokens ---
    _rule(None, "/api/auth/...", DENY_REQUIREMENT),
    _rule(None, "/api/users/register", DENY_REQUIREMENT),
    _rule(None, "/api/users/forgot-password", DENY_REQUIREMENT),
    _rule(None, "/api/users/reset-password", DENY_REQUIREMENT),
    # --- Administration: accounts, members, groups, households, backups, email ---
    _rule(None, "/api/admin/...", TokenScope.ADMIN_MANAGE.value),
    # --- Current user / account ---
    _rule(frozenset({"GET"}), "/api/users/self", TokenScope.USERS_READ.value),
    _rule(None, "/api/users/password", TokenScope.USERS_MANAGE.value),
    _rule(None, "/api/users/{item_id}", TokenScope.USERS_MANAGE.value),
    _rule(frozenset({"POST"}), "/api/users/{id}/image", TokenScope.USERS_MANAGE.value),
    # Ratings and favorites are recipe-domain data
    _rule(frozenset({"GET"}), "/api/users/self/favorites", TokenScope.RECIPES_READ.value),
    _rule(frozenset({"GET"}), "/api/users/self/ratings", TokenScope.RECIPES_READ.value),
    _rule(frozenset({"GET"}), "/api/users/self/ratings/{recipe_id}", TokenScope.RECIPES_READ.value),
    _rule(frozenset({"GET"}), "/api/users/{id}/favorites", TokenScope.RECIPES_READ.value),
    _rule(
        frozenset({"POST", "DELETE"}),
        "/api/users/{id}/favorites/{slug}",
        TokenScope.RECIPES_WRITE.value,
    ),
    _rule(frozenset({"GET"}), "/api/users/{id}/ratings", TokenScope.RECIPES_READ.value),
    _rule(frozenset({"POST"}), "/api/users/{id}/ratings/{slug}", TokenScope.RECIPES_WRITE.value),
    _rule(None, "/api/users/...", TokenScope.USERS_MANAGE.value),
    # --- Public exploration and app metadata expose only public data ---
    _rule(_SAFE, "/api/explore/...", REQUIREMENT_ANY),
    _rule(_SAFE, "/api/app/...", REQUIREMENT_ANY),
    # --- Recipes (collection + full sub-tree) ---
    _rule(_SAFE, "/api/recipes", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/recipes", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/recipes/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/recipes/...", TokenScope.RECIPES_WRITE.value),
    # --- Top-level comments and shared-recipe links ---
    _rule(_SAFE, "/api/comments", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/comments", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/comments/{item_id}", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/comments/{item_id}", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/shared/recipes", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/shared/recipes", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/shared/recipes/{item_id}", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/shared/recipes/{item_id}", TokenScope.RECIPES_WRITE.value),
    # --- Recipe reference data: categories, tags, tools, foods, units, labels ---
    _rule(_SAFE, "/api/organizers/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/organizers/...", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/foods", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/foods", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/foods/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/foods/...", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/units", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/units", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/units/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/units/...", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/groups/labels", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/groups/labels", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/groups/labels/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/groups/labels/...", TokenScope.RECIPES_WRITE.value),
    _rule(None, "/api/parser/...", TokenScope.RECIPES_WRITE.value),
    # --- Cookbooks and recipe actions live in the recipe domain ---
    _rule(_SAFE, "/api/households/cookbooks", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/households/cookbooks", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/households/cookbooks/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/households/cookbooks/...", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/households/recipe-actions", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/households/recipe-actions", TokenScope.RECIPES_WRITE.value),
    _rule(_SAFE, "/api/households/recipe-actions/...", TokenScope.RECIPES_READ.value),
    _rule(_MUTATING, "/api/households/recipe-actions/...", TokenScope.RECIPES_WRITE.value),
    # --- Shopping lists ---
    _rule(_SAFE, "/api/households/shopping/...", TokenScope.SHOPPING_LISTS_READ.value),
    _rule(_MUTATING, "/api/households/shopping/...", TokenScope.SHOPPING_LISTS_WRITE.value),
    # --- Meal plans ---
    _rule(_SAFE, "/api/households/mealplans", TokenScope.MEAL_PLANS_READ.value),
    _rule(_MUTATING, "/api/households/mealplans", TokenScope.MEAL_PLANS_WRITE.value),
    _rule(_SAFE, "/api/households/mealplans/...", TokenScope.MEAL_PLANS_READ.value),
    _rule(_MUTATING, "/api/households/mealplans/...", TokenScope.MEAL_PLANS_WRITE.value),
    # --- Group and household administration (members, permissions, invitations,
    #     preferences, webhooks, notifications, ...) ---
    _rule(None, "/api/groups/...", TokenScope.GROUPS_MANAGE.value),
    _rule(None, "/api/households/...", TokenScope.HOUSEHOLDS_MANAGE.value),
    # --- Fail closed for any other API route ---
    _rule(None, "/api/...", DENY_REQUIREMENT),
)


def resolve_requirement(method: str, path: str) -> str | None:
    """Return the scope required for ``method``/``path``.

    Returns a canonical scope key, :data:`REQUIREMENT_ANY` (authentication only),
    or :data:`DENY_REQUIREMENT` for routes restricted tokens may not use.
    """

    for rule in POLICY_RULES:
        if rule.matches(method, path):
            return rule.requirement
    return DENY_REQUIREMENT
