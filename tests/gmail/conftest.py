"""Fixtures that call the Gmail tools the way an MCP client does."""

from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

import gmail.gmail_tools  # noqa: F401
from auth import service_decorator
from core.server import server

USER = "user@example.com"


@pytest.fixture
def call_tool(monkeypatch):
    """Call a registered tool through the server, replacing only the Google login.

    Argument validation, middleware and every decorator on the tool run, so a
    check that only some layer applies is exercised where a client meets it.
    """

    async def call(service, name, **arguments):
        monkeypatch.setattr(
            service_decorator,
            "_authenticate_service",
            AsyncMock(return_value=(service, USER)),
        )
        async with Client(server) as client:
            result = await client.call_tool(
                name, {"user_google_email": USER, **arguments}
            )
        return result.content[0].text

    return call
