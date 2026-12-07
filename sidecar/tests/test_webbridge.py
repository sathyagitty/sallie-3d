import asyncio

import pytest

from sidecar.webbridge import (
    Bridge, CommandError, QueueFull, TooManySubscribers, parse_command,
)

H = "a" * 32


@pytest.mark.parametrize("cmd", [
    {"type": "stage_image", "ref": f"web_{H}.png"},
    {"type": "remove_image", "index": 3},
    {"type": "clear_images"},
    {"type": "set_prompt", "text": "x" * 2000},
    {"type": "generate"},
    {"type": "select_part", "asset": "Mug 1", "part_id": "body.1"},
    {"type": "swap_part", "asset": "a", "part_id": "b"},
    {"type": "set_light_point", "index": 0, "u": 0, "v": 1.0},
    {"type": "generate_lighting", "asset": "a", "view": None},
    {"type": "generate_lighting", "asset": "a", "view": [0, 0, 0, 1]},
    {"type": "generate_lighting", "asset": "a"},
    {"type": "describe"},
    {"type": "set_brief", "text": "x" * 8000},
    {"type": "set_brief", "text": ""},
    {"type": "set_self_check", "on": False},
    {"type": "cancel"},
])
def test_valid_commands(cmd):
    assert parse_command(cmd).type == cmd["type"]


@pytest.mark.parametrize("cmd", [
    "nope", [], {}, {"type": "bogus"},
    {"type": "generate", "extra": 1},
    {"type": "stage_image", "ref": "web_abc.png"},
    {"type": "stage_image", "ref": f"web_{H.upper()}.png"},
    {"type": "stage_image", "ref": f"../web_{H}.png"},
    {"type": "remove_image", "index": 4},
    {"type": "remove_image", "index": -1},
    {"type": "remove_image", "index": True},
    {"type": "remove_image", "index": "1"},
    {"type": "set_prompt", "text": "x" * 2001},
    {"type": "set_prompt", "text": 5},
    {"type": "select_part", "asset": "a/b", "part_id": "p"},
    {"type": "select_part", "asset": "", "part_id": "p"},
    {"type": "select_part", "asset": "a", "part_id": "p" * 65},
    {"type": "select_part", "asset": "a"},
    {"type": "set_light_point", "index": 0, "u": 1.1, "v": 0},
    {"type": "set_light_point", "index": 0, "u": 0, "v": -0.1},
    {"type": "set_light_point", "index": 0, "u": float("nan"), "v": 0},
    {"type": "generate_lighting", "asset": "a", "view": [0, 0, 1]},
    {"type": "generate_lighting", "asset": "a", "view": [0, 0, 0, 1, 1]},
    {"type": "generate_lighting", "asset": "a", "view": [0, 0, 0, float("inf")]},
    {"type": "generate_lighting", "asset": "a", "view": [0, 0, 0, float("nan")]},
    {"type": "generate_lighting", "asset": "a", "view": ["a", 0, 0, 1]},
    {"type": "describe", "x": 1},
    {"type": "set_brief", "text": "x" * 8001},
    {"type": "set_brief", "text": 5},
    {"type": "set_brief"},
    {"type": "set_self_check", "on": 1},
    {"type": "set_self_check", "on": "true"},
    {"type": "set_self_check"},
    {"type": "cancel", "job": 1},
])
def test_invalid_commands(cmd):
    with pytest.raises(CommandError):
        parse_command(cmd)


def gen():
    return parse_command({"type": "generate"})


def test_enqueue_ids_and_cap():
    async def run():
        b = Bridge()
        ids = [b.enqueue(gen()) for _ in range(64)]
        assert ids == list(range(1, 65))
        with pytest.raises(QueueFull):
            b.enqueue(gen())
        out = await b.take(0.1)
        assert len(out) == 64 and out[0] == {"id": 1, "type": "generate"}
        assert b.enqueue(gen()) == 65
    asyncio.run(run())


def test_take_timeout_and_wake():
    async def run():
        b = Bridge()
        assert await b.take(0.05) == []
        t = asyncio.create_task(b.take(5))
        await asyncio.sleep(0.05)
        b.enqueue(gen())
        out = await asyncio.wait_for(t, 1)
        assert [c["id"] for c in out] == [1]
        assert await b.take(0.05) == []
    asyncio.run(run())


def test_connected_window():
    now = [100.0]
    b = Bridge(clock=lambda: now[0])
    assert not b.connected
    b.mark_poll()
    assert b.connected
    now[0] += 4.9
    assert b.connected
    now[0] += 0.2
    assert not b.connected


def test_state_version_and_subscribers():
    async def run():
        b = Bridge()
        assert b.set_state({"status": "a"}) == 1
        assert b.set_state({"status": "b"}) == 2
        assert b.state == {"status": "b", "version": 2}
        q = b.subscribe()
        assert q.get_nowait() == ("state", {"status": "b", "version": 2})
        b.set_state({"status": "c"})
        b.add_result({"id": 1, "ok": True, "error": None})
        assert q.get_nowait()[0] == "state"
        assert q.get_nowait() == ("result", {"id": 1, "ok": True, "error": None})
        b.mark_poll()
        assert q.get_nowait() == ("bridge", {"connected": True})
    asyncio.run(run())


def test_subscriber_cap_and_unsubscribe():
    async def run():
        b = Bridge()
        qs = [b.subscribe() for _ in range(4)]
        with pytest.raises(TooManySubscribers):
            b.subscribe()
        b.unsubscribe(qs[0])
        b.unsubscribe(qs[0])
        b.subscribe()
    asyncio.run(run())


def test_slow_subscriber_drops_oldest():
    async def run():
        b = Bridge()
        q = b.subscribe()
        for i in range(q.maxsize + 5):
            b.add_result({"id": i})
        assert q.qsize() == q.maxsize
        assert q.get_nowait()[1]["id"] == 5
    asyncio.run(run())


def test_bridge_disconnect_event():
    async def run():
        now = [0.0]
        b = Bridge(clock=lambda: now[0])
        q = b.subscribe()
        b.mark_poll()
        now[0] = 10
        b.refresh_connection()
        assert q.get_nowait() == ("bridge", {"connected": True})
        assert q.get_nowait() == ("bridge", {"connected": False})
    asyncio.run(run())


def test_launch_code_single_use_and_expiry():
    now = [0.0]
    b = Bridge(clock=lambda: now[0])
    code = b.new_launch_code(60)
    assert len(code) >= 32
    tok = b.redeem_launch_code(code)
    assert tok and b.check_web_token(tok)
    assert b.redeem_launch_code(code) is None
    assert b.redeem_launch_code("wrong") is None
    c2 = b.new_launch_code(60)
    now[0] = 61
    assert b.redeem_launch_code(c2) is None
    assert not b.check_web_token("nope")


def test_session_cap_evicts_oldest():
    b = Bridge()
    toks = [b.redeem_launch_code(b.new_launch_code(60)) for _ in range(5)]
    assert not b.check_web_token(toks[0])
    assert all(b.check_web_token(t) for t in toks[1:])


def test_session_lru_and_idle_ttl():
    now = [0.0]
    b = Bridge(clock=lambda: now[0])
    toks = [b.redeem_launch_code(b.new_launch_code(60)) for _ in range(4)]
    assert b.check_web_token(toks[0])  # refresh the oldest: it must survive the next login
    b.redeem_launch_code(b.new_launch_code(60))
    assert b.check_web_token(toks[0]) and not b.check_web_token(toks[1])
    now[0] += 9 * 3600
    assert not b.check_web_token(toks[0])


def test_stale_commands_dropped():
    async def go():
        now = [0.0]
        b = Bridge(clock=lambda: now[0])
        b.enqueue(parse_command({"type": "clear_images"}))
        now[0] += 31
        b.enqueue(parse_command({"type": "generate"}))
        return await b.take(0)
    assert [c["type"] for c in asyncio.run(go())] == ["generate"]
