"""Sending and deleting mail must ask a person on each call.

Claude Code honours _meta["anthropic/requiresUserInteraction"] in every
permission mode, including bypassPermissions, and ignores any value other than
the JSON boolean true. Email bodies are written by outsiders, so an instruction
hidden in one must never send or delete mail without someone agreeing to it.
The prompt shows the tool's arguments, so deletions carry the subject too.
"""

import asyncio
import base64
import os
import sys
from email.message import EmailMessage
from email.policy import SMTP
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from auth.scopes import GMAIL_SEND_SCOPE
from core.server import server
from core.utils import UserInputError
from gmail import gmail_tools

FLAG = "anthropic/requiresUserInteraction"
ASKS = {"send_gmail_message", "delete_gmail_draft", "trash_gmail_messages"}
USER = "user@example.com"


def _unwrap(tool):
    fn = tool.fn if hasattr(tool, "fn") else tool
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


trash = _unwrap(gmail_tools.trash_gmail_messages)
delete_draft = _unwrap(gmail_tools.delete_gmail_draft)
modify = _unwrap(gmail_tools.modify_gmail_message_labels)
batch_modify = _unwrap(gmail_tools.batch_modify_gmail_message_labels)


def _gmail_tools():
    loop = asyncio.new_event_loop()
    try:
        tools = loop.run_until_complete(server.list_tools())
    finally:
        loop.close()
    return {t.name: t for t in tools if "gmail" in t.name}


def _meta(tool):
    return tool.to_mcp_tool().model_dump(by_alias=True).get("_meta") or {}


def test_exactly_the_sending_and_deleting_tools_ask():
    flagged = {name for name, t in _gmail_tools().items() if _meta(t).get(FLAG) is True}
    assert flagged == ASKS


def test_every_tool_holding_the_send_scope_asks():
    for name, tool in _gmail_tools().items():
        fn = getattr(tool, "fn", tool)
        if GMAIL_SEND_SCOPE in getattr(fn, "_required_google_scopes", []):
            assert name in ASKS


def _service(subjects):
    service = Mock()
    messages = service.users().messages()

    def get(userId, id, format, metadataHeaders):
        headers = (
            [] if subjects[id] is None else [{"name": "Subject", "value": subjects[id]}]
        )
        request = Mock()
        request.execute.return_value = {"id": id, "payload": {"headers": headers}}
        return request

    messages.get.side_effect = get
    return service, messages


@pytest.mark.asyncio
async def test_trash_moves_the_messages():
    service, messages = _service({"a": "週報  12/12", "b": None})
    result = await trash(service, USER, {"a": "週報 12/12", "b": ""})
    assert [c.kwargs["id"] for c in messages.trash.call_args_list] == ["a", "b"]
    messages.delete.assert_not_called()
    messages.batchDelete.assert_not_called()
    assert "週報" in result


@pytest.mark.asyncio
async def test_spam_adds_the_label():
    service, messages = _service({"a": "中獎通知"})
    await trash(service, USER, {"a": "中獎通知"}, "spam")
    assert messages.modify.call_args.kwargs["body"]["addLabelIds"] == ["SPAM"]
    messages.trash.assert_not_called()


@pytest.mark.asyncio
async def test_one_wrong_subject_moves_nothing():
    service, messages = _service({"a": "廣告", "b": "合約正本"})
    with pytest.raises(UserInputError, match="合約正本"):
        await trash(service, USER, {"a": "廣告", "b": "廣告"})
    messages.trash.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, gmail_tools.MAX_TRASH_MESSAGES + 1])
async def test_trash_limits_how_many_one_approval_covers(count):
    service, messages = _service({})
    with pytest.raises(UserInputError, match="between 1 and"):
        await trash(service, USER, {str(i): "x" for i in range(count)})
    messages.trash.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["TRASH", "SPAM", "trash"])
async def test_labelling_tools_cannot_delete(label):
    service = Mock()
    with pytest.raises(UserInputError, match="trash_gmail_messages"):
        await modify(service, USER, "a", add_label_ids=["STARRED", label])
    with pytest.raises(UserInputError, match="trash_gmail_messages"):
        await batch_modify(service, USER, message_ids=["a"], add_label_ids=[label])
    with pytest.raises(UserInputError, match="trash_gmail_messages"):
        await batch_modify(service, USER, thread_ids=["t"], add_label_ids=[label])
    service.users.assert_not_called()


@pytest.mark.asyncio
async def test_taking_a_message_out_of_trash_is_still_allowed():
    service = Mock()
    await modify(service, USER, "a", ["INBOX"], ["TRASH"])
    body = service.users().messages().modify.call_args.kwargs["body"]
    assert body == {"addLabelIds": ["INBOX"], "removeLabelIds": ["TRASH"]}


@pytest.mark.asyncio
async def test_draft_is_kept_when_the_subject_shown_was_wrong():
    m = EmailMessage(policy=SMTP)
    m["Subject"] = "合約回覆"
    m.set_content("x")
    service = Mock()
    drafts = service.users().drafts()
    raw = base64.urlsafe_b64encode(m.as_bytes()).decode()
    drafts.get().execute.return_value = {
        "id": "r1",
        "message": {"id": "m1", "raw": raw},
    }
    with pytest.raises(UserInputError, match="合約回覆"):
        await delete_draft(service, USER, "r1", "m1", "測試草稿")
    drafts.delete.assert_not_called()
