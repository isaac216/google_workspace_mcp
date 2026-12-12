"""
Granular per-service permission levels.

Each service has named permission levels (cumulative), mapping to a list of
OAuth scopes. The levels for a service are ordered from least to most
permissive — requesting level N implicitly includes all scopes from levels < N.

Usage:
    --permissions gmail:organize drive:readonly

Gmail levels: readonly, create_drafts, manage_drafts, organize, drafts, send, full
Tasks levels: readonly, manage, full
Other services: readonly, full (extensible by adding entries to SERVICE_PERMISSION_LEVELS)

Joining levels with ``+`` (``gmail:readonly+send``) grants only the scopes each
named level adds, without the levels in between.
"""

import logging
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple

from auth.scopes import (
    GMAIL_READONLY_SCOPE,
    GMAIL_LABELS_SCOPE,
    GMAIL_MODIFY_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_DRAFTS_CREATE_SCOPE,
    GMAIL_DRAFTS_SCOPE,
    GMAIL_SEND_SCOPE,
    GMAIL_SETTINGS_BASIC_SCOPE,
    DRIVE_READONLY_SCOPE,
    DRIVE_FILE_SCOPE,
    DRIVE_SCOPE,
    CALENDAR_READONLY_SCOPE,
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_SCOPE,
    DOCS_READONLY_SCOPE,
    DOCS_WRITE_SCOPE,
    SHEETS_READONLY_SCOPE,
    SHEETS_WRITE_SCOPE,
    CHAT_READONLY_SCOPE,
    CHAT_WRITE_SCOPE,
    CHAT_SPACES_SCOPE,
    CHAT_SPACES_READONLY_SCOPE,
    CHAT_MEMBERSHIPS_READONLY_SCOPE,
    FORMS_BODY_SCOPE,
    FORMS_BODY_READONLY_SCOPE,
    FORMS_RESPONSES_READONLY_SCOPE,
    SLIDES_SCOPE,
    SLIDES_READONLY_SCOPE,
    TASKS_SCOPE,
    TASKS_READONLY_SCOPE,
    CONTACTS_SCOPE,
    CONTACTS_READONLY_SCOPE,
    CONTACTS_OTHER_READONLY_SCOPE,
    CUSTOM_SEARCH_SCOPE,
    SCRIPT_PROJECTS_SCOPE,
    SCRIPT_PROJECTS_READONLY_SCOPE,
    SCRIPT_DEPLOYMENTS_SCOPE,
    SCRIPT_DEPLOYMENTS_READONLY_SCOPE,
    SCRIPT_PROCESSES_READONLY_SCOPE,
    SCRIPT_METRICS_SCOPE,
    SCRIPT_EXTERNAL_REQUEST_SCOPE,
    SCRIPT_SCRIPTAPP_SCOPE,
)

logger = logging.getLogger(__name__)

# Ordered permission levels per service.
# Each entry is (level_name, [additional_scopes_at_this_level]).
# Scopes are CUMULATIVE: level N includes all scopes from levels 0..N.
SERVICE_PERMISSION_LEVELS: Dict[str, List[Tuple[str, List[str]]]] = {
    "gmail": [
        ("readonly", [GMAIL_READONLY_SCOPE]),
        ("create_drafts", [GMAIL_DRAFTS_CREATE_SCOPE]),
        ("manage_drafts", [GMAIL_DRAFTS_SCOPE]),
        ("organize", [GMAIL_LABELS_SCOPE, GMAIL_MODIFY_SCOPE]),
        ("drafts", [GMAIL_COMPOSE_SCOPE]),
        ("send", [GMAIL_SEND_SCOPE]),
        ("full", [GMAIL_SETTINGS_BASIC_SCOPE]),
    ],
    "drive": [
        ("readonly", [DRIVE_READONLY_SCOPE]),
        ("full", [DRIVE_SCOPE, DRIVE_FILE_SCOPE]),
    ],
    "calendar": [
        ("readonly", [CALENDAR_READONLY_SCOPE]),
        ("full", [CALENDAR_SCOPE, CALENDAR_EVENTS_SCOPE]),
    ],
    "docs": [
        ("readonly", [DOCS_READONLY_SCOPE, DRIVE_READONLY_SCOPE]),
        ("full", [DOCS_WRITE_SCOPE, DRIVE_READONLY_SCOPE, DRIVE_FILE_SCOPE]),
    ],
    "sheets": [
        ("readonly", [SHEETS_READONLY_SCOPE, DRIVE_READONLY_SCOPE]),
        ("full", [SHEETS_WRITE_SCOPE, DRIVE_READONLY_SCOPE, DRIVE_FILE_SCOPE]),
    ],
    "chat": [
        (
            "readonly",
            [
                CHAT_READONLY_SCOPE,
                CHAT_SPACES_READONLY_SCOPE,
                CHAT_MEMBERSHIPS_READONLY_SCOPE,
                CONTACTS_READONLY_SCOPE,
            ],
        ),
        ("full", [CHAT_WRITE_SCOPE, CHAT_SPACES_SCOPE]),
    ],
    "forms": [
        ("readonly", [FORMS_BODY_READONLY_SCOPE, FORMS_RESPONSES_READONLY_SCOPE]),
        ("full", [FORMS_BODY_SCOPE, FORMS_RESPONSES_READONLY_SCOPE]),
    ],
    "slides": [
        ("readonly", [SLIDES_READONLY_SCOPE]),
        ("full", [SLIDES_SCOPE]),
    ],
    "tasks": [
        ("readonly", [TASKS_READONLY_SCOPE]),
        ("manage", [TASKS_SCOPE]),
        ("full", []),
    ],
    "contacts": [
        ("readonly", [CONTACTS_READONLY_SCOPE, CONTACTS_OTHER_READONLY_SCOPE]),
        ("full", [CONTACTS_SCOPE]),
    ],
    "search": [
        ("readonly", [CUSTOM_SEARCH_SCOPE]),
        ("full", [CUSTOM_SEARCH_SCOPE]),
    ],
    "appscript": [
        (
            "readonly",
            [
                SCRIPT_PROJECTS_READONLY_SCOPE,
                SCRIPT_DEPLOYMENTS_READONLY_SCOPE,
                SCRIPT_PROCESSES_READONLY_SCOPE,
                SCRIPT_METRICS_SCOPE,
                DRIVE_READONLY_SCOPE,
            ],
        ),
        (
            "full",
            [
                SCRIPT_PROJECTS_SCOPE,
                SCRIPT_DEPLOYMENTS_SCOPE,
                SCRIPT_PROCESSES_READONLY_SCOPE,
                SCRIPT_METRICS_SCOPE,
                SCRIPT_EXTERNAL_REQUEST_SCOPE,
                SCRIPT_SCRIPTAPP_SCOPE,
                DRIVE_SCOPE,
            ],
        ),
    ],
}

# Narrow scopes left out of a request that already holds a broader scope covering
# them, so the draft-only levels do not change what the levels above them request
# from Google.
_SUPERSEDED_BY: Dict[str, FrozenSet[str]] = {
    GMAIL_DRAFTS_CREATE_SCOPE: frozenset(
        {GMAIL_DRAFTS_SCOPE, GMAIL_COMPOSE_SCOPE, GMAIL_MODIFY_SCOPE}
    ),
    GMAIL_DRAFTS_SCOPE: frozenset({GMAIL_COMPOSE_SCOPE, GMAIL_MODIFY_SCOPE}),
}

# Tool filtering only: a granted broad scope also satisfies a tool that declares
# the narrow one. gmail.modify is left out on purpose, so the "organize" level
# excludes the draft tools.
_IMPLIED_FOR_TOOL_FILTERING: Dict[str, FrozenSet[str]] = {
    GMAIL_COMPOSE_SCOPE: frozenset({GMAIL_DRAFTS_SCOPE, GMAIL_DRAFTS_CREATE_SCOPE}),
    GMAIL_DRAFTS_SCOPE: frozenset({GMAIL_DRAFTS_CREATE_SCOPE}),
}


def _drop_superseded(scopes: Iterable[str]) -> List[str]:
    """Return the scopes sorted, without those a broader one among them covers."""
    present = set(scopes)
    return sorted(
        scope
        for scope in present
        if not _SUPERSEDED_BY.get(scope, frozenset()) & present
    )


# Actions denied at specific permission levels.
# Maps service -> level -> frozenset of denied action names.
# Levels not listed here (or services without entries) deny nothing.
SERVICE_DENIED_ACTIONS: Dict[str, Dict[str, FrozenSet[str]]] = {
    "gmail": {
        "create_drafts": frozenset({"update_draft"}),
    },
    "tasks": {
        "manage": frozenset({"delete", "clear_completed"}),
    },
}


def is_action_denied(service: str, action: str) -> bool:
    """Check whether *action* is denied for *service* under current permissions.

    Returns ``False`` when granular permissions mode is not active, when the
    service has no permission entry, or when the configured level does not
    deny the action. A ``+`` union uses the denials of its highest level.
    """
    if _PERMISSIONS is None:
        return False
    level = _PERMISSIONS.get(service)
    if level is None:
        return False
    if "+" in level:
        level = max(level.split("+"), key=get_valid_levels(service).index)
    denied = SERVICE_DENIED_ACTIONS.get(service, {}).get(level, frozenset())
    return action in denied


# Module-level state: parsed --permissions config
# Dict mapping service_name -> level_name, e.g. {"gmail": "organize"}
_PERMISSIONS: Optional[Dict[str, str]] = None


def set_permissions(permissions: Optional[Dict[str, str]]) -> None:
    """Set granular permissions from parsed --permissions argument."""
    global _PERMISSIONS
    _PERMISSIONS = permissions
    if permissions is not None:
        # Debug level: the startup screen lists the per-service levels.
        logger.debug("Granular permissions set: %s", permissions)


def get_permissions() -> Optional[Dict[str, str]]:
    """Return current permissions dict, or None if not using granular mode."""
    return _PERMISSIONS


def is_permissions_mode() -> bool:
    """Check if granular permissions mode is active."""
    return _PERMISSIONS is not None


def get_scopes_for_permission(service: str, level: str) -> List[str]:
    """
    Get scopes for a service at a given permission level.

    Returns all scopes up to and including the named level, or only the named
    levels' own scopes for a ``+`` union.
    Raises ValueError if service or level is unknown.
    """
    if "+" in level:
        return get_scopes_for_union(service, level.split("+"))

    levels = SERVICE_PERMISSION_LEVELS.get(service)
    if levels is None:
        raise ValueError(f"Unknown service: '{service}'")

    cumulative: List[str] = []
    found = False
    for level_name, level_scopes in levels:
        cumulative.extend(level_scopes)
        if level_name == level:
            found = True
            break

    if not found:
        valid = [name for name, _ in levels]
        raise ValueError(
            f"Unknown permission level '{level}' for service '{service}'. "
            f"Valid levels: {valid}"
        )

    return _drop_superseded(cumulative)


def _scopes_added_by(service: str, levels: Iterable[str]) -> set[str]:
    """Get only the scopes each named level adds. Raises ValueError if any is unknown."""
    service_levels = SERVICE_PERMISSION_LEVELS.get(service)
    if service_levels is None:
        raise ValueError(f"Unknown service: '{service}'")
    requested = set(levels)
    if not requested:
        raise ValueError(f"Empty level set for service '{service}'")

    additive_scopes = dict(service_levels)
    unknown = sorted(requested.difference(additive_scopes))
    if unknown:
        raise ValueError(
            f"Unknown permission level '{unknown[0]}' for service '{service}'. "
            f"Valid levels: {list(additive_scopes)}"
        )

    return {scope for level in requested for scope in additive_scopes[level]}


def get_scopes_for_union(service: str, levels: Iterable[str]) -> List[str]:
    """Get the scopes to request for a union. Raises ValueError if a level is unknown."""
    return _drop_superseded(_scopes_added_by(service, levels))


def get_all_permission_scopes() -> List[str]:
    """
    Get the combined scopes for all services at their configured permission levels.

    Only meaningful when is_permissions_mode() is True.
    """
    if _PERMISSIONS is None:
        return []

    all_scopes: set[str] = set()
    for service, level in _PERMISSIONS.items():
        all_scopes.update(get_scopes_for_permission(service, level))
    return list(all_scopes)


def get_allowed_scopes_set() -> Optional[set[str]]:
    """
    Get the set of allowed scopes under permissions mode (for tool filtering).

    Returns None if permissions mode is not active.
    """
    if _PERMISSIONS is None:
        return None
    allowed = set(get_all_permission_scopes())
    for service, level in _PERMISSIONS.items():
        # A level named in a union keeps its tools even when a broader scope in
        # the same union replaced its scope in the request.
        if "+" in level:
            allowed |= _scopes_added_by(service, level.split("+"))
    for broad, narrow in _IMPLIED_FOR_TOOL_FILTERING.items():
        if broad in allowed:
            allowed |= narrow
    return allowed


def get_valid_levels(service: str) -> List[str]:
    """Get valid permission level names for a service."""
    levels = SERVICE_PERMISSION_LEVELS.get(service)
    if levels is None:
        return []
    return [name for name, _ in levels]


def parse_permissions_arg(permissions_list: List[str]) -> Dict[str, str]:
    """
    Parse --permissions arguments like ["gmail:organize", "drive:full"] or
    ["gmail:readonly+send"].

    Returns dict mapping service -> level.
    Raises ValueError on parse errors (unknown service, invalid level, bad format).
    """
    result: Dict[str, str] = {}
    for entry in permissions_list:
        if ":" not in entry:
            raise ValueError(
                f"Invalid permission format: '{entry}'. "
                f"Expected 'service:level' (e.g., 'gmail:organize', 'drive:readonly')"
            )
        service, level = entry.split(":", 1)
        if service in result:
            raise ValueError(f"Duplicate service in permissions: '{service}'")
        if service not in SERVICE_PERMISSION_LEVELS:
            raise ValueError(
                f"Unknown service: '{service}'. "
                f"Valid services: {sorted(SERVICE_PERMISSION_LEVELS.keys())}"
            )
        valid = get_valid_levels(service)
        parts = level.split("+")
        if len(parts) > 1 and not all(parts):
            raise ValueError(
                f"Invalid union spec for service '{service}': '{level}'. "
                f"Expected non-empty level names separated by '+' "
                f"(e.g., 'gmail:readonly+send')"
            )
        for part in parts:
            if part not in valid:
                raise ValueError(
                    f"Unknown level '{part}' for service '{service}'. "
                    f"Valid levels: {valid}"
                )
        result[service] = level
    return result
