"""Server-sent events for live job progress."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..jobs import manager

router = APIRouter(prefix="/api", tags=["events"])


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request):
    if not manager.get(job_id):
        raise HTTPException(404, "Job not found")

    async def gen():
        sent_version = -1
        sent_log = 0
        while True:
            if await request.is_disconnected():
                break
            job = manager.get(job_id)
            if not job:
                break
            v = manager.version(job_id)
            if v != sent_version:
                sent_version = v
                lines, total = manager.log_since(job, sent_log)
                new_log = [l.model_dump() for l in lines]
                sent_log = total
                payload = job.model_dump(exclude={"log"})
                payload["log"] = new_log
                payload["version"] = v
                yield f"event: job\ndata: {json.dumps(payload, default=str)}\n\n"
                if job.status in ("succeeded", "failed", "cancelled"):
                    yield "event: end\ndata: {}\n\n"
                    break
            else:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
