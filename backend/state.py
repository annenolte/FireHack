"""One CallSession per call, held in memory. No database, this is a hackathon."""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CallSession:
    call_id: str
    to_number: str
    goal: str = ""

    # Filled in once Twilio tells us about them.
    call_sid: str | None = None
    stream_sid: str | None = None

    status: str = "created"
    created_at: float = field(default_factory=time.time)

    # Pre-call research: who we meant to call and what leverage we found.
    brief: dict[str, Any] = field(default_factory=dict)

    # Rolling debug log. Handy at every stage, cheap to keep.
    events: list[dict[str, Any]] = field(default_factory=list)

    # Guards every mutation below. Races here surface as garbled audio.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    # One queue per connected dashboard client. Written to with put_nowait and never
    # awaited: a slow browser must not be able to stall the audio relay.
    subscribers: list[asyncio.Queue] = field(default_factory=list)

    def publish(self, kind: str, **data: Any) -> None:
        """Fan out to dashboards without touching the event log. Never blocks."""
        message = {"t": round(time.time() - self.created_at, 3), "kind": kind, **data}
        for queue in self.subscribers:
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                # Drop rather than stall. A dashboard that cannot keep up loses
                # frames; the phone call does not.
                pass

    def log(self, kind: str, **data: Any) -> None:
        """Record on the call and fan out to dashboards."""
        self.events.append({"t": round(time.time() - self.created_at, 3), "kind": kind, **data})
        self.publish(kind, **data)

    def public(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "to_number": self.to_number,
            "goal": self.goal,
            "call_sid": self.call_sid,
            "stream_sid": self.stream_sid,
            "status": self.status,
            "created_at": self.created_at,
            "brief": self.brief,
            "events": self.events[-50:],
        }


_by_call_id: dict[str, CallSession] = {}
_by_call_sid: dict[str, str] = {}


def create(to_number: str, goal: str = "") -> CallSession:
    call_id = uuid.uuid4().hex[:12]
    session = CallSession(call_id=call_id, to_number=to_number, goal=goal)
    _by_call_id[call_id] = session
    return session


def get(call_id: str) -> CallSession | None:
    return _by_call_id.get(call_id)


def get_by_sid(call_sid: str) -> CallSession | None:
    call_id = _by_call_sid.get(call_sid)
    return _by_call_id.get(call_id) if call_id else None


def bind_sid(session: CallSession, call_sid: str) -> None:
    session.call_sid = call_sid
    _by_call_sid[call_sid] = session.call_id


def all_sessions() -> list[CallSession]:
    return list(_by_call_id.values())
