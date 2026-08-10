"""Dashboard fan-out socket.

One queue per connected client. The relay pushes with put_nowait; a task per client
drains its own queue. Nothing in the audio path ever waits on a browser.
"""

import asyncio
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend import state

log = logging.getLogger("akira.dashboard")
router = APIRouter()

# Deep enough to ride out a slow browser, shallow enough that a dead one is noticed.
QUEUE_SIZE = 256


@router.websocket("/ws/dashboard/{call_id}")
async def dashboard(ws: WebSocket, call_id: str):
    await ws.accept()

    call = state.get(call_id)
    if call is None:
        await ws.send_text(json.dumps({"kind": "error", "message": f"unknown call {call_id}"}))
        await ws.close()
        return

    queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
    call.subscribers.append(queue)
    log.info("dashboard connected to %s (%d total)", call_id, len(call.subscribers))

    try:
        # Replay what already happened so a late-joining browser is not blank.
        await ws.send_text(
            json.dumps({"kind": "snapshot", "call": call.public()})
        )

        while True:
            message = await queue.get()
            await ws.send_text(json.dumps(message))

    except WebSocketDisconnect:
        log.info("dashboard disconnected from %s", call_id)
    except Exception:
        log.exception("dashboard socket error")
    finally:
        if queue in call.subscribers:
            call.subscribers.remove(queue)
