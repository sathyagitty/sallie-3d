"""Provider interface: turns a screenshot into an asset manifest."""
from abc import ABC, abstractmethod


class ProviderError(RuntimeError):
    """Raised when a provider call fails (exit code, timeout, bad output)."""


class BaseProvider(ABC):
    @abstractmethod
    async def generate(self, image_paths, instruction, system_prompt):
        """Return (manifest_dict, cost_usd or None) for the screenshots at image_paths (0-4) and optional text instruction (None if absent)."""

    @abstractmethod
    async def swap_part(self, part_id, bpy_code, attach_to, bbox, instruction, images, system_prompt):
        """Return (new_part_dict, cost_usd or None); images is a list of PNG bytes (may be empty); instruction may be None."""

    async def lighting(self, image_b64, point, instruction, system_prompt):
        """Return (lighting_dict, cost_usd or None) for a base64 PNG, click point {"u","v"} and optional instruction."""
        raise ProviderError("lighting not supported")
