# Sallie 3D — Full Build Plan

**Overview:** A Blender 4.2–5.2+ Extension paired with a local FastAPI sidecar that converts pasted screenshots into modular, production-ready 3D assets (Cycles, EEVEE, GLB/Three.js). Assets materialize in the viewport via a non-blocking, layer-by-layer "3D Print" reveal animation while you keep working, and individual sub-parts (e.g., a mug handle) can be marked and swapped using new reference screenshots without regenerating the entire model.

**Primary AI Providers:** Claude Opus 5.5 (CLI login or API key) and xAI Grok (Responses API + structured outputs) via a provider-agnostic adapter.

---

## 1. Repository & Portable Directory Structure

The entire stack lives inside one self-contained directory so it stays portable across Ubuntu Linux and macOS (Apple Silicon) without polluting the host OS or `.blend` files.

```text
sallie-3d/
├── extension/                       # Blender 4.2–5.2+ Extension
│   ├── blender_manifest.toml        # Declares network, clipboard, files permissions
│   ├── __init__.py                  # Registers N-panel, operators, timers
│   ├── ui_panel.py                  # Sidebar UI (Paste Screenshot, Part Swap, Provider toggle)
│   ├── clipboard.py                 # Cross-platform image grab (macOS pbpaste / Ubuntu xclip/wl-paste)
│   ├── print_animator.py            # Geometry Nodes Z-slice "3D Print" reveal + bpy.app.timers
│   ├── part_manager.py              # Tracks part collections, bounding boxes, and anchor points
│   └── client.py                    # Async HTTP/SSE client talking to local sidecar (127.0.0.1:8765)
├── sidecar/                         # Local FastAPI Backend (isolated .venv)
│   ├── main.py                      # FastAPI server, rate limits, SSE job stream
│   ├── config.py                    # Keyring / .env loader, daily spend cap
│   ├── database.py                  # SQLite (WAL mode) for jobs, manifests, and cost tracking
│   ├── sandbox.py                   # Python AST validator blocking unsafe imports/calls
│   ├── providers/
│   │   ├── base.py                  # Abstract BaseProvider interface
│   │   ├── claude_provider.py       # Opus 5.5 via Claude CLI subprocess OR Anthropic API
│   │   └── grok_provider.py         # Grok (Responses API + json_schema + prompt_cache_key)
│   └── prompts/
│       ├── full_asset.md            # System prompt for modular bpy generation
│       └── part_swap.md             # System prompt for localized part replacement
├── workspace/                       # Gitignored local cache (screenshots, manifests, SQLite DB)
├── .env.example                     # Template for API keys (never commit .env)
└── README.md                        # Demo GIF, setup, and Grok Builders notes
```

---

## 2. Core Data Contract (Localized Part-Swapping)

To replace *only* a single component (like a mug handle) without touching the rest of the asset, the AI never outputs a monolithic script. Both Opus 5.5 and Grok return a strict JSON **Asset Manifest** containing independent, modular `bpy` functions.

```json
{
  "asset_id": "ceramic_mug_01",
  "parts": [
    {
      "part_id": "mug_body",
      "parent": null,
      "anchor_points": {
        "handle_top": [0.045, 0.0, 0.075],
        "handle_bottom": [0.045, 0.0, 0.020]
      },
      "material": "matte_ceramic_white",
      "bpy_code": "def build_mug_body(collection): ..."
    },
    {
      "part_id": "mug_handle",
      "parent": "mug_body",
      "attach_to": ["handle_top", "handle_bottom"],
      "material": "matte_ceramic_white",
      "bpy_code": "def build_mug_handle(collection, anchors): ..."
    }
  ]
}
```

### Part-Swap Execution Flow
1. User selects `mug_handle` in the Blender viewport (or marks a region).
2. User pastes a new reference screenshot or enters a text prompt (e.g., *"ergonomic square handle"*).
3. The extension sends **only** `mug_handle`'s current `bpy_code`, its `attach_to` anchor coordinates, its bounding box, and the new screenshot to `/api/swap-part`.
4. The sidecar reuses the session's `prompt_cache_key` (on Grok's Responses API) to minimize latency and token cost, receives only the updated `build_mug_handle()` function, validates it via the AST sandbox, removes the old handle object, and runs the 3D-print reveal animation exclusively on the new handle.

---

## 3. Security, Auth & Sandbox Architecture

* **Dual Auth (CLI Login + BYOK API Keys):**
  * **CLI Mode:** Spawns `claude` (for Opus 5.5 subscription users) or a local CLI wrapper via `asyncio.create_subprocess_exec` with no shell interpolation (`shell=False`).
  * **API Mode:** Reads `XAI_API_KEY` or `ANTHROPIC_API_KEY` from the OS keyring (`keyring` library) or sidecar `.env`. Keys are **never** stored in Blender preferences or `.blend` files.
* **AST Code Sandbox (`sidecar/sandbox.py`):**
  * Before Blender executes any AI-generated `bpy_code`, the sidecar parses it using Python's `ast` module.
  * **Allowlist:** Permits `bpy`, `bmesh`, `mathutils`, `math`, and standard Python data structures.
  * **Hard Block:** Rejects `os`, `sys`, `subprocess`, `shutil`, `socket`, `urllib`, `open()`, `eval()`, `exec()`, and `__import__`.
* **Local Network & Spend Protection:**
  * Bind FastAPI strictly to `127.0.0.1` with a per-launch random bearer token shared with the Blender extension.
  * Track estimated token/vision cost per job in SQLite (WAL mode) and enforce a configurable daily spend cap (circuit breaker).
* **Blender Extension Permissions:**
  * Declare `network`, `clipboard`, and `files` explicitly in `blender_manifest.toml` and respect `bpy.app.online_access`.

---

## 4. The "3D Print" Viewport Animation Engine

Designed to keep Blender 100% responsive while the AI generates and compiles geometry:

1. **Thinking State (Background Thread):**
   * Upon pasting a screenshot, Blender spawns a lightweight wireframe bounding box ("print bed") with a pulsing Z-axis scan ring.
   * All AI requests run asynchronously in the sidecar; the user can continue orbiting, modeling, or working elsewhere in the scene.
2. **Printing State (`bpy.app.timers`):**
   * Once validated `bpy` code returns, Blender constructs the mesh inside a **Geometry Nodes Z-Slice Modifier** (using a `Delete Geometry` or `Mesh Boolean` node driven by a `Print_Progress` float from `0.0` to `1.0`).
   * An emissive laser ring tracks the exact Z-height of the slice, creating a smooth layer-by-layer reveal.
   * When `Print_Progress` reaches `1.0`, the modifier is automatically removed, leaving a clean, editable mesh with procedural PBR materials.

---

## 5. Phased Implementation Plan (v0.1 MVP)

### Phase 1: Portable Repo, Sidecar & Sandbox
* Initialize the `/sallie-3d` repository with isolated Python `.venv` inside `/sidecar`.
* Implement `config.py` (OS keyring + `.env` fallback), `database.py` (SQLite WAL mode for jobs & spend caps), and `sandbox.py` (Python AST allowlist validator).
* Build `BaseProvider` and wire both `claude_provider.py` (Opus 5.5 CLI/API) and `grok_provider.py` (Grok Responses API with `json_schema`).

### Phase 2: Blender Extension & 3D-Print Reveal
* Set up `extension/blender_manifest.toml` and the N-panel UI (`ui_panel.py`) with **Paste Screenshot**, **Provider Toggle**, and **Swap Selected Part** buttons.
* Implement cross-platform clipboard image capture (`clipboard.py`) for macOS and Ubuntu.
* Build `print_animator.py` with the Geometry Nodes Z-slice reveal modifier, emissive scan ring, and `bpy.app.timers` loop.

### Phase 3: End-to-End Image-to-Modular-3D Pipeline
* Author `prompts/full_asset.md` to enforce clean, modular `bpy` functions with explicit `anchor_points`.
* Connect `client.py` to the sidecar's `/api/generate` SSE stream so Blender spawns the print bed immediately and animates the real mesh as soon as it arrives.

### Phase 4: Localized Part-Swapping & Demo Polish
* Implement `part_manager.py` to store part metadata on Blender collections/objects (custom properties) and extract bounding boxes + anchors on selection.
* Author `prompts/part_swap.md` and wire `/api/swap-part` so only the selected sub-object regenerates and re-prints in place.
* Record a 30-second demo video (paste mug screenshot → watch it 3D-print in viewport → select handle → paste new handle reference → watch only the handle re-print) and publish the sanitized repo for your **Grok for Builders** application.