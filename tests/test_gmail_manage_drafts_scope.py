"""
Tests for the gmail.drafts scope and the gmail "manage_drafts" level.

gmail.drafts lets an app create, read, update and delete drafts. Google's
one-line description of it also says "send", but drafts.send and messages.send
reject it, so the level gives an agent full control of drafts while sending
stays with the human. Adding it must not change what any other level requests.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from auth.permissions import (  # noqa: E402
    get_allowed_scopes_set,
    get_scopes_for_permission,
    parse_permissions_arg,
    set_permissions,
)
from auth.scopes import (  # noqa: E402
    GMAIL_COMPOSE_SCOPE,
    GMAIL_DRAFTS_CREATE_SCOPE,
    GMAIL_DRAFTS_SCOPE,
    GMAIL_MODIFY_SCOPE,
    GMAIL_READONLY_SCOPE,
    GMAIL_SEND_SCOPE,
    has_required_scopes,
)
from auth.service_decorator import _widen_gmail_drafts_scope_for_dwd  # noqa: E402
from gmail import gmail_tools  # noqa: E402

SEND_CAPABLE = {
    GMAIL_COMPOSE_SCOPE,
    GMAIL_SEND_SCOPE,
    GMAIL_MODIFY_SCOPE,
    "https://mail.google.com/",
}
EDIT_TOOLS = ["update_gmail_draft", "delete_gmail_draft"]


@pytest.fixture
def permissions():
    def _set(levels):
        set_permissions(levels)
        return get_allowed_scopes_set()

    yield _set
    set_permissions(None)


def _required(name):
    tool = getattr(gmail_tools, name)
    return set(getattr(getattr(tool, "fn", tool), "_required_google_scopes", []))


def test_scope_url():
    assert GMAIL_DRAFTS_SCOPE == "https://www.googleapis.com/auth/gmail.drafts"


def test_manage_drafts_requests_readonly_and_drafts_only():
    assert set(get_scopes_for_permission("gmail", "manage_drafts")) == {
        GMAIL_READONLY_SCOPE,
        GMAIL_DRAFTS_SCOPE,
    }


@pytest.mark.parametrize(
    "level", ["manage_drafts", "readonly+manage_drafts", "create_drafts+manage_drafts"]
)
def test_manage_drafts_never_requests_a_send_capable_scope(level):
    assert not set(get_scopes_for_permission("gmail", level)) & SEND_CAPABLE


def test_parse_accepts_manage_drafts():
    assert parse_permissions_arg(["gmail:manage_drafts"]) == {"gmail": "manage_drafts"}


def test_create_drafts_is_unchanged_and_cannot_edit(permissions):
    allowed = permissions({"gmail": "create_drafts"})
    assert allowed == {GMAIL_READONLY_SCOPE, GMAIL_DRAFTS_CREATE_SCOPE}
    for name in EDIT_TOOLS:
        assert not _required(name) <= allowed


def test_manage_drafts_gets_every_draft_tool_but_no_send_tool(permissions):
    allowed = permissions({"gmail": "manage_drafts"})
    for name in ["draft_gmail_message", "list_gmail_drafts", *EDIT_TOOLS]:
        assert _required(name) and _required(name) <= allowed
    for name in ["send_gmail_message", "modify_gmail_message_labels"]:
        assert not _required(name) <= allowed


@pytest.mark.parametrize("level", ["drafts", "send", "full"])
def test_compose_levels_get_the_edit_tools(permissions, level):
    allowed = permissions({"gmail": level})
    for name in EDIT_TOOLS:
        assert _required(name) <= allowed


@pytest.mark.parametrize("level", ["readonly", "organize"])
def test_lower_levels_do_not_get_the_edit_tools(permissions, level):
    allowed = permissions({"gmail": level})
    for name in EDIT_TOOLS:
        assert not _required(name) <= allowed


def test_scope_hierarchy():
    assert has_required_scopes([GMAIL_DRAFTS_SCOPE], [GMAIL_DRAFTS_CREATE_SCOPE])
    assert has_required_scopes([GMAIL_COMPOSE_SCOPE], [GMAIL_DRAFTS_SCOPE])
    assert has_required_scopes([GMAIL_MODIFY_SCOPE], [GMAIL_DRAFTS_SCOPE])
    assert not has_required_scopes([GMAIL_DRAFTS_CREATE_SCOPE], [GMAIL_DRAFTS_SCOPE])
    for scope in SEND_CAPABLE:
        assert not has_required_scopes([GMAIL_DRAFTS_SCOPE], [scope])


def test_service_account_mode_requests_compose_for_editing():
    assert _widen_gmail_drafts_scope_for_dwd(
        [GMAIL_DRAFTS_SCOPE], "update_gmail_draft"
    ) == [GMAIL_COMPOSE_SCOPE]
