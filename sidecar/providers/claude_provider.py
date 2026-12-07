"""Provider that shells out to the Claude CLI (no tools, image embedded as base64)."""
import asyncio
import base64
import json
import re

from sidecar import config
from sidecar.manifest import ManifestError, func_arity, parse_manifest, parse_part
from sidecar.providers.base import BaseProvider, ProviderError

PROMPT = "Generate the asset manifest JSON for the object in the screenshot(s). Reply with JSON only."
SWAP_PROMPT = "Replace this part. Reply with ONE part JSON object only. Context: "
LIGHTING_PROMPT = "Estimate the lighting. Reply with the lighting JSON object only. Light click point (origin bottom-left): "
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _image_block(b64):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}


def extract_json(text):
    """Strip markdown code fences, or fall back to the outermost {...} span."""
    m = _FENCE.search(text)
    if m:
        return m.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1]
    return text.strip()


class ClaudeCliProvider(BaseProvider):
    def __init__(self, binary=None, model=None, timeout=300):
        self.binary = binary if binary is not None else config.CLAUDE_BIN
        self.model = model if model is not None else config.CLAUDE_MODEL
        self.timeout = timeout

    def build_argv(self, system_prompt):
        argv = [self.binary, "-p", "--input-format", "stream-json",
                "--output-format", "stream-json", "--verbose"]
        if self.model:
            argv += ["--model", self.model]
        argv += ["--tools", "", "--no-session-persistence", "--system-prompt", system_prompt]
        return argv

    async def _run(self, system_prompt, content):
        line = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.build_argv(system_prompt),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as e:
            raise ProviderError(f"cannot start claude CLI '{self.binary}': {e}")
        try:
            out, err = await asyncio.wait_for(proc.communicate(line.encode()), self.timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise ProviderError(f"claude CLI timed out after {self.timeout}s")
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            raise ProviderError(
                f"claude CLI exited with code {proc.returncode}: {err.decode(errors='replace').strip()[:500]}")

        result = None
        for raw in out.decode(errors="replace").splitlines():
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                result = event
        if result is None:
            raise ProviderError("claude CLI produced no result event")
        if result.get("is_error") or not isinstance(result.get("result"), str):
            raise ProviderError(f"claude CLI reported an error: {str(result.get('result'))[:500]}")
        return result["result"], result.get("total_cost_usd")

    async def generate(self, image_paths, instruction, system_prompt):
        content = []
        for image_path in image_paths:
            with open(image_path, "rb") as f:
                content.append(_image_block(base64.b64encode(f.read()).decode("ascii")))
        text_block = PROMPT
        if instruction:
            text_block += "\n\nUser instructions: " + instruction
        content.append({"type": "text", "text": text_block})
        text, cost = await self._run(system_prompt, content)
        try:
            manifest = parse_manifest(extract_json(text))
        except ManifestError as e:
            raise ProviderError(f"invalid manifest from claude CLI: {e}")
        return manifest.model_dump(), cost

    async def swap_part(self, part_id, bpy_code, attach_to, bbox, instruction, images, system_prompt):
        context = {"part_id": part_id, "current_bpy_code": bpy_code, "attach_to_anchors": attach_to,
                   "bbox": bbox, "instruction": instruction or ""}
        content = [_image_block(base64.b64encode(b).decode("ascii")) for b in images]
        content.append({"type": "text", "text": SWAP_PROMPT + json.dumps(context)})
        text, cost = await self._run(system_prompt, content)
        try:
            part = parse_part(extract_json(text), part_id, set(attach_to),
                              func_arity(bpy_code, f"build_{part_id}"))
        except ManifestError as e:
            raise ProviderError(f"invalid part from claude CLI: {e}")
        return part.model_dump(), cost

    async def lighting(self, image_b64, point, instruction, system_prompt):
        text_block = LIGHTING_PROMPT + f"u={point['u']}, v={point['v']}"
        if instruction:
            text_block += "\n\nUser instructions: " + instruction
        text, cost = await self._run(system_prompt, [_image_block(image_b64), {"type": "text", "text": text_block}])
        try:
            return json.loads(extract_json(text)), cost
        except json.JSONDecodeError as e:
            raise ProviderError(f"invalid lighting JSON from claude CLI: {e}")
