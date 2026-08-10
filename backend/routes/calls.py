"""Call lifecycle: place a call, serve TwiML, take status callbacks, hang up."""

import asyncio
import logging

from fastapi import APIRouter, Form, HTTPException, Request, Response
from pydantic import BaseModel
from twilio.rest import Client

from backend import config, state
from backend.research import brief

log = logging.getLogger("akira.calls")
router = APIRouter()

_client: Client | None = None


def twilio_client() -> Client:
    global _client
    if _client is None:
        _client = Client(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
    return _client


class CreateCallRequest(BaseModel):
    # Omit `to` and akira researches which company to call and looks up their number.
    to: str = ""
    goal: str = ""
    # "say"  static TwiML, no stream            (Stage 1)
    # "echo" media stream echoed back, no AI    (Stage 2)
    # "ai"   media stream bridged to Realtime   (Stage 3+)
    mode: str = "ai"


@router.post("/calls")
async def create_call(body: CreateCallRequest):
    missing = config.missing_twilio()
    if missing:
        raise HTTPException(503, f"Missing config: {', '.join(missing)}")
    if body.mode not in ("say", "echo", "ai"):
        raise HTTPException(400, "mode must be 'say', 'echo' or 'ai'")

    session = state.create(to_number=body.to, goal=body.goal)

    # Research runs here, before the call is placed -- never during it. It takes 45-75s,
    # so it is skipped when a number is given explicitly: that path dials immediately.
    needs_research = body.goal and not body.to
    researched = await brief.research(body.goal) if needs_research else {"ok": False}
    session.brief = researched

    destination = body.to or (researched.get("phone") or "")
    if not destination:
        raise HTTPException(
            422, "no number given and research could not find one; pass `to` explicitly"
        )

    if config.FORCE_TO_NUMBER:
        log.info(
            "FORCE_TO_NUMBER set: redirecting %s -> %s", destination, config.FORCE_TO_NUMBER
        )
        session.log("redirected", researched=destination, dialing=config.FORCE_TO_NUMBER)
        destination = config.FORCE_TO_NUMBER

    session.to_number = destination

    call = await asyncio.to_thread(
        lambda: twilio_client().calls.create(
            to=destination,
            from_=config.TWILIO_PHONE_NUMBER,
            url=config.https_url(f"/twiml/voice?call_id={session.call_id}&mode={body.mode}"),
            method="POST",
            status_callback=config.https_url(f"/twiml/status?call_id={session.call_id}"),
            status_callback_method="POST",
            status_callback_event=["initiated", "ringing", "answered", "completed"],
        )
    )

    async with session.lock:
        state.bind_sid(session, call.sid)
        session.status = "dialing"
        session.log("dialed", call_sid=call.sid, mode=body.mode)

    log.info("placed call %s -> %s (call_id=%s)", call.sid, body.to, session.call_id)
    return session.public()


@router.post("/dev/calls")
async def create_dev_call(body: CreateCallRequest):
    """Create a CallSession without dialing anything.

    Lets scripts/fake_twilio.py exercise the ai bridge end to end for free. Realtime
    audio runs about $4.61/hr of output, and debugging against real calls burns it fast.
    """
    session = state.create(to_number=body.to or "+10000000000", goal=body.goal)
    session.log("dev_session")
    return session.public()


@router.get("/calls/{call_id}")
async def get_call(call_id: str):
    session = state.get(call_id)
    if not session:
        raise HTTPException(404, "unknown call_id")
    return session.public()


@router.get("/calls")
async def list_calls():
    return [s.public() for s in state.all_sessions()]


@router.post("/calls/{call_id}/hangup")
async def hangup(call_id: str):
    """Kill switch. Must go through the Twilio REST API, not by closing our socket."""
    session = state.get(call_id)
    if not session:
        raise HTTPException(404, "unknown call_id")
    if not session.call_sid:
        raise HTTPException(409, "call has no Twilio SID yet")

    await asyncio.to_thread(
        lambda: twilio_client().calls(session.call_sid).update(status="completed")
    )
    async with session.lock:
        session.status = "killed"
        session.log("killed")
    return {"ok": True, "call_id": call_id}


@router.post("/twiml/voice")
async def twiml_voice(request: Request):
    """Twilio fetches this when the callee answers."""
    call_id = request.query_params.get("call_id", "")
    mode = request.query_params.get("mode", "ai")
    session = state.get(call_id)
    if session:
        session.log("twiml_fetched", mode=mode)

    if mode == "say":
        xml = "<Response><Say>Testing. This is a akira connectivity check.</Say></Response>"
    else:
        # Custom parameters are how the socket ties back to our call record. Far more
        # reliable than parsing a query string off the websocket URL.
        stream_url = config.wss_url("/ws/twilio")
        xml = (
            "<Response>"
            "<Connect>"
            f'<Stream url="{stream_url}">'
            f'<Parameter name="call_id" value="{call_id}" />'
            f'<Parameter name="mode" value="{mode}" />'
            "</Stream>"
            "</Connect>"
            "</Response>"
        )

    log.info("served TwiML (mode=%s call_id=%s)", mode, call_id)
    return Response(content=f'<?xml version="1.0" encoding="UTF-8"?>{xml}', media_type="text/xml")


@router.post("/twiml/test-ivr")
async def twiml_test_ivr():
    """A phone menu we own, for testing Stage 6 without calling a real company.

    Point the Twilio number's voice webhook here, then have akira dial it. Whatever
    digit it presses comes back to /twiml/test-ivr-result, which is machine proof that
    the synthesized tones were actually detected as DTMF.
    """
    xml = (
        "<Response>"
        '<Gather numDigits="1" action="/twiml/test-ivr-result" method="POST" timeout="15">'
        "<Say>Thank you for calling Acme Communications. "
        "For sales, press 1. For billing, press 2. "
        "For technical support, press 3. To speak with an agent, press 0.</Say>"
        "</Gather>"
        "<Say>We did not receive any input. Goodbye.</Say>"
        "</Response>"
    )
    return Response(content=f'<?xml version="1.0" encoding="UTF-8"?>{xml}', media_type="text/xml")


@router.post("/twiml/test-ivr-result")
async def twiml_test_ivr_result(Digits: str = Form("")):
    log.info("TEST IVR received digits: %r", Digits)
    menu = {"1": "sales", "2": "billing", "3": "technical support", "0": "an agent"}
    where = menu.get(Digits)
    if where:
        line = f"You pressed {Digits}. Connecting you to {where}. Please hold."
    else:
        line = "That was not a valid option. Goodbye."
    xml = f"<Response><Say>{line}</Say><Pause length='20'/></Response>"
    return Response(content=f'<?xml version="1.0" encoding="UTF-8"?>{xml}', media_type="text/xml")


@router.post("/twiml/status")
async def twiml_status(
    request: Request,
    CallSid: str = Form(""),
    CallStatus: str = Form(""),
):
    call_id = request.query_params.get("call_id", "")
    session = state.get(call_id) or (state.get_by_sid(CallSid) if CallSid else None)
    log.info("status %s for %s (call_id=%s)", CallStatus, CallSid, call_id)
    if session:
        async with session.lock:
            session.status = CallStatus or session.status
            session.log("status", status=CallStatus)
    return Response(status_code=204)
