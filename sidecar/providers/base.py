"""Provider interface: turns a screenshot into an asset manifest."""
from abc import ABC, abstractmethod


class ProviderError(RuntimeError):
    """Raised when a provider call fails (exit code, timeout, bad output)."""


class BaseProvider(ABC):
    @abstractmethod
    async def generate(self, image_paths, instruction, system_prompt, brief=None):
        """Return (manifest_dict, cost_usd or None) for the screenshots at image_paths (0-4), optional text instruction (None if absent) and optional build brief text."""

    @abstractmethod
    async def swap_part(self, part_id, bpy_code, attach_to, bbox, instruction, images, system_prompt):
        """Return (new_part_dict, cost_usd or None); images is a list of PNG bytes (may be empty); instruction may be None."""

    async def lighting(self, image_b64, point, instruction, system_prompt):
        """Return (lighting_dict, cost_usd or None) for a base64 PNG, click point {"u","v"} and optional instruction."""
        raise ProviderError("lighting not supported")

    async def describe(self, image_paths, instruction, system_prompt):
        """Return (brief_dict, cost_usd or None) analysing the screenshots at image_paths (1-4)."""
        raise ProviderError("describe not supported")

    async def critique(self, ref_paths, render_png, brief, parts, round_no, system_prompt):
        """Return (patch_dict, cost_usd or None) comparing render_png (bytes) with the reference images at ref_paths."""
        raise ProviderError("critique not supported")
