# D:\Python\farsi\bus.py
"""Standard message envelope for the workbench and the answer/learn firewall.

Answer mode never leaves the machine: the user's own questions are answered from
local knowledge only. Learn mode is entered by an explicit user command and may
contact a teacher or an approved reading source, carrying the system's own
knowledge state rather than the user's private text.
"""
from __future__ import annotations

import json
import time
import uuid

from agent.errors import AgentError

VERSION = 1
MODE_ANSWER = "answer"
MODE_LEARN = "learn"
MODES = (MODE_ANSWER, MODE_LEARN)

ACTORS = ("ui", "farsi", "agent", "brain")
STATUSES = ("pending", "ok", "error", "denied")
KINDS = (
    "user_message",
    "reply",
    "think",
    "plan",
    "step",
    "result",
    "verify",
    "approval",
    "error",
    "learn_request",
    "learn_result",
    "web_fetch",
)

NETWORK_KINDS = frozenset({"learn_request", "learn_result", "web_fetch"})
APPROVAL_KINDS = frozenset({"web_fetch"})
MAX_PAYLOAD = 200000


def new_id() -> str:
    return uuid.uuid4().hex


def new_message(sender: str, target: str, kind: str, *,
                payload: dict | None = None, session_id: int | None = None,
                trace_id: str | None = None, mode: str = MODE_ANSWER,
                approved: bool = False) -> dict:
    message = {
        "v": VERSION,
        "id": new_id(),
        "ts": time.time(),
        "session_id": session_id,
        "trace_id": trace_id or new_id(),
        "sender": sender,
        "target": target,
        "kind": kind,
        "mode": mode,
        "approved": bool(approved),
        "status": "pending",
        "payload": dict(payload or {}),
        "error": "",
    }
    validate(message)
    return message


def validate(message: dict) -> None:
    if not isinstance(message, dict):
        raise AgentError("پیام باید یک شیء جیسون باشد")
    if message.get("v") != VERSION:
        raise AgentError("نسخهٔ قالب پیام پشتیبانی نمی‌شود")
    for key in ("id", "trace_id"):
        value = message.get(key)
        if not isinstance(value, str) or len(value) != 32:
            raise AgentError(f"شناسهٔ {key} نامعتبر است")
    if not isinstance(message.get("ts"), (int, float)) or message["ts"] <= 0:
        raise AgentError("زمان پیام نامعتبر است")
    session_id = message.get("session_id")
    if session_id is not None and (not isinstance(session_id, int) or session_id < 1):
        raise AgentError("شناسهٔ نشست نامعتبر است")
    if message.get("sender") not in ACTORS or message.get("target") not in ACTORS:
        raise AgentError("فرستنده یا گیرندهٔ پیام ناشناخته است")
    if message.get("kind") not in KINDS:
        raise AgentError("نوع پیام ناشناخته است")
    if message.get("mode") not in MODES:
        raise AgentError("حالت پیام باید پاسخ یا یادگیری باشد")
    if message.get("status") not in STATUSES:
        raise AgentError("وضعیت پیام نامعتبر است")
    if not isinstance(message.get("approved"), bool):
        raise AgentError("پرچم تأیید باید بله یا خیر باشد")
    payload = message.get("payload")
    if not isinstance(payload, dict):
        raise AgentError("بار پیام باید شیء باشد")
    if len(dumps(message)) > MAX_PAYLOAD:
        raise AgentError("بار پیام بیش از حد بزرگ است")
    if not isinstance(message.get("error"), str):
        raise AgentError("متن خطا باید رشته باشد")


def guard(message: dict) -> None:
    """Refuse network-bound traffic unless learning was explicitly entered."""
    validate(message)
    kind = message["kind"]
    if kind not in NETWORK_KINDS:
        return
    if message["mode"] != MODE_LEARN:
        raise AgentError("در حالت پاسخ هیچ پیام شبکه‌ای اجازه ندارد")
    if kind in APPROVAL_KINDS and not message["approved"]:
        raise AgentError("خواندن از وب به تأیید تو نیاز دارد")


def dumps(message: dict) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"))


def loads(raw: str) -> dict:
    try:
        message = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise AgentError("متن پیام جیسون معتبر نیست") from exc
    validate(message)
    return message


def reply(message: dict, sender: str, kind: str, *,
          payload: dict | None = None, status: str = "ok",
          error: str = "") -> dict:
    """Keep one trace across a whole multi-step task."""
    answer = new_message(
        sender, message["sender"], kind, payload=payload,
        session_id=message.get("session_id"), trace_id=message["trace_id"],
        mode=message["mode"], approved=message["approved"],
    )
    answer["status"] = status
    answer["error"] = str(error)
    validate(answer)
    return answer