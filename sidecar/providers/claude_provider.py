"""Provider that shells out to the Claude CLI (no tools, image embedded as base64)."""
import asyncio
import base64
import json
import re

from sidecar import config
from sidecar.brief import BriefError, parse_brief
from sidecar.critique import PatchError, parse_patch
from sidecar.manifest import ManifestError, func_arity, parse_manifest, parse_part
from sidecar.providers.base import BaseProvider, ProviderError

PROMPT = "Generate the asset manifest JSON for the object in the screenshot(s). Reply with JSON only."
SWAP_PROMPT = "Replace this part. Reply with ONE part JSON object only. Context: "
DESCRIBE_PROMPT = "Analyse the object in the screenshot(s) and write the build brief. Reply with the brief JSON object only."
BRIEF_HEADER = "Build brief (follow sizes, positions, poses and colours exactly; the user instructions above win on conflict):\n"
CRITIQUE_PROMPT = "Compare the final image (a render of the current asset) with the reference screenshot(s) above. Reply with the patch JSON object only."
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
    def __init__(self, binary=None, model=None, timeout=900):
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

    @staticmethod
    def _image_blocks(image_paths):
        blocks = []
        for image_path in image_paths:
            with open(image_path, "rb") as f:
                blocks.append(_image_block(base64.b64encode(f.read()).decode("ascii")))
        return blocks

    async def generate(self, image_paths, instruction, system_prompt, brief=None):
        content = self._image_blocks(image_paths)
        text_block = PROMPT
        if instruction:
            text_block += "\n\nUser instructions: " + instruction
        if brief:
            text_block += "\n\n" + BRIEF_HEADER + brief
        content.append({"type": "text", "text": text_block})
        text, cost = await self._run(system_prompt, content)
        try:
            manifest = parse_manifest(extract_json(text))
        except ManifestError as e:
            raise ProviderError(f"invalid manifest from claude CLI: {e}")
        return manifest.model_dump(), cost

    async def describe(self, image_paths, instruction, system_prompt):
        text_block = DESCRIBE_PROMPT
        if instruction:
            text_block += "\n\nUser instructions: " + instruction
        content = self._image_blocks(image_paths) + [{"type": "text", "text": text_block}]
        text, cost = await self._run(system_prompt, content)
        try:
            return parse_brief(extract_json(text)).model_dump(), cost
        except BriefError as e:
            raise ProviderError(f"invalid brief from claude CLI: {e}")

    async def critique(self, ref_paths, render_png, brief, parts, round_no, system_prompt):
        content = self._image_blocks(ref_paths)
        content.append({"type": "text", "text": "Build brief:\n" + (brief or "(none)")})
        content.append(_image_block(base64.b64encode(render_png).decode("ascii")))
        content.append({"type": "text", "text": (
            f"{CRITIQUE_PROMPT}\n\nThis is check round {round_no} of 2. Current parts: "
            + json.dumps(parts, separators=(",", ":")))})
        text, cost = await self._run(system_prompt, content)
        try:
            return parse_patch(extract_json(text), parts).model_dump(), cost
        except PatchError as e:
            raise ProviderError(f"invalid patch from claude CLI: {e}")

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
