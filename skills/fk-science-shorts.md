# Pitch five English science Shorts and produce the selected idea in FlowKit.

Invoke `/fk-science-shorts` or `/fk-science-shorts <area of interest>`. Use English for every interaction and production asset.

## Pitch and wait

Read `master_prompt_ai_science_shorts.txt` at the repository root. Check `GET /health` at `http://127.0.0.1:8100` as usual. The first turn needs only research: even if Flow is offline, present the five sourced ideas in the master prompt's format and wait for the user's choice. A niche narrows the pitches. A reply selecting a number, title or custom topic starts production. Keep the selection attached to the original menu.

## Research and plan the selected short

Verify the selected mechanism against primary research or authoritative documentation before scripting. Save the claim-to-source notes, visual evidence and timed English shot plan in `.omc/research/<slug>.md`. Use the master prompt's reference and shot directions. Aim for 6–8 shots, a 30–50 s final cut and a short spoken line per shot. Record the FlowKit project, video and scene IDs in the plan as they are created so interrupted runs can resume.

## Prepare FlowKit

1. Check `/health` for `extension_connected: true`, `/api/flow/status` for `connected: true` and `omni_video_family: "macaron_cookie"` (Omni 1.2 Flash), and `/api/providers/status` for the Flow provider. In `GET /api/models`, the effective image default (`image_models[default_image_model]` or the default wire ID itself) must be `BELUGA` for Nano Banana 2.1. The batch worker uses this server-wide image setting. If a model differs, report the actual setting before submitting media. The server reads `OMNI_VIDEO_FAMILY` for the Omni version. Confirm the local OmniVoice URL, key and `SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID` are set without printing credentials.
2. Create the selected project with `POST /api/projects`. Include the researched `story`, `language: "en"`, `material: "realistic"`, `video_model_family: "omni_flash"`, `allow_voice: false`, `allow_music: false` and reference entries in `characters`. Each entry has a unique English `name`, appropriate `entity_type` and evidence-based `description`. Create a vertical video with `POST /api/videos` using its `project_id`, English `title`, `orientation: "VERTICAL"` and `target_duration_s`.
3. Create independent shots with `POST /api/scenes` using `video_id`, consecutive `display_order` starting at zero, `chain_type: "ROOT"`, action-only `prompt`, `video_prompt` (ending with explicit `Audio:` and `SFX:` foley cues so clips carry grounded sound and trigger matching documentary SFX) and exact reference names in `character_names`. Set each spoken line with `PATCH /api/scenes/{sid}` using `narrator_text`. Keep English graphic callouts in `output/<slug>/overlays.json` (keyed by scene index `"0"`, `"1"`, ... with `label` and optional `callouts`).

## Time the edit with Zhan

From the repo root on the FlowKit host, run:

```sh
python -m tools.science_shorts_voice VIDEO_ID
```

This reads the stored lines and renders them with the OmniVoice engine, English language, `SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID`, and a calm documentary pace (`0.90` default, overridden via `--speed` or `SCIENCE_SHORTS_OMNIVOICE_SPEED`). It prints each measured duration and saves the canonical `tts/scene_NNN_ID.wav` under the project output directory. On a resumed run, pass repeatable `--scene N` arguments for missing or edited lines. The command voices every selected line again.

Allow about `0.15 s` lead-in and `0.75 s` pause after each line (`cut ≈ tts + 0.90 s`). Pick the smallest Omni duration of 4, 6, 8 or 10 s that covers the line and its pause. Rewrite and revoice a line if it exceeds that limit, or adjust the script if total edited time falls outside 30–50 s. Patch each scene's `duration` and `video_prompt` to match the actual source clip. An 8 s clip uses 0–3, 3–6 and 6–8 s beats. Place the visual reveal inside the portion retained for the narration.

## Generate and review

Use one `POST /api/requests/batch` per stage with a `requests` array. Set `provider: "flow"` on **every** item. Store the returned request IDs. Poll `GET /api/requests/batch-status` with the indicated filter until `done`. Verify current request outcomes and asset IDs before advancing, including after a retry.

| Stage | Batch items | Poll filter and completion check |
| --- | --- | --- |
| Entity references | `GENERATE_CHARACTER_IMAGE` with `character_id`, `project_id`. Locations use landscape, other entities portrait. | `project_id` and `type`. Check every linked entity has a UUID `media_id` via `GET /api/projects/{pid}/characters`. Inspect the anatomy or geometry that later shots depend on, then run `python -m tools.science_shorts_media clean-refs PROJECT_ID` to erase the corner Gemini logo and re-upload clean reference `media_id`s. |
| Scene stills | `GENERATE_IMAGE` with `scene_id`, `project_id`, `video_id`, `orientation: "VERTICAL"`. | `video_id`, `type`, `orientation`. Check every scene has a UUID `vertical_image_media_id` and the intended reference and action are visible. Before starting motion, run `python -m tools.science_shorts_media clean-stills VIDEO_ID` (or `--scene N` after regenerating a still) so the Gemini corner logo is removed locally and re-uploaded as the clean first frame. |
| Motion | `GENERATE_VIDEO` with the same scene IDs and orientation. The worker animates each approved clean still as the first frame. | Same filter with the video request type. Check every scene has a playable `vertical_video_url`, then run `python -m tools.science_shorts_media clean-videos VIDEO_ID` (or `--scene N` after regenerating a clip) to erase the Flow corner logo and point scenes at the clean local clips under `clips/` (and `4k/`). |

Run a light review using `POST /api/videos/{vid}/review?project_id={pid}&mode=light&orientation=VERTICAL` (which reads the cleaned local clips; or `POST /api/videos/{vid}/review-sheets` + inspect sheets + `POST /api/videos/{vid}/review-submit` when no CLI reviewer is configured). Also compare each illustrated mechanism with its cited source. For a failed shot (score below 7.5 or a factual error), patch the affected prompt, regenerate the affected asset via batch, re-clean the regenerated still (`clean-stills --scene N`) or clip (`clean-videos --scene N`), and review again. Correcting a still invalidates its downstream clip. Allow at most two review/regeneration cycles and report unresolved scenes before final assembly.

## Deliver

Run the dedicated Science Shorts assembler from the repo root:

```sh
python -m tools.science_shorts_assemble VIDEO_ID
```

This trims the cleaned `clips/` (or `4k/`) scenes to `0.15 s` lead-in + Zhan WAV + `0.75 s` pause, mixes Zhan narration with native clip ambience and procedural/sample documentary SFX (cut whooshes, label chimes, and prompt-matched foley from `assets/sfx/`), burns large mobile-readable bold English ASS captions (`76 px` speech captions, `42 px` section labels, `48 px` callouts from `overlays.json`) onto `1080 × 1920`, and loudness-normalizes the master MP4. Verify the final MP4 with ffprobe for portrait dimensions, audio and 30–50 s duration. Play the opening and ending and check caption legibility, SFX presence, the last spoken word, and that no Gemini/Flow corner watermark remains in any frame. Return the local MP4 link, actual runtime and the research notes.
