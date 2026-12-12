"""The gmail "create_drafts" and "manage_drafts" permission levels.

gmail.drafts.create lets an app create drafts, and gmail.drafts also lets it
read, update and delete them. Neither can send, unlike gmail.compose and
gmail.modify, so under these levels an agent prepares mail and a person sends
it. Adding the levels must not change what any other level requests from Google.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from auth import service_decorator
from auth.permissions import (
    get_allowed_scopes_set,
    get_scopes_for_permission,
    parse_permissions_arg,
    set_permissions,
)
from auth.scopes import (
    GMAIL_COMPOSE_SCOPE,
    GMAIL_LABELS_SCOPE,
    GMAIL_MODIFY_SCOPE,
    GMAIL_READONLY_SCOPE,
    GMAIL_SEND_SCOPE,
    GMAIL_SETTINGS_BASIC_SCOPE,
    has_required_scopes,
)
from core.server import server
from gmail import gmail_tools

USER = "user@example.com"
DRAFTS_CREATE = "https://www.googleapis.com/auth/gmail.drafts.create"
DRAFTS = "https://www.googleapis.com/auth/gmail.drafts"
SEND_CAPABLE = {
    GMAIL_COMPOSE_SCOPE,
    GMAIL_SEND_SCOPE,
    GMAIL_MODIFY_SCOPE,
    "https://mail.google.com/",
}

# What each of these levels requests without the draft-only levels (v2.10.1).
UPSTREAM_LEVELS = {
    "readonly": {GMAIL_READONLY_SCOPE},
    "organize": {GMAIL_READONLY_SCOPE, GMAIL_LABELS_SCOPE, GMAIL_MODIFY_SCOPE},
    "drafts": {
        GMAIL_READONLY_SCOPE,
        GMAIL_LABELS_SCOPE,
        GMAIL_MODIFY_SCOPE,
        GMAIL_COMPOSE_SCOPE,
    },
    "send": {
        GMAIL_READONLY_SCOPE,
        GMAIL_LABELS_SCOPE,
        GMAIL_MODIFY_SCOPE,
        GMAIL_COMPOSE_SCOPE,
        GMAIL_SEND_SCOPE,
    },
    "full": {
        GMAIL_READONLY_SCOPE,
        GMAIL_LABELS_SCOPE,
        GMAIL_MODIFY_SCOPE,
        GMAIL_COMPOSE_SCOPE,
        GMAIL_SEND_SCOPE,
        GMAIL_SETTINGS_BASIC_SCOPE,
    },
    "readonly+send": {GMAIL_READONLY_SCOPE, GMAIL_SEND_SCOPE},
    "readonly+drafts": {GMAIL_READONLY_SCOPE, GMAIL_COMPOSE_SCOPE},
    "organize+drafts": {GMAIL_LABELS_SCOPE, GMAIL_MODIFY_SCOPE, GMAIL_COMPOSE_SCOPE},
}


@pytest.fixture
def allowed_under():
    """Return the scopes tools may declare under a gmail level; reset afterwards."""

    def allowed(level):
        set_permissions({"gmail": level})
        return get_allowed_scopes_set()

    yield allowed
    set_permissions(None)


def _required(name):
    tool = getattr(gmail_tools, name)
    return set(getattr(getattr(tool, "fn", tool), "_required_google_scopes", []))


@pytest.mark.parametrize(
    "level,scope", [("create_drafts", DRAFTS_CREATE), ("manage_drafts", DRAFTS)]
)
def test_level_requests_readonly_and_one_draft_scope(level, scope):
    assert parse_permissions_arg([f"gmail:{level}"]) == {"gmail": level}
    requested = set(get_scopes_for_permission("gmail", level))
    assert requested == {GMAIL_READONLY_SCOPE, scope}


@pytest.mark.parametrize(
    "level",
    [
        "create_drafts",
        "manage_drafts",
        "readonly+create_drafts",
        "readonly+manage_drafts",
        "create_drafts+manage_drafts",
    ],
)
def test_draft_only_levels_never_request_a_scope_that_can_send(level):
    assert not set(get_scopes_for_permission("gmail", level)) & SEND_CAPABLE


@pytest.mark.parametrize("level", sorted(UPSTREAM_LEVELS))
def test_other_levels_request_what_they_did_before(level):
    assert set(get_scopes_for_permission("gmail", level)) == UPSTREAM_LEVELS[level]


def test_scope_hierarchy():
    for broad in (GMAIL_COMPOSE_SCOPE, GMAIL_MODIFY_SCOPE):
        assert has_required_scopes([broad], [DRAFTS, DRAFTS_CREATE])
    assert has_required_scopes([DRAFTS], [DRAFTS_CREATE])
    assert not has_required_scopes([DRAFTS_CREATE], [DRAFTS])
    for scope in SEND_CAPABLE:
        assert not has_required_scopes([DRAFTS, DRAFTS_CREATE], [scope])


@pytest.mark.parametrize(
    "level",
    [
        "create_drafts",
        "manage_drafts",
        "drafts",
        "send",
        "full",
        "readonly+drafts",
        "organize+create_drafts",
        "manage_drafts+organize",
    ],
)
def test_levels_that_include_drafting_keep_the_draft_tool(allowed_under, level):
    assert _required("draft_gmail_message") <= allowed_under(level)


@pytest.mark.parametrize("level", ["readonly", "organize", "readonly+send"])
def test_levels_without_drafting_have_no_draft_tool(allowed_under, level):
    assert not _required("draft_gmail_message") <= allowed_under(level)


_LIST_TOOLS = """
import asyncio, json, sys
import dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False
from fastmcp import Client
import main

async def names():
    async with Client(main.server) as client:
        return [tool.name for tool in await client.list_tools()]

def fake_run(*args, **kwargs):
    print(json.dumps(asyncio.run(names())))
    raise SystemExit(0)

main.server.run = fake_run
sys.argv = ["main.py", "--permissions", sys.argv[1]]
main.main()
"""


@pytest.mark.parametrize("level", ["create_drafts", "manage_drafts"])
def test_the_started_server_offers_drafting_but_no_sending(tmp_path, level):
    # Filtering removes tools from the shared server, so use a fresh interpreter.
    # The throwaway HOME keeps it away from any real credentials.
    result = subprocess.run(
        [sys.executable, "-c", _LIST_TOOLS, f"gmail:{level}"],
        cwd=Path(__file__).resolve().parents[2],
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "GOOGLE_OAUTH_CLIENT_ID": "test-client-id",
            "GOOGLE_OAUTH_CLIENT_SECRET": "test-client-secret",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    tools = set(json.loads(result.stdout.strip().splitlines()[-1]))
    assert {"draft_gmail_message", "search_gmail_messages"} <= tools
    assert not tools & {
        "send_gmail_message",
        "modify_gmail_message_labels",
        "batch_modify_gmail_message_labels",
        "manage_gmail_filter",
    }


def _draft_service(scopes):
    service = Mock()
    service._http.credentials.scopes = scopes
    service.users().settings().sendAs().list().execute.return_value = {"sendAs": []}
    service.users().drafts().create().execute.return_value = {"id": "r-1"}
    service.users.reset_mock()
    return service


@pytest.mark.asyncio
async def test_a_create_only_login_creates_but_does_not_update(call_tool):
    service = _draft_service([GMAIL_READONLY_SCOPE, DRAFTS_CREATE])
    result = await call_tool(
        service, "draft_gmail_message", subject="Hi", body="B", to="a@example.com"
    )
    assert "Draft ID: r-1" in result

    service.users.reset_mock()
    with pytest.raises(ToolError, match="gmail.drafts scope"):
        await call_tool(
            service,
            "draft_gmail_message",
            action="update",
            draft_id="r-1",
            subject="x",
        )
    service.users.assert_not_called()


@pytest.mark.asyncio
async def test_create_drafts_level_refuses_updates_for_a_broader_login(
    call_tool, allowed_under
):
    """An account that signed in under a higher level keeps its broader token."""
    allowed_under("create_drafts")
    service = _draft_service([GMAIL_MODIFY_SCOPE])
    with pytest.raises(ToolError, match="permission level"):
        await call_tool(
            service,
            "draft_gmail_message",
            action="update",
            draft_id="r-1",
            subject="x",
        )
    service.users.assert_not_called()


@pytest.mark.asyncio
async def test_service_account_mode_requests_gmail_compose_for_drafting(monkeypatch):
    """A delegated token carries exactly the scopes requested, and existing Admin
    console allowlists authorize gmail.compose for drafting."""
    requested = []
    service = _draft_service(None)

    def credentials(scopes, subject):
        requested.append(scopes)
        return Mock()

    monkeypatch.setattr(service_decorator, "_ENV_USER_EMAIL", None)
    monkeypatch.setenv("USER_GOOGLE_EMAIL", USER)
    monkeypatch.setattr(service_decorator, "is_service_account_enabled", lambda: True)
    monkeypatch.setattr(
        service_decorator,
        "get_oauth_config",
        lambda: SimpleNamespace(dwd_allowed_domains=[]),
    )
    monkeypatch.setattr(
        service_decorator, "_get_service_account_credentials", credentials
    )
    monkeypatch.setattr(
        service_decorator, "build_google_service", lambda *args: service
    )
    monkeypatch.setattr(
        service_decorator,
        "_get_auth_context",
        AsyncMock(return_value=(None, None, None)),
    )

    async with Client(server) as client:
        await client.call_tool(
            "draft_gmail_message",
            {"user_google_email": USER, "subject": "Hi", "body": "B"},
        )
    assert requested == [[GMAIL_COMPOSE_SCOPE]]
