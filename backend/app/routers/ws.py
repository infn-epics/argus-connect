"""The live connection: `/v1/ws`. Frames in app/realtime/frames.py; writing is done over REST, so that there is one way
to do it, that can be tried again."""
from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import func, update
from starlette.concurrency import run_in_threadpool

from app import metrics
from app.access import channel_for
from app.auth.principal import authenticate_once
from app.db import SessionLocal
from app.models import Channel, Membership, now
from app.ratelimit import take
from app.realtime import frames
from app.realtime.bus import publish
from app.realtime.hub import Client, hub

router = APIRouter()
log = logging.getLogger("connect.ws")
HELLO_SECONDS, HEARTBEAT, MAX_FRAME = 10, 25, 16384
# What a person may read is worked out again this often from the same token: a right taken away does not last as long as it.
RECHECK_SECONDS = 300


def _code(e: HTTPException) -> int:
    return {401: 4401, 403: 4403}.get(e.status_code, 4503)


async def _principal(token: str):
    p = await run_in_threadpool(authenticate_once, token)
    if p.service is not None or not p.rights.any:
        raise HTTPException(403)
    return p


@router.websocket("/v1/ws")
async def live(ws: WebSocket) -> None:
    await ws.accept()
    try:
        first = frames.client_frame.validate_json(await asyncio.wait_for(ws.receive_text(), HELLO_SECONDS))
        if not isinstance(first, frames.Hello):
            raise ValueError("not a hello")
        principal = await _principal(first.token)
    except WebSocketDisconnect:
        return
    except HTTPException as e:
        return await _close(ws, _code(e))
    except asyncio.TimeoutError:
        return await _close(ws, 4408)
    except (ValidationError, ValueError, KeyError):
        return await _close(ws, 4400)
    client = Client(ws=ws, principal=principal, token=first.token, name=first.client)
    client.put(_welcome(client))
    await hub.join(client)
    sending = asyncio.create_task(_send(client))
    receiving = asyncio.create_task(_receive(client))
    try:
        await asyncio.wait({sending, receiving}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (sending, receiving):
            task.cancel()
        await asyncio.gather(sending, receiving, return_exceptions=True)
        await asyncio.shield(hub.leave(client))


def _welcome(c: Client) -> str:
    return frames.Welcome(person_id=c.principal.person_id, heartbeat_seconds=HEARTBEAT, token_expires_at=c.principal.expires_at,
                          server_time=now()).model_dump_json()


async def _close(ws: WebSocket, code: int) -> None:
    metrics.CLOSED.labels(code=str(code)).inc()
    try:
        await ws.close(code, frames.CLOSE.get(code, "")[:120])
    except RuntimeError:            # it had gone already
        pass


async def _send(c: Client) -> None:
    while True:
        frame = await c.queue.get()
        if frame is None:
            return await _close(c.ws, c.close_code)
        try:
            await asyncio.wait_for(c.ws.send_text(frame), 15)
        except (asyncio.TimeoutError, WebSocketDisconnect, RuntimeError):
            return


async def _receive(c: Client) -> None:
    while True:
        # Wake up often enough to end a connection whose token has, and one that went silent.
        try:
            raw = await asyncio.wait_for(c.ws.receive_text(), _patience(c))
        except asyncio.TimeoutError:
            if c.principal.expires_at and c.principal.expires_at <= now():
                c.end(4401)
            elif time.monotonic() - c.checked >= RECHECK_SECONDS:
                if await _renew(c, c.token):
                    continue
            else:
                c.end(4408)
            return await asyncio.sleep(16)      # _send closes it
        except (WebSocketDisconnect, RuntimeError, KeyError):
            return
        if c.principal.expires_at and c.principal.expires_at <= now():
            # Only a new token still helps.
            c.end(4401)
            return await asyncio.sleep(16)
        if len(raw) > MAX_FRAME:
            c.end(4400)
            return await asyncio.sleep(16)
        if time.monotonic() - c.checked >= RECHECK_SECONDS and not await _renew(c, c.token):
            return await asyncio.sleep(16)
        if not take(f"ws:{c.id}", 240, 60):
            continue
        try:
            frame = frames.client_frame.validate_json(raw)
        except ValidationError:
            c.put(frames.ErrorFrame(code="invalid", error="This frame is not one this server knows").model_dump_json())
            continue
        if isinstance(frame, frames.Ping):
            c.put(frames.Pong().model_dump_json())
        elif isinstance(frame, frames.Auth):
            if not await _renew(c, frame.token):
                return await asyncio.sleep(16)
        elif isinstance(frame, frames.Typing):
            if take(f"ty:{c.id}", 60, 5):
                await _quietly(_typing, c, frame)
        elif isinstance(frame, frames.Delivered):
            await _quietly(_delivered, c, frame)


def _patience(c: Client) -> float:
    left = [HEARTBEAT * 2.5]
    if c.principal.expires_at:
        left.append((c.principal.expires_at - now()).total_seconds() + 0.05)
    left.append(RECHECK_SECONDS - (time.monotonic() - c.checked) + 0.05)
    return max(0.05, min(left))


async def _renew(c: Client, token: str) -> bool:
    try:
        principal = await _principal(token)
    except HTTPException as e:
        c.end(_code(e))
        return False
    if principal.person_id != c.principal.person_id:
        c.end(4401)
        return False
    before, c.principal, c.token, c.checked = c.principal, principal, token, time.monotonic()
    if before.rights != principal.rights:
        # The list of channels is no longer the same.
        c.put(frames.Resync().model_dump_json())
    return True


async def _quietly(do, c: Client, frame) -> None:
    """For what nobody waits an answer for: a channel that cannot be read is simply not acted on."""
    try:
        await run_in_threadpool(do, c, frame)
    except HTTPException:
        pass


def _typing(c: Client, f: frames.Typing) -> None:
    with SessionLocal() as db:
        _, _, a = channel_for(db, c.principal, f.channel_id)
        if a.post or a.reply:
            publish(db, "typing", c=f.channel_id, p=c.principal.person_id, on=f.on)
            db.commit()


def _delivered(c: Client, f: frames.Delivered) -> None:
    with SessionLocal() as db:
        channel: Channel = channel_for(db, c.principal, f.channel_id)[0]
        done = db.execute(update(Membership).where(
            Membership.channel_id == channel.id, Membership.person_id == c.principal.person_id, Membership.last_delivered_seq < func.least(f.seq, channel.last_seq))
            .values(last_delivered_seq=min(f.seq, channel.last_seq))).rowcount
        if done:
            publish(db, "receipt", c=channel.id, p=c.principal.person_id)
            db.commit()
