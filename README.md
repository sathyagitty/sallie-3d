# Sallie 3D

Blender extension plus a local FastAPI sidecar. Paste a screenshot of an object and Sallie 3D builds it as a modular `bpy` asset made of separate parts. You can then regenerate a single part.

## Requirements

- Blender 5.3 or newer (`blender_version_min = "5.3.0"`).
- The `claude` CLI on your PATH, logged in. The sidecar runs `claude -p`.
- A clipboard image tool.
  - Linux: `wl-paste` (Wayland) or `xclip` (X11).
  - macOS: `pngpaste`. This path is untested.
- Python 3 and [`uv`](https://docs.astral.sh/uv/) or `python3 -m venv`, to build the sidecar venv.

## Setup

From the repo root:

```sh
python3 -m venv sidecar/.venv
sidecar/.venv/bin/pip install -r sidecar/requirements.txt
```

With uv instead:

```sh
uv venv sidecar/.venv
uv pip install --python sidecar/.venv/bin/python -r sidecar/requirements.txt
```

Optional environment variables: `SALLIE_CLAUDE_BIN` (default `claude`) and `SALLIE_CLAUDE_MODEL` (default empty, so the CLI default model is used).

## Run the sidecar

From the repo root:

```sh
sidecar/.venv/bin/python -m sidecar.main
```

It listens on `127.0.0.1:8765`. On each launch it writes `workspace/session.json` with the port and a new bearer token. Restart it whenever you want a new token.

## Install the extension

1. Build the zip: `blender --command extension build --source-dir extension --output-dir .` (or zip the contents of `extension/`).
2. In Blender: Preferences > Get Extensions > Install from Disk, pick the zip, and enable "Sallie 3D".
3. In the extension's preferences, set **Repository Path** to this repo's folder. The extension reads `workspace/session.json` from there. If it is empty, the folder above the extension's own directory is used.
4. Turn on **Online Access** (Preferences > System > Network). Both operators refuse to run without it.

## Use

Open the 3D viewport sidebar (N) and go to the **Sallie 3D** tab.

- **Prompt**: the text box at the top of the panel. It is shared by Paste and Swap, and it is kept after a job so you can iterate. Only the screenshot tray clears.
- **Generate 3D**: clicking it opens a dialog that shows the staged screenshots and an editable Prompt box. Press Generate to run. With an empty tray the clipboard image is staged first. If the clipboard has no image but the prompt has text, only the text is sent. The parts are built at the 3D cursor, and a print-bed reveal animation plays when the build finishes.
- **Add Image File**: next to Add Screenshot in the panel and in the dialogs. Opens a file browser where you can pick one or more images (JPG, PNG and anything else Blender can read; HEIC is not supported) to stage as references, up to 4 in total.
- **Swap Selected Part**: select any object that belongs to a part, then click the button. The dialog shows the staged screenshots and the Prompt. Press Swap to run. At least one screenshot or a prompt is required. Only the selected part is regenerated and replaced. Its parent link and attach points are kept.

Progress and errors show in the panel's status line.

## Generate Lighting

Matches the lighting of a reference image. Claude returns JSON only (light type, colors, softness, key/fill ratio). No code from the model is executed. The light direction comes from your click.

1. Stage the reference image in the tray (Add Screenshot or Add Image File).
2. Click **Pick Light**. The image opens in an Image Editor window. Click the brightest spot on the image. Esc or right-click cancels. The pick window closes itself afterwards.
3. Select any object of a Sallie asset. **Generate Lighting** stays greyed out until a point is picked, and it needs a selected Sallie asset and a staged image.
4. Click **Generate Lighting**. It creates the `<asset>_lighting` collection. Running it again replaces that collection.

It also assigns `Sallie_World` to the scene, replacing the current world. Lighting does not clear the tray (only Generate 3D does).

## Security notes

- The sidecar binds to `127.0.0.1` only.
- Every request needs a per-launch bearer token. It lives in `workspace/session.json`, created with mode `0600`.
- Generated `bpy` code is checked against an AST allowlist sandbox in the sidecar. The extension re-validates it before running it, with a restricted `__builtins__` and a 10 second build deadline per part.
- The `claude` CLI runs with no tools (`--tools ""`) and no session persistence. The image is sent inline, so the model can't read files or run commands.

## Known limitations

- Cost is not tracked or capped. The CLI reports it per job, but nothing stores or limits it.
- Swapped parts are not stored in the database.
- A swapped object gets a `.001` name suffix.
- Only the Claude CLI provider exists. The macOS clipboard path is untested.
