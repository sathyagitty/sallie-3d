"""Web app bridge: command schema, command queue, state store, SSE fan-out, launch codes, web sessions.

Pure Python (no FastAPI). Wiring lives in main.py.
"""
import asyncio
import hmac
import math
import secrets
import time
from collections import OrderedDict
from typing import Annotated, Callable, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

NAME_PATTERN = r"^[A-Za-z0-9_.\- ]{1,64}$"
MAX_PENDING = 64
MAX_SUBSCRIBERS = 4
MAX_WEB_SESSIONS = 4
SUBSCRIBER_QUEUE_SIZE = 64
BRIDGE_TIMEOUT_S = 5.0
COMMAND_MAX_AGE_S = 30.0
SESSION_IDLE_TTL_S = 8 * 3600.0

Name = Annotated[str, Field(pattern=NAME_PATTERN)]
Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class CommandError(ValueError):
    """Raised by parse_command for any invalid command."""


class QueueFull(Exception):
    pass


class TooManySubscribers(Exception):
    pass


class _Cmd(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StageImage(_Cmd):
    type: Literal["stage_image"]
    ref: str = Field(pattern=r"^web_[0-9a-f]{32}\.png$")


class RemoveImage(_Cmd):
    type: Literal["remove_image"]
    index: int = Field(ge=0, le=3)


class ClearImages(_Cmd):
    type: Literal["clear_images"]


class SetPrompt(_Cmd):
    type: Literal["set_prompt"]
    text: str = Field(max_length=2000)


class Generate(_Cmd):
    type: Literal["generate"]


class SelectPart(_Cmd):
    type: Literal["select_part"]
    asset: Name
    part_id: Name


class SwapPart(_Cmd):
    type: Literal["swap_part"]
    asset: Name
    part_id: Name


class SetLightPoint(_Cmd):
    type: Literal["set_light_point"]
    index: int = Field(ge=0, le=3)
    u: Unit
    v: Unit


class GenerateLighting(_Cmd):
    type: Literal["generate_lighting"]
    asset: Name
    view: Optional[list[float]] = Field(default=None, min_length=4, max_length=4)

    @field_validator("view")
    @classmethod
    def _finite(cls, v):
        if v is not None and not all(math.isfinite(x) for x in v):
            raise ValueError("view values must be finite")
        return v


class Describe(_Cmd):
    type: Literal["describe"]


class SetBrief(_Cmd):
    type: Literal["set_brief"]
    text: str = Field(max_length=8000)


class SetSelfCheck(_Cmd):
    type: Literal["set_self_check"]
    on: bool


class Cancel(_Cmd):
    type: Literal["cancel"]


Command = Annotated[
    Union[
        StageImage, RemoveImage, ClearImages, SetPrompt, Generate,
        SelectPart, SwapPart, SetLightPoint, GenerateLighting,
        Describe, SetBrief, SetSelfCheck, Cancel,
    ],
    Field(discriminator="type"),
]


class _Wrapper(BaseModel):
    cmd: Command


def parse_command(data) -> BaseModel:
    if not isinstance(data, dict):
        raise CommandError("command must be an object")
    try:
        return _Wrapper(cmd=data).cmd
    except ValidationError as e:
        raise CommandError(str(e)) from e


class Bridge:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._pending: list[tuple[float, dict]] = []  # (enqueue time, command)
        self._next_id = 1
        self._event = asyncio.Event()
        self._last_poll: Optional[float] = None
        self._was_connected = False
        self._state: Optional[dict] = None
        self._version = 0
        self._subs: list[asyncio.Queue] = []
        self._codes: dict[str, float] = {}
        self._sessions: "OrderedDict[str, float]" = OrderedDict()  # token -> last use

    # --- command queue ---
    def enqueue(self, cmd: BaseModel) -> int:
        if len(self._pending) >= MAX_PENDING:
            raise QueueFull("too many pending commands")
        cid = self._next_id
        self._next_id += 1
        self._pending.append((self._clock(), {"id": cid, **cmd.model_dump()}))
        self._event.set()
        return cid

    async def take(self, wait_s: float) -> list[dict]:
        if not self._pending:
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                return []
        now = self._clock()
        out = [c for t, c in self._pending if now - t <= COMMAND_MAX_AGE_S]  # drop stale commands
        self._pending = []
        self._event.clear()
        return out

    # --- bridge connectivity ---
    @property
    def connected(self) -> bool:
        return self._last_poll is not None and self._clock() - self._last_poll <= BRIDGE_TIMEOUT_S

    def mark_poll(self) -> None:
        self._last_poll = self._clock()
        self.refresh_connection()

    def refresh_connection(self) -> None:
        """Broadcast a 'bridge' event if connectivity changed since last check."""
        now = self.connected
        if now != self._was_connected:
            self._was_connected = now
            self._broadcast("bridge", {"connected": now})

    # --- state / results ---
    @property
    def state(self) -> Optional[dict]:
        return self._state

    def set_state(self, state: dict) -> int:
        self._version += 1
        self._state = {**state, "version": self._version}
        self._broadcast("state", self._state)
        return self._version

    def add_result(self, result: dict) -> None:
        self._broadcast("result", result)

    # --- subscribers ---
    def subscribe(self) -> asyncio.Queue:
        if len(self._subs) >= MAX_SUBSCRIBERS:
            raise TooManySubscribers("too many subscribers")
        q: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        self._subs.append(q)
        if self._state is not None:
            q.put_nowait(("state", self._state))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subs:
            self._subs.remove(q)

    def _broadcast(self, event: str, data) -> None:
        for q in self._subs:
            while True:
                try:
                    q.put_nowait((event, data))
                    break
                except asyncio.QueueFull:
                    q.get_nowait()  # drop oldest

    # --- launch codes / web sessions ---
    def new_launch_code(self, ttl_s: float) -> str:
        self._prune_codes()
        code = secrets.token_urlsafe(32)
        self._codes[code] = self._clock() + ttl_s
        return code

    def _prune_codes(self) -> None:
        now = self._clock()
        self._codes = {c: exp for c, exp in self._codes.items() if exp > now}

    def redeem_launch_code(self, code: str) -> Optional[str]:
        self._prune_codes()
        match = None
        for c in self._codes:
            if hmac.compare_digest(c.encode(), str(code).encode()):
                match = c
        if match is None:
            return None
        del self._codes[match]
        token = secrets.token_urlsafe(32)
        self._sessions[token] = self._clock()
        while len(self._sessions) > MAX_WEB_SESSIONS:
            self._sessions.popitem(last=False)
        return token

    def check_web_token(self, token: str) -> bool:
        now = self._clock()
        found = None
        for t, last in list(self._sessions.items()):
            if now - last > SESSION_IDLE_TTL_S:
                del self._sessions[t]
            elif hmac.compare_digest(t.encode(), str(token).encode()):
                found = t
        if found is None:
            return False
        self._sessions[found] = now
        self._sessions.move_to_end(found)  # LRU: an active tab is never the one evicted
        return True
