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

## Accuracy: brief and self-check

With reference images staged, **Generate 3D** works in two extra steps.

- **Brief**: Claude first reads the images and writes a build brief (proportions as fractions of height, part sizes and positions, poses, colours). It is stored in the Blender Text `Sallie Brief`. The panel and the Generate dialog show its first lines. To read or change it first, click **Describe**, then **Edit Brief** (opens the Text in an editor window; the web app has a Brief textarea). **Clear Brief** removes it. Generate 3D uses the existing brief and skips the analysis. Your Prompt is kept separately and wins if it conflicts with the brief. Adding, removing or clearing staged images clears the brief. Text-only generation has no brief and no self-check.
- **Self-check** (checkbox "Self-check (2 rounds)", on by default): after the build, Blender renders the asset from the reference's angle and Claude compares it with the reference. It can rewrite parts to fix the biggest differences, for up to 2 rounds. Fixes are applied in place, without the reveal animation. The status line shows "Checking... round n/2". **Cancel** (panel and web app) stops it, and the asset is always kept. The tray clears when the check ends.

Cost: one Generate can make up to 4 Claude calls (describe, generate, 2 checks). The status line shows the summed cost. Check renders use the Standard view transform with neutral light if the scene has none, so they can look different from your viewport.

## Generate Lighting

Matches the lighting of a reference image. Claude returns JSON only (light type, colors, softness, key/fill ratio). No code from the model is executed. The light direction comes from your click.

1. Stage the reference image in the tray (Add Screenshot or Add Image File).
2. Click **Pick Light Point**. The image opens in an Image Editor window. Click the brightest spot on the image. Esc or right-click cancels. The pick window closes itself afterwards.
3. Select any object of a Sallie asset. **Generate Lighting** stays greyed out until a point is picked, and it needs a selected Sallie asset and a staged image.
4. Click **Generate Lighting**. It creates the `<asset>_lighting` collection. Running it again replaces that collection.

It also assigns `Sallie_World` to the scene, replacing the current world. Lighting does not clear the tray (only Generate 3D does).

## Web App

A local browser UI for the same features, with a live orbitable 3D view of the scene. It runs only on your machine. The sidecar serves it at `http://127.0.0.1:8765/app/`.

**Open it:** start the sidecar, then click **Open Web App** in the Sallie 3D panel (the box at the bottom). Your browser opens with a launch link. The link works once, so reload from the panel button to get a fresh one (the sidecar also prints one at startup, valid 5 minutes). **Disconnect Web App** stops the link to Blender. Online Access must be on.

**Controls** (the header shows whether Blender is connected):

- **Reference images**: drop, paste or choose up to 4 images. Add image, Clear, and the X on a thumbnail work like the tray in Blender.
- **Prompt**: the same shared prompt as in Blender.
- **Generate 3D**: builds a new asset at the 3D cursor from the tray and prompt.
- **Swap Selected Part**: regenerates the selected part from the tray and prompt.
- **Parts**: lists each asset and its parts. Click a part (or click it in the 3D view) to select it, in the browser and in Blender.
- **Pick Light**: choose a reference image and click its brightest spot.
- **Generate Lighting**: lights the selected asset (or the first one) using the point you picked and your current 3D view angle.
- **3D view**: orbit, zoom and pan with the mouse. It shows a GLB export of the Blender scene and refreshes after edits.

**Blender stays the source of truth.** The browser only sends commands (never code) and draws what Blender reports. Blender applies each command, so every change shows up in the scene and the file you save.

**Security:** the sidecar listens on `127.0.0.1` only. The launch link is single use and trades for a separate session token that the page keeps for the tab only. Every call needs that token. Requests from other sites or with a foreign Host header are rejected, so a web page you visit can't drive the app.

**Limits:**

- Area lights are not in the GLB view yet. Sun lights and the world are, so lighting results can look different from Blender.
- Changes made from the browser are not in Blender's undo history.
- With an empty tray, Generate 3D from the browser still stages the clipboard image first.
- Not every browser state is tested yet. Materials and textures are not in the web app yet.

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
