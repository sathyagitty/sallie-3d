"""Sallie 3D sidecar: FastAPI app with bearer auth and the /api/generate SSE job stream."""
import asyncio
import base64
import binascii
import hashlib
import json
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from sidecar import config, database
from sidecar.brief import BriefError, MAX_BRIEF_CHARS, parse_brief, render_brief
from sidecar.critique import PatchError, parse_patch
from sidecar.webbridge import Bridge, CommandError, QueueFull, TooManySubscribers, parse_command
from sidecar.lighting import LightingError, parse_lighting
from sidecar.manifest import ManifestError, func_arity, parse_manifest, parse_part
from sidecar.providers.base import ProviderError

MAX_IMAGE_BYTES = 10 * 1024 * 1024
RATE_LIMIT_PER_MINUTE = 6
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "full_asset.md"
SWAP_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "part_swap.md"
LIGHTING_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "lighting.md"
DESCRIBE_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "describe.md"
CRITIQUE_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "critique.md"
MAX_IMAGES = 4
MAX_INSTRUCTION_CHARS = 2000
MAX_SWAP_BODY_BYTES = MAX_IMAGE_BYTES * MAX_IMAGES * 4 // 3 + 1024 * 1024
MAX_GENERATE_BODY_BYTES = MAX_SWAP_BODY_BYTES
MAX_LIGHTING_BODY_BYTES = MAX_IMAGE_BYTES * 4 // 3 + 64 * 1024
WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
MAX_COMMAND_BYTES = 64 * 1024
MAX_SYNC_BYTES = 1024 * 1024
LAUNCH_TTL_S = 60
STARTUP_LAUNCH_TTL_S = 300
SSE_PING_S = 15.0
SSE_TICK_S = 1.0
KEEPALIVE_S = 15.0
MAX_REFINE_BODY_BYTES = 6 * 1024 * 1024
MAX_REFINE_RENDER_BYTES = 2 * 1024 * 1024
MAX_REFINE_PARTS = 80
MAX_PART_CODE_CHARS = 100000
REFINE_MAX_AGE_S = 30 * 60
REF_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}\.png$")
IMPORTMAP = re.compile(r'<script\s+type="importmap"\s*>(.*?)</script>', re.S)
PLACEHOLDER_LIGHTING_PROMPT = "Return ONE lighting JSON object for the image."
PLACEHOLDER_DESCRIBE_PROMPT = "Return ONE build brief JSON object describing the object in the image(s)."
PLACEHOLDER_CRITIQUE_PROMPT = "Return ONE patch JSON object comparing the render with the reference."
PLACEHOLDER_SWAP_PROMPT = "Return ONE part JSON replacing the given part, keeping part_id and function signature."
PLACEHOLDER_PROMPT = "Return a JSON asset manifest (asset_id, parts[]) for the object in the image."


class Bbox(BaseModel):
    min: list[float]
    max: list[float]


class GenerateRequest(BaseModel):
    images: list[str] = []
    instruction: Optional[str] = None
    brief: Optional[str] = None
    describe: bool = True


class DescribeRequest(BaseModel):
    images: list[str] = []
    instruction: Optional[str] = None


class RefinePart(BaseModel):
    part_id: str = Field(max_length=80)
    parent: Optional[str] = Field(default=None, max_length=80)
    attach_to: list[str] = Field(max_length=40)
    anchor_names: list[str] = Field(max_length=40)
    bpy_code: str = Field(max_length=MAX_PART_CODE_CHARS)


class RefineRequest(BaseModel):
    job_id: str = Field(max_length=80)
    round: Literal[1, 2]
    render: str
    brief: Optional[str] = None
    parts: list[RefinePart] = Field(min_length=1, max_length=MAX_REFINE_PARTS)


class SwapRequest(BaseModel):
    part_id: str
    bpy_code: str
    attach_to: dict[str, list[float]] = {}
    bbox: Bbox
    instruction: Optional[str] = None
    images: list[str] = []  # base64 PNGs, 0-4


class Point(BaseModel):
    u: float = Field(ge=0, le=1)
    v: float = Field(ge=0, le=1)


class LightingRequest(BaseModel):
    image: str
    point: Point
    instruction: Optional[str] = None


def decode_images(b64_list):
    """Decode and validate base64 PNGs (count 0-4 is checked by the caller)."""
    out = []
    for item in b64_list:
        try:
            data = base64.b64decode(item, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=422, detail="image is not valid base64")
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="image too large")
        if not data.startswith(PNG_MAGIC):
            raise HTTPException(status_code=400, detail="image is not a PNG")
        out.append(data)
    return out


def _load_with_rules(path):
    """The prompt at path with {{RULES}} replaced by the function-contract and sandbox rules of full_asset.md."""
    full = PROMPT_PATH.read_text()
    rules = full[full.index("# Function contract"):full.index("# Complete example")]
    return path.read_text().replace("{{RULES}}", rules.strip())


def load_swap_prompt():
    return _load_with_rules(SWAP_PROMPT_PATH)


def load_critique_prompt():
    return _load_with_rules(CRITIQUE_PROMPT_PATH)


def _sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _keepalive_wait(coro):
    """Await coro; yield (False, None) every KEEPALIVE_S while pending, then (True, result)."""
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=KEEPALIVE_S)
            if done:
                yield True, task.result()
                return
            yield False, None
    finally:
        if not task.done():
            task.cancel()


class LoginRequest(BaseModel):
    code: str = Field(max_length=200)


class SyncResult(BaseModel):
    model_config = {"extra": "forbid"}
    id: int
    ok: bool
    error: Optional[str] = Field(default=None, max_length=1000)


class SyncRequest(BaseModel):
    model_config = {"extra": "forbid"}
    results: list[SyncResult] = Field(default=[], max_length=100)
    state: Optional[dict] = None


class HostGuard:
    """ASGI middleware: reject requests whose Host header is not allowed (DNS rebinding defence)."""

    def __init__(self, app, allowed_hosts):
        self.app, self.allowed = app, frozenset(h.lower() for h in allowed_hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            host = dict(scope["headers"]).get(b"host", b"").decode("latin-1").lower()
            if host not in self.allowed:
                if scope["type"] == "http":
                    await Response("invalid host", status_code=421)(scope, receive, send)
                else:
                    await send({"type": "websocket.close"})
                return
        await self.app(scope, receive, send)


def csp_for(index_html):
    """Content-Security-Policy with the sha256 of the inline importmap (if any)."""
    script = "'self'"
    m = IMPORTMAP.search(index_html)
    if m:
        digest = base64.b64encode(hashlib.sha256(m.group(1).encode()).digest()).decode()
        script += f" 'sha256-{digest}'"
    return (f"default-src 'self'; script-src {script}; connect-src 'self' blob:; img-src 'self' blob: data:; "
            "style-src 'self'; frame-ancestors 'none'; base-uri 'none'")


def create_app(provider, token, workspace=None, rate_limit=RATE_LIMIT_PER_MINUTE, allowed_hosts=None,
               port=config.PORT):
    ws = Path(workspace) if workspace is not None else config.WORKSPACE
    if allowed_hosts is None:
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    bridge = Bridge()
    app = FastAPI()
    app.state.bridge = bridge
    bearer = HTTPBearer(auto_error=False)
    state = {"busy": False, "times": []}

    def require_token(creds: HTTPAuthorizationCredentials = Depends(bearer)):
        if creds is None or not secrets.compare_digest(creds.credentials.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="unauthorized")

    async def read_capped(request, limit):
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise HTTPException(status_code=413, detail="request too large")
        raw = await request.body()
        if len(raw) > limit:
            raise HTTPException(status_code=413, detail="request too large")
        return raw

    async def guarded(job_id, coro, expected, out, record):
        """Await coro, yielding SSE keepalive comments meanwhile; append its result to out.
        On failure record(status, error) is called and an error event is yielded (out stays empty)."""
        try:
            async for done, result in _keepalive_wait(coro):
                if done:
                    out.append(result)
                else:
                    yield ": keepalive\n\n"
        except expected as e:
            record("error", str(e))
            yield _sse("error", {"job_id": job_id, "message": str(e)})
        except Exception as e:
            record("error", repr(e))
            yield _sse("error", {"job_id": job_id, "message": "internal error"})
        except asyncio.CancelledError:
            record("cancelled", None)
            raise

    @app.get("/api/health", dependencies=[Depends(require_token)])
    def health():
        return {"status": "ok"}

    @app.post("/api/generate", dependencies=[Depends(require_token)])
    async def generate(request: Request):
        """Body is JSON {"images": [base64 PNG, ...] (0-4), "instruction": str?}; needs images or instruction."""
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_GENERATE_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        raw = await request.body()
        if len(raw) > MAX_GENERATE_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        try:
            req = GenerateRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        instruction = (req.instruction or "").strip() or None
        brief_text = (req.brief or "").strip() or None
        if len(req.images) > MAX_IMAGES:
            raise HTTPException(status_code=422, detail=f"at most {MAX_IMAGES} images")
        if instruction is not None and len(instruction) > MAX_INSTRUCTION_CHARS:
            raise HTTPException(status_code=422, detail=f"instruction longer than {MAX_INSTRUCTION_CHARS} characters")
        if brief_text is not None and len(brief_text) > MAX_BRIEF_CHARS:
            raise HTTPException(status_code=422, detail=f"brief longer than {MAX_BRIEF_CHARS} characters")
        images = decode_images(req.images)
        if not images and instruction is None:
            raise HTTPException(status_code=422, detail="images or instruction required")
        now = time.monotonic()
        state["times"] = [t for t in state["times"] if now - t < 60]
        if state["busy"] or len(state["times"]) >= rate_limit:
            raise HTTPException(status_code=429, detail="busy or rate limited")

        # File work first: if it raises, busy/rate-limit state is untouched.
        shots = ws / "screenshots"
        shots.mkdir(parents=True, exist_ok=True)
        image_paths = []
        for data in images:
            path = shots / f"{uuid.uuid4().hex}.png"
            path.write_bytes(data)
            image_paths.append(str(path))
        prompt = PROMPT_PATH.read_text() if PROMPT_PATH.exists() else PLACEHOLDER_PROMPT
        describe_prompt = DESCRIBE_PROMPT_PATH.read_text() if DESCRIBE_PROMPT_PATH.exists() else PLACEHOLDER_DESCRIBE_PROMPT
        inline_describe = bool(image_paths) and brief_text is None and req.describe
        state["times"].append(now)

        async def stream():
            if state["busy"]:  # claimed here, not before: a stream that never starts must not leak busy
                yield _sse("error", {"message": "busy"})
                return
            state["busy"] = True
            conn = None
            try:
                conn = database.connect(ws)
                job_id = database.create_job(conn, "generate")
                database.set_status(conn, job_id, "running")

                def record(status, error):
                    database.set_status(conn, job_id, status, error)

                brief, view = brief_text, None
                if inline_describe:
                    yield _sse("status", {"job_id": job_id, "state": "analysing"})

                    async def describe_call():
                        data, cost = await provider.describe(image_paths, instruction, describe_prompt)
                        return parse_brief(data), cost

                    out = []
                    async for chunk in guarded(job_id, describe_call(), (ProviderError, BriefError), out, record):
                        yield chunk
                    if not out:
                        return
                    parsed, cost = out[0]
                    brief, view = render_brief(parsed), parsed.view.model_dump()
                    yield _sse("brief", {"job_id": job_id, "cost_usd": cost, "brief": brief, "view": view})
                yield _sse("status", {"job_id": job_id, "state": "thinking"})

                async def generate_call():
                    manifest, cost = await provider.generate(image_paths, instruction, prompt, brief=brief)
                    parse_manifest(json.dumps(manifest))
                    return manifest, cost

                out = []
                async for chunk in guarded(job_id, generate_call(), (ProviderError, ManifestError), out, record):
                    yield chunk
                if not out:
                    return
                manifest, cost = out[0]
                database.save_manifest(conn, job_id, manifest["asset_id"], json.dumps(manifest))
                database.save_inputs(conn, job_id, image_paths, brief, view)
                database.set_status(conn, job_id, "done")
                yield _sse("manifest", {"job_id": job_id, "cost_usd": cost, "manifest": manifest,
                                        "refine": bool(image_paths)})
            finally:
                state["busy"] = False
                if conn is not None:
                    conn.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/describe", dependencies=[Depends(require_token)])
    async def describe(request: Request):
        """Body is JSON {"images": [base64 PNG, ...] (1-4), "instruction": str?}; analysis only, no build."""
        raw = await read_capped(request, MAX_GENERATE_BODY_BYTES)
        try:
            req = DescribeRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        instruction = (req.instruction or "").strip() or None
        if not 1 <= len(req.images) <= MAX_IMAGES:
            raise HTTPException(status_code=422, detail=f"1 to {MAX_IMAGES} images required")
        if instruction is not None and len(instruction) > MAX_INSTRUCTION_CHARS:
            raise HTTPException(status_code=422, detail=f"instruction longer than {MAX_INSTRUCTION_CHARS} characters")
        images = decode_images(req.images)
        now = time.monotonic()
        state["times"] = [t for t in state["times"] if now - t < 60]
        if state["busy"] or len(state["times"]) >= rate_limit:
            raise HTTPException(status_code=429, detail="busy or rate limited")
        shots = ws / "screenshots"
        shots.mkdir(parents=True, exist_ok=True)
        image_paths = []
        for data in images:
            path = shots / f"{uuid.uuid4().hex}.png"
            path.write_bytes(data)
            image_paths.append(str(path))
        prompt = DESCRIBE_PROMPT_PATH.read_text() if DESCRIBE_PROMPT_PATH.exists() else PLACEHOLDER_DESCRIBE_PROMPT
        state["times"].append(now)

        async def stream():
            if state["busy"]:  # claimed here, not before: a stream that never starts must not leak busy
                yield _sse("error", {"message": "busy"})
                return
            state["busy"] = True
            conn = None
            try:
                conn = database.connect(ws)
                job_id = database.create_job(conn, "describe")
                database.set_status(conn, job_id, "running")
                yield _sse("status", {"job_id": job_id, "state": "analysing"})

                async def describe_call():
                    data, cost = await provider.describe(image_paths, instruction, prompt)
                    return parse_brief(data), cost

                out = []
                async for chunk in guarded(job_id, describe_call(), (ProviderError, BriefError), out,
                                           lambda status, error: database.set_status(conn, job_id, status, error)):
                    yield chunk
                if not out:
                    return
                parsed, cost = out[0]
                database.set_status(conn, job_id, "done")
                yield _sse("brief", {"job_id": job_id, "cost_usd": cost, "brief": render_brief(parsed),
                                     "view": parsed.view.model_dump()})
            finally:
                state["busy"] = False
                if conn is not None:
                    conn.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/swap-part", dependencies=[Depends(require_token)])
    async def swap_part(request: Request):
        """Body is JSON: part_id, bpy_code, attach_to, bbox, instruction?, images? (base64 PNGs, 0-4)."""
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_SWAP_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        raw = await request.body()
        if len(raw) > MAX_SWAP_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        try:
            req = SwapRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        instruction = (req.instruction or "").strip() or None
        if len(req.images) > MAX_IMAGES:
            raise HTTPException(status_code=422, detail=f"at most {MAX_IMAGES} images")
        if instruction is not None and len(instruction) > MAX_INSTRUCTION_CHARS:
            raise HTTPException(status_code=422, detail=f"instruction longer than {MAX_INSTRUCTION_CHARS} characters")
        images = decode_images(req.images)
        if not images and instruction is None:
            raise HTTPException(status_code=422, detail="images or instruction required")
        arity = func_arity(req.bpy_code, f"build_{req.part_id}")
        if arity not in (1, 2):
            raise HTTPException(status_code=422, detail=f"bpy_code must define build_{req.part_id}(collection[, anchors])")
        now = time.monotonic()
        state["times"] = [t for t in state["times"] if now - t < 60]
        if state["busy"] or len(state["times"]) >= rate_limit:
            raise HTTPException(status_code=429, detail="busy or rate limited")
        prompt = load_swap_prompt() if SWAP_PROMPT_PATH.exists() else PLACEHOLDER_SWAP_PROMPT
        state["times"].append(now)

        async def stream():
            if state["busy"]:  # claimed here, not before: a stream that never starts must not leak busy
                yield _sse("error", {"message": "busy"})
                return
            state["busy"] = True
            conn = None
            try:
                conn = database.connect(ws)
                job_id = database.create_job(conn, "swap_part")
                database.set_status(conn, job_id, "running")
                yield _sse("status", {"job_id": job_id, "state": "thinking"})

                async def swap_call():
                    part, cost = await provider.swap_part(
                        req.part_id, req.bpy_code, req.attach_to, req.bbox.model_dump(),
                        instruction, images, prompt)
                    parse_part(json.dumps(part), req.part_id, set(req.attach_to), arity)
                    return part, cost

                out = []
                async for chunk in guarded(job_id, swap_call(), (ProviderError, ManifestError), out,
                                           lambda status, error: database.set_status(conn, job_id, status, error)):
                    yield chunk
                if not out:
                    return
                part, cost = out[0]
                database.set_status(conn, job_id, "done")
                yield _sse("part", {"job_id": job_id, "cost_usd": cost, "part": part})
            finally:
                state["busy"] = False
                if conn is not None:
                    conn.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/lighting", dependencies=[Depends(require_token)])
    async def lighting(request: Request):
        """Body is JSON {"image": base64 PNG, "point": {"u": 0..1, "v": 0..1}, "instruction": str?}."""
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_LIGHTING_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        raw = await request.body()
        if len(raw) > MAX_LIGHTING_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        try:
            req = LightingRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        instruction = (req.instruction or "").strip() or None
        if instruction is not None and len(instruction) > MAX_INSTRUCTION_CHARS:
            raise HTTPException(status_code=422, detail=f"instruction longer than {MAX_INSTRUCTION_CHARS} characters")
        decode_images([req.image])
        now = time.monotonic()
        state["times"] = [t for t in state["times"] if now - t < 60]
        if state["busy"] or len(state["times"]) >= rate_limit:
            raise HTTPException(status_code=429, detail="busy or rate limited")
        prompt = LIGHTING_PROMPT_PATH.read_text() if LIGHTING_PROMPT_PATH.exists() else PLACEHOLDER_LIGHTING_PROMPT
        state["times"].append(now)

        async def stream():
            if state["busy"]:  # claimed here, not before: a stream that never starts must not leak busy
                yield _sse("error", {"message": "busy"})
                return
            state["busy"] = True
            conn = None
            try:
                conn = database.connect(ws)
                job_id = database.create_job(conn, "lighting")
                database.set_status(conn, job_id, "running")
                yield _sse("status", {"job_id": job_id, "state": "thinking"})

                async def lighting_call():
                    spec, cost = await provider.lighting(req.image, req.point.model_dump(), instruction, prompt)
                    return parse_lighting(spec), cost

                out = []
                async for chunk in guarded(job_id, lighting_call(), (ProviderError, LightingError), out,
                                           lambda status, error: database.set_status(conn, job_id, status, error)):
                    yield chunk
                if not out:
                    return
                spec, cost = out[0]
                database.set_status(conn, job_id, "done")
                yield _sse("lighting", {"job_id": job_id, "cost_usd": cost, "lighting": spec})
            finally:
                state["busy"] = False
                if conn is not None:
                    conn.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/refine", dependencies=[Depends(require_token)])
    async def refine(request: Request):
        """Self-check round for a finished generate job: compare a Blender render with the stored references."""
        raw = await read_capped(request, MAX_REFINE_BODY_BYTES)
        try:
            req = RefineRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        brief = (req.brief or "").strip() or None
        if brief is not None and len(brief) > MAX_BRIEF_CHARS:
            raise HTTPException(status_code=422, detail=f"brief longer than {MAX_BRIEF_CHARS} characters")
        try:
            render = base64.b64decode(req.render, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=422, detail="render is not valid base64")
        if len(render) > MAX_REFINE_RENDER_BYTES:
            raise HTTPException(status_code=413, detail="render too large")
        if not render.startswith(PNG_MAGIC):
            raise HTTPException(status_code=400, detail="render is not a PNG")

        conn = database.connect(ws)
        try:
            job = database.get_job(conn, req.job_id)
            inputs = database.get_inputs(conn, req.job_id) if job else None
            done_rounds = database.rounds(conn, req.job_id) if job else []
        finally:
            conn.close()
        if job is None or job["kind"] != "generate" or job["status"] != "done":
            raise HTTPException(status_code=409, detail="no finished generate job with this id")
        if not inputs or not inputs["images"] or not all(Path(p).is_file() for p in inputs["images"]):
            raise HTTPException(status_code=409, detail="job has no stored reference images")
        if time.time() - job["created"] > REFINE_MAX_AGE_S:
            raise HTTPException(status_code=409, detail="job is too old to refine")
        if req.round in done_rounds:
            raise HTTPException(status_code=409, detail="round already attempted")
        if req.round == 2 and 1 not in done_rounds:
            raise HTTPException(status_code=409, detail="round 1 not attempted yet")
        if state["busy"]:
            raise HTTPException(status_code=429, detail="busy")
        conn = database.connect(ws)
        try:
            if not database.start_round(conn, req.job_id, req.round):
                raise HTTPException(status_code=409, detail="round already attempted")
        finally:
            conn.close()
        ref_paths = inputs["images"]
        brief = brief or inputs["brief"]
        parts = [p.model_dump() for p in req.parts]
        prompt = load_critique_prompt() if CRITIQUE_PROMPT_PATH.exists() else PLACEHOLDER_CRITIQUE_PROMPT

        async def stream():
            if state["busy"]:  # claimed here, not before: a stream that never starts must not leak busy
                yield _sse("error", {"message": "busy"})
                return
            state["busy"] = True
            conn = None
            try:
                conn = database.connect(ws)
                yield _sse("status", {"job_id": req.job_id, "state": "checking", "round": req.round})

                async def critique_call():
                    patch, cost = await provider.critique(ref_paths, render, brief, parts, req.round, prompt)
                    return parse_patch(patch, parts), cost

                out = []
                async for chunk in guarded(
                        req.job_id, critique_call(), (ProviderError, PatchError), out,
                        lambda status, error: database.finish_round(conn, req.job_id, req.round, status, None)):
                    yield chunk
                if not out:
                    return
                patch, cost = out[0]
                database.finish_round(conn, req.job_id, req.round, "done", cost)
                yield _sse("patch", {"job_id": req.job_id, "round": req.round, "cost_usd": cost,
                                     "match": patch.match, "issues": patch.issues,
                                     "parts": [p.model_dump() for p in patch.parts]})
            finally:
                state["busy"] = False
                if conn is not None:
                    conn.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    # ---- web app (browser) ----
    def require_web(request: Request, creds: HTTPAuthorizationCredentials = Depends(bearer)):
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            raise HTTPException(status_code=403, detail="origin not allowed")
        if creds is None or not bridge.check_web_token(creds.credentials):
            raise HTTPException(status_code=401, detail="unauthorized")

    def check_origin(request: Request):
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            raise HTTPException(status_code=403, detail="origin not allowed")

    @app.post("/api/web/launch", dependencies=[Depends(require_token)])
    def web_launch():
        code = bridge.new_launch_code(LAUNCH_TTL_S)
        return {"url": f"http://127.0.0.1:{port}/app/#code={code}"}

    @app.post("/api/web/login", dependencies=[Depends(check_origin)])
    def web_login(req: LoginRequest):
        web_token = bridge.redeem_launch_code(req.code)
        if web_token is None:
            raise HTTPException(status_code=401, detail="invalid or expired code")
        return {"token": web_token}

    @app.get("/api/web/events", dependencies=[Depends(require_web)])
    async def web_events(request: Request):
        try:
            q = bridge.subscribe()
        except TooManySubscribers:
            raise HTTPException(status_code=429, detail="too many subscribers")

        async def stream():
            try:
                yield _sse("bridge", {"connected": bridge.connected})
                last_ping = time.monotonic()
                while True:
                    try:
                        event, data = await asyncio.wait_for(q.get(), timeout=SSE_TICK_S)
                        yield _sse(event, data)
                    except asyncio.TimeoutError:
                        pass
                    bridge.refresh_connection()
                    if time.monotonic() - last_ping >= SSE_PING_S:
                        last_ping = time.monotonic()
                        yield ": ping\n\n"
            finally:
                bridge.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/web/commands", dependencies=[Depends(require_web)])
    async def web_commands(request: Request):
        raw = await read_capped(request, MAX_COMMAND_BYTES)
        try:
            cmd = parse_command(json.loads(raw))
        except (ValueError, RecursionError) as e:  # JSONDecodeError and CommandError are ValueErrors
            raise HTTPException(status_code=422, detail=str(e)[:500])
        try:
            return {"id": bridge.enqueue(cmd)}
        except QueueFull:
            raise HTTPException(status_code=429, detail="too many pending commands")

    @app.post("/api/web/refs", dependencies=[Depends(require_web)])
    async def web_upload_ref(request: Request):
        data = await read_capped(request, MAX_IMAGE_BYTES)
        if not data.startswith(PNG_MAGIC):
            raise HTTPException(status_code=400, detail="image is not a PNG")
        refs = ws / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        name = f"web_{secrets.token_hex(16)}.png"
        (refs / name).write_bytes(data)
        return {"ref": name}

    @app.get("/api/web/refs/{name}", dependencies=[Depends(require_web)])
    def web_get_ref(name: str):
        refs = (ws / "refs").resolve()
        if not REF_NAME.fullmatch(name):
            raise HTTPException(status_code=404, detail="not found")
        path = (refs / name).resolve()
        if not path.is_relative_to(refs) or not path.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/web/scene.glb", dependencies=[Depends(require_web)])
    def web_scene():
        path = ws / "web" / "scene.glb"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no scene yet")
        return FileResponse(path, media_type="model/gltf-binary", headers={"Cache-Control": "no-store"})

    @app.get("/api/web/blender/commands", dependencies=[Depends(require_token)])
    async def blender_commands(wait: float = Query(0, ge=0, le=10)):
        deadline = time.monotonic() + wait
        while True:
            bridge.mark_poll()
            remaining = deadline - time.monotonic()
            cmds = await bridge.take(max(0.0, min(2.0, remaining)))
            if cmds or remaining <= 2.0:
                bridge.mark_poll()
                return {"commands": cmds}

    @app.post("/api/web/blender/sync", dependencies=[Depends(require_token)])
    async def blender_sync(request: Request):
        raw = await read_capped(request, MAX_SYNC_BYTES)
        try:
            req = SyncRequest.model_validate_json(raw)
        except ValidationError as e:
            raise HTTPException(status_code=422, detail=str(e)[:500])
        bridge.mark_poll()
        for r in req.results:
            bridge.add_result(r.model_dump())
        if req.state is not None:
            bridge.set_state(req.state)
        return {"ok": True}

    # ---- static web app ----
    index_path = WEBAPP_DIR / "index.html"
    csp = csp_for(index_path.read_text() if index_path.is_file() else "")
    static_headers = {"Content-Security-Policy": csp, "Referrer-Policy": "no-referrer",
                      "X-Content-Type-Options": "nosniff"}

    @app.get("/app/")
    @app.get("/app/{path:path}")
    def web_static(path: str = ""):
        root = WEBAPP_DIR.resolve()
        target = (root / (path or "index.html")).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return JSONResponse({"detail": "not found"}, status_code=404, headers=static_headers)
        return FileResponse(target, headers=static_headers)

    app.add_middleware(HostGuard, allowed_hosts=allowed_hosts)
    return app


def main():
    import uvicorn
    from sidecar.providers.claude_provider import ClaudeCliProvider

    token = config.write_session()
    app = create_app(ClaudeCliProvider(), token)
    code = app.state.bridge.new_launch_code(STARTUP_LAUNCH_TTL_S)
    print(f"Sallie 3D web app: http://127.0.0.1:{config.PORT}/app/#code={code}", flush=True)
    uvicorn.run(app, host=config.HOST, port=config.PORT)


if __name__ == "__main__":
    main()
