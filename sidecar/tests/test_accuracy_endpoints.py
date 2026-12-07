import asyncio
import base64
import copy
import json
import time

import pytest

from sidecar import database, main
from sidecar.providers.base import ProviderError
from sidecar.tests.test_main import AUTH, B64, client, events, manifest
from sidecar.tests.test_brief import VALID as BRIEF
from sidecar.tests.test_critique import ARM, ARM_PART, CURRENT


class FakeProv:
    def __init__(self, patch=None, describe_exc=None, critique_exc=None, delay=0):
        self.patch, self.describe_exc, self.critique_exc, self.delay = patch, describe_exc, critique_exc, delay
        self.calls = []

    async def describe(self, image_paths, instruction, system_prompt):
        self.calls.append(("describe", image_paths, instruction, system_prompt))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.describe_exc:
            raise self.describe_exc
        return copy.deepcopy(BRIEF), 0.02

    async def generate(self, image_paths, instruction, system_prompt, brief=None):
        self.calls.append(("generate", image_paths, instruction, brief))
        if self.delay:
            await asyncio.sleep(self.delay)
        return manifest(), 0.05

    async def critique(self, ref_paths, render, brief, parts, round_no, system_prompt):
        self.calls.append(("critique", ref_paths, render, brief, parts, round_no, system_prompt))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.critique_exc:
            raise self.critique_exc
        return copy.deepcopy(self.patch), 0.03


PATCH = {"match": False, "issues": ["arm too low"], "parts": [ARM_PART]}
PNG_B64 = B64


def refine_body(job_id, round_no=1, **over):
    b = {"job_id": job_id, "round": round_no, "render": PNG_B64,
         "parts": CURRENT}
    b.update(over)
    return b


def post(c, path, body):
    return c.post(path, json=body, headers=AUTH)


def generate(c, **over):
    r = post(c, "/api/generate", {"images": [B64], **over})
    assert r.status_code == 200
    return events(r)


def make_job(c, tmp_path):
    ev = generate(c, describe=False)
    assert ev[-1][0] == "manifest"
    return ev[-1][1]["job_id"]


# ---- /api/describe ----
def test_describe_happy(tmp_path):
    prov = FakeProv()
    c = client(tmp_path, prov)
    r = post(c, "/api/describe", {"images": [B64], "instruction": "  santa  "})
    ev = events(r)
    assert [e[0] for e in ev] == ["status", "brief"]
    assert ev[0][1]["state"] == "analysing"
    assert ev[1][1]["brief"].startswith("Subject: ")
    assert ev[1][1]["view"]["projection"] in ("perspective", "orthographic")
    assert ev[1][1]["cost_usd"] == 0.02
    assert prov.calls[0][2] == "santa"
    conn = database.connect(tmp_path)
    assert [r[0] for r in conn.execute("SELECT kind FROM jobs")] == ["describe"]


@pytest.mark.parametrize("b", [{}, {"images": []}, {"images": [B64] * 5}, {"images": [B64], "instruction": "x" * 2001}])
def test_describe_422(tmp_path, b):
    assert post(client(tmp_path, FakeProv()), "/api/describe", b).status_code == 422


def test_describe_auth_and_error(tmp_path):
    c = client(tmp_path, FakeProv(describe_exc=ProviderError("boom")))
    assert c.post("/api/describe", json={"images": [B64]}).status_code == 401
    ev = events(post(c, "/api/describe", {"images": [B64]}))
    assert [e[0] for e in ev] == ["status", "error"] and ev[1][1]["message"] == "boom"


def test_describe_429_rate_limit(tmp_path):
    c = client(tmp_path, FakeProv(), rate_limit=1)
    assert post(c, "/api/describe", {"images": [B64]}).status_code == 200
    assert post(c, "/api/describe", {"images": [B64]}).status_code == 429


# ---- /api/generate ----
def test_generate_inline_describe_order_and_single_slot(tmp_path):
    prov = FakeProv()
    c = client(tmp_path, prov, rate_limit=1)
    ev = generate(c, instruction="santa")
    assert [e[0] for e in ev] == ["status", "brief", "status", "manifest"]
    assert [e[1].get("state") for e in ev if e[0] == "status"] == ["analysing", "thinking"]
    assert ev[3][1]["refine"] is True
    assert [x[0] for x in prov.calls] == ["describe", "generate"]
    assert prov.calls[1][3] == ev[1][1]["brief"]
    assert post(c, "/api/generate", {"images": [B64]}).status_code == 429  # one slot only was used
    conn = database.connect(tmp_path)
    inputs = database.get_inputs(conn, ev[3][1]["job_id"])
    assert inputs["brief"] == ev[1][1]["brief"] and inputs["view"]["fov_deg"] == BRIEF["view"]["fov_deg"]
    assert len(inputs["images"]) == 1


def test_generate_with_brief_skips_describe(tmp_path):
    prov = FakeProv()
    c = client(tmp_path, prov)
    ev = generate(c, brief="  my brief  ")
    assert [e[0] for e in ev] == ["status", "manifest"] and ev[1][1]["refine"] is True
    assert [x[0] for x in prov.calls] == ["generate"] and prov.calls[0][3] == "my brief"
    conn = database.connect(tmp_path)
    assert database.get_inputs(conn, ev[1][1]["job_id"])["brief"] == "my brief"


def test_generate_describe_false_and_text_only(tmp_path):
    prov = FakeProv()
    c = client(tmp_path, prov)
    assert [e[0] for e in generate(c, describe=False)] == ["status", "manifest"]
    ev = events(post(c, "/api/generate", {"instruction": "a mug"}))
    assert [e[0] for e in ev] == ["status", "manifest"] and ev[1][1]["refine"] is False
    assert [x[0] for x in prov.calls] == ["generate", "generate"]


def test_generate_brief_too_long_422(tmp_path):
    c = client(tmp_path, FakeProv())
    assert post(c, "/api/generate", {"images": [B64], "brief": "x" * 8001}).status_code == 422


def test_generate_describe_error_stops(tmp_path):
    prov = FakeProv(describe_exc=ProviderError("nope"))
    ev = generate(client(tmp_path, prov))
    assert [e[0] for e in ev] == ["status", "error"]
    assert [x[0] for x in prov.calls] == ["describe"]


# ---- /api/refine ----
def test_refine_happy(tmp_path):
    prov = FakeProv(PATCH)
    c = client(tmp_path, prov)
    job = make_job(c, tmp_path)
    ev = events(post(c, "/api/refine", refine_body(job)))
    assert [e[0] for e in ev] == ["status", "patch"]
    assert ev[0][1] == {"job_id": job, "state": "checking", "round": 1}
    p = ev[1][1]
    assert p["match"] is False and p["issues"] == ["arm too low"] and p["cost_usd"] == 0.03 and p["round"] == 1
    assert p["parts"][0]["part_id"] == "arm"
    call = prov.calls[-1]
    assert call[0] == "critique" and call[5] == 1 and call[2] == base64.b64decode(PNG_B64)
    assert len(call[1]) == 1 and call[1][0].startswith(str(tmp_path / "screenshots"))
    assert "{{RULES}}" not in call[6] and "build_" in call[6]
    conn = database.connect(tmp_path)
    assert database.rounds(conn, job) == [1]


def test_refine_two_rounds_max(tmp_path):
    c = client(tmp_path, FakeProv(PATCH))
    job = make_job(c, tmp_path)
    assert post(c, "/api/refine", refine_body(job, 2)).status_code == 409  # round 1 first
    assert post(c, "/api/refine", refine_body(job, 1)).status_code == 200
    assert post(c, "/api/refine", refine_body(job, 1)).status_code == 409
    assert post(c, "/api/refine", refine_body(job, 2)).status_code == 200
    assert post(c, "/api/refine", refine_body(job, 2)).status_code == 409
    assert post(c, "/api/refine", refine_body(job, 3)).status_code == 422


def test_refine_409_cases(tmp_path):
    c = client(tmp_path, FakeProv(PATCH))
    assert post(c, "/api/refine", refine_body("nope")).status_code == 409
    job = make_job(c, tmp_path)
    conn = database.connect(tmp_path)
    # text-only job: no stored images
    ev = events(post(c, "/api/generate", {"instruction": "mug"}))
    assert post(c, "/api/refine", refine_body(ev[-1][1]["job_id"])).status_code == 409
    # not a generate job
    d = events(post(c, "/api/describe", {"images": [B64]}))[0][1]["job_id"]
    assert post(c, "/api/refine", refine_body(d)).status_code == 409
    # not done
    database.set_status(conn, job, "error", "x")
    assert post(c, "/api/refine", refine_body(job)).status_code == 409
    database.set_status(conn, job, "done")
    # too old
    conn.execute("UPDATE jobs SET created=? WHERE id=?", (time.time() - main.REFINE_MAX_AGE_S - 5, job))
    conn.commit()
    assert post(c, "/api/refine", refine_body(job)).status_code == 409
    # stored image missing
    job2 = make_job(c, tmp_path)
    for p in database.get_inputs(conn, job2)["images"]:
        __import__("os").remove(p)
    assert post(c, "/api/refine", refine_body(job2)).status_code == 409


def test_refine_validation(tmp_path):
    c = client(tmp_path, FakeProv(PATCH))
    job = make_job(c, tmp_path)
    assert post(c, "/api/refine", refine_body(job, parts=[])).status_code == 422
    big = dict(CURRENT[0], bpy_code="x" * (main.MAX_PART_CODE_CHARS + 1))
    assert post(c, "/api/refine", refine_body(job, parts=[big])).status_code == 422
    assert post(c, "/api/refine", refine_body(job, parts=[dict(CURRENT[0], bpy_code="x" * 30000)])).status_code == 200
    assert post(c, "/api/refine", refine_body(job, 2, parts=[CURRENT[0]] * 81)).status_code == 422
    assert post(c, "/api/refine", refine_body(job, brief="x" * 8001)).status_code == 422
    assert post(c, "/api/refine", refine_body(job, render=base64.b64encode(b"nope").decode())).status_code == 400
    huge = base64.b64encode(main.PNG_MAGIC + b"\0" * main.MAX_REFINE_RENDER_BYTES).decode()
    assert post(c, "/api/refine", refine_body(job, render=huge)).status_code == 413
    assert c.post("/api/refine", json=refine_body(job)).status_code == 401


def test_refine_ignores_rate_limit(tmp_path):
    c = client(tmp_path, FakeProv(PATCH), rate_limit=1)
    job = make_job(c, tmp_path)
    assert post(c, "/api/generate", {"images": [B64], "describe": False}).status_code == 429
    assert post(c, "/api/refine", refine_body(job, 1)).status_code == 200
    assert post(c, "/api/refine", refine_body(job, 2)).status_code == 200
    assert post(c, "/api/generate", {"images": [B64], "describe": False}).status_code == 429


def test_refine_429_when_busy_keeps_round(tmp_path):
    from fastapi.testclient import TestClient
    job = make_job(client(tmp_path, FakeProv(PATCH)), tmp_path)
    slow = FakeProv(PATCH, delay=0.5)
    app2 = main.create_app(slow, "tok", workspace=tmp_path, allowed_hosts={"testserver"})
    c2 = TestClient(app2)
    import threading
    t = threading.Thread(target=lambda: post(c2, "/api/describe", {"images": [B64]}))
    t.start()
    time.sleep(0.2)
    assert post(c2, "/api/refine", refine_body(job)).status_code == 429
    t.join()
    conn = database.connect(tmp_path)
    assert database.rounds(conn, job) == []
    assert post(c2, "/api/refine", refine_body(job)).status_code == 200


def test_refine_invalid_patch_error_event(tmp_path):
    bad = {"match": False, "issues": [], "parts": [dict(ARM_PART, part_id="ghost")]}
    c = client(tmp_path, FakeProv(bad))
    job = make_job(c, tmp_path)
    ev = events(post(c, "/api/refine", refine_body(job)))
    assert [e[0] for e in ev] == ["status", "error"] and "ghost" in ev[1][1]["message"]
    conn = database.connect(tmp_path)
    assert conn.execute("SELECT status FROM refine_rounds").fetchone()[0] == "error"
    assert post(c, "/api/refine", refine_body(job)).status_code == 409  # attempt still counted


def test_refine_provider_error_and_match(tmp_path):
    c = client(tmp_path, FakeProv(critique_exc=ProviderError("bad")))
    job = make_job(c, tmp_path)
    ev = events(post(c, "/api/refine", refine_body(job)))
    assert ev[1][0] == "error" and ev[1][1]["message"] == "bad"
    c = client(tmp_path / "m", FakeProv({"match": True, "issues": [], "parts": []}))
    job = make_job(c, tmp_path / "m")
    ev = events(post(c, "/api/refine", refine_body(job)))
    assert ev[1][1]["match"] is True and ev[1][1]["parts"] == []


# ---- keepalive ----
def test_keepalive_emitted_with_slow_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "KEEPALIVE_S", 0.05)
    c = client(tmp_path, FakeProv(delay=0.3))
    r = post(c, "/api/describe", {"images": [B64]})
    assert r.text.count(": keepalive\n\n") >= 2
    blocks = [b for b in r.text.split("\n\n") if b.strip() and not b.startswith(":")]
    assert [b.split("\n")[0] for b in blocks] == ["event: status", "event: brief"]
