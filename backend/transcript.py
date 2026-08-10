"""Write a markdown transcript when a call ends.

One file per call plus an appended master log, so a run can be reviewed later or used
as training data. Called from the bridge teardown, never from the audio path.
"""

import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from backend import state

log = logging.getLogger("akira.transcript")

LOG_DIR = Path(__file__).resolve().parent.parent / "call_logs"
MASTER = LOG_DIR / "all_calls.md"

# Events that belong in a readable transcript, in the order they happened.
SPOKEN = {"agent_said", "rep_said"}


def render(call: state.CallSession) -> str:
    started = datetime.fromtimestamp(call.created_at, timezone.utc).astimezone()
    duration = time.time() - call.created_at

    lines = [
        f"## Call {call.call_id}",
        "",
        f"- **When:** {started:%Y-%m-%d %H:%M:%S %Z}",
        f"- **To:** {call.to_number}",
        f"- **Goal:** {call.goal or '(none)'}",
        f"- **Status:** {call.status}",
        f"- **Duration:** {duration:.0f}s",
        f"- **Twilio SID:** {call.call_sid or '(none)'}",
        "",
        "### Transcript",
        "",
    ]

    spoken = [e for e in call.events if e["kind"] in SPOKEN and (e.get("text") or "").strip()]
    if not spoken:
        lines.append("_No speech recorded._")
    else:
        for event in spoken:
            who = "Akira" if event["kind"] == "agent_said" else "them"
            lines.append(f"**{who}** ({event['t']:.1f}s): {event['text'].strip()}")
            lines.append("")

    tool_calls = [e for e in call.events if e["kind"] == "tool_call"]
    barge_ins = [e for e in call.events if e["kind"] == "barge_in"]

    if tool_calls:
        lines += ["### Tool calls", ""]
        for event in tool_calls:
            lines.append(f"- `{event['t']:.1f}s` **{event.get('name')}** `{event.get('arguments')}`")
        lines.append("")

    lines += [
        "### Signals",
        "",
        f"- Turns: {len(spoken)}",
        f"- Barge-ins: {len(barge_ins)}"
        + (
            f" (truncated at {', '.join(str(e.get('audio_end_ms')) + 'ms' for e in barge_ins)})"
            if barge_ins
            else ""
        ),
        f"- Tool calls: {len(tool_calls)}",
        "",
        "---",
        "",
    ]
    return "\n".join(lines)


def write(call: state.CallSession) -> Path | None:
    """Write per-call and master logs. Never raises -- a failed write must not affect
    the call, which has already ended by the time this runs."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        body = render(call)

        stamp = datetime.fromtimestamp(call.created_at).strftime("%Y%m%d-%H%M%S")
        path = LOG_DIR / f"{stamp}-{call.call_id}.md"
        path.write_text(body)

        if not MASTER.exists():
            MASTER.write_text("# Akira call log\n\nEvery call, newest appended at the end.\n\n---\n\n")
        with MASTER.open("a") as handle:
            handle.write(body)

        log.info("transcript written: %s", path.name)
        return path
    except Exception:
        log.exception("could not write transcript for %s", call.call_id)
        return None
