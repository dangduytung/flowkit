# Pitch five science Shorts and produce bilingual English + Vietnamese (or single-language) Shorts in FlowKit.

Invoke `/fk-science-shorts` or `/fk-science-shorts <area of interest>`. Keep all instructions, research verification, and Google Flow visual/motion prompts in English; by default produce **both English (`en`) and Vietnamese (`vi`)** final Shorts from one shared set of visuals (`SCIENCE_SHORTS_LANGUAGES=en,vi`), or produce **only the single requested language** (`--lang en` or `--lang vi`) whenever the user specifies one language only.

## Language selection rule

- **Default (bilingual)**: Produce two synchronized `1080 × 1920` master MP4s (`<slug>_en_final.mp4` and `<slug>_vi_final.mp4`), sharing the same Flow references, scene stills, and motion clips while rendering separate English and Vietnamese narration, ASS subtitles, and screen overlays.
- **Single-language override**: If the user asks for only English or only Vietnamese (e.g., "English only" or "chỉ tiếng Việt"), produce only that one requested language (`--lang en` or `--lang vi`).

## Pitch and wait

Read `master_prompt_ai_science_shorts.txt` at the repository root. Check `GET /health` at `http://127.0.0.1:8100` as usual. The first turn needs only research: even if Flow is offline, present the five sourced ideas in the master prompt's format and wait for the user's choice. A niche narrows the pitches. A reply selecting a number, title or custom topic starts production. Keep the selection attached to the original menu.

## Research and plan the selected short

Verify the selected mechanism against primary research or authoritative documentation before scripting. Save the claim-to-source notes, visual evidence, and timed shot plan (with spoken lines for each active language: `en` and `vi` by default, or only the selected language) in `.omc/research/<slug>.md`. Use the master prompt's reference and shot directions: open with a visceral visual hook, alternate framing scales across shots (wildlife action, macro, transparent cutaway, and a verified human/everyday comparison in the hook or payoff), aim for 6–8 shots, a 30–50 s final cut per language, and one crisp spoken line per shot. Record the FlowKit project, video, and scene IDs in the plan as they are created so interrupted runs can resume.

## Prepare FlowKit

1. Check `/health` for `extension_connected: true`, `/api/flow/status` for `connected: true` and `omni_video_family: "macaron_cookie"` (Omni 1.2 Flash), and `/api/providers/status` for the Flow provider. In `GET /api/models`, the effective image default (`image_models[default_image_model]` or the default wire ID itself) must be `BELUGA` for Nano Banana 2.1. The batch worker uses this server-wide image setting. If a model differs, report the actual setting before submitting media. The server reads `OMNI_VIDEO_FAMILY` for the Omni version. Confirm the local OmniVoice URL, key, `SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID`, and `SCIENCE_SHORTS_LANGUAGES` are set without printing credentials.
2. Create the selected project with `POST /api/projects`. Include the researched `story`, `language: "en"`, `material: "realistic"`, `video_model_family: "omni_flash"`, `allow_voice: false`, `allow_music: false`, and reference entries in `characters`. Each entry has a unique English `name`, appropriate `entity_type`, and evidence-based `description`. Create a vertical video with `POST /api/videos` using its `project_id`, English `title`, `orientation: "VERTICAL"`, and `target_duration_s`.
3. Create independent shots with `POST /api/scenes` using `video_id`, consecutive `display_order` starting at zero, `chain_type: "ROOT"`, English action-only `prompt` (with no embedded text), English `video_prompt` (leading with an energetic 0–2 s hook beat and ending with explicit `Audio:` and `SFX:` foley cues covering biological pulses, scan sweeps, and motion whooshes so clips carry grounded sound and trigger matching documentary SFX), and exact reference names in `character_names`.
4. Store spoken narration and localized overlays under `output/<slug>/`:
   - For English (`en`): set each scene's English line with `PATCH /api/scenes/{sid}` (`narrator_text`, optionally mirrored in `narration_en.json`), and write English overlays to `overlays_en.json` (and `overlays.json`).
   - For Vietnamese (`vi`): write `narration_vi.json` keyed by `"0"`, `"1"`, ... (each entry is either a Vietnamese string or `{"text": "<subtitle text>", "tts_text": "<optional spelled-out/phonetic text>"}`), and write Vietnamese overlays to `overlays_vi.json`. Avoid leaving digits/acronyms unexpanded when spoken pronunciation could mix languages; `science_shorts_voice` automatically expands Vietnamese numbers, degrees, percentages, and `×` multipliers when `tts_text` is omitted.
   - Each per-scene entry in `overlays_<lang>.json` supports:
     - `"label"`: top-left pill badge for anatomical/scientific evidence mode.
     - `"highlights"`: key scientific terms/numbers to accent in warm gold (`#FFE045`) inside mobile captions (numbers, units, `CT`, and `X-ray` highlight automatically).
     - `"callouts"`: clean dark-pill annotations (`x`, `y`, `text`, `start`, `end`) placed in visual breathing space without obtrusive pointer drawings.
     - `"punch"`: optional subtle Lanczos push-zoom (`{"from": 1.0, "to": 1.12, "cx": 0.5, "cy": 0.45}`) applied smoothly over the scene cut before subtitle burn.

## Time the edit with Zhan

From the repo root on the FlowKit host, run:

```sh
# Default bilingual mode (renders both EN and VI):
python -m tools.science_shorts_voice VIDEO_ID --lang both

# Single-language override when requested:
python -m tools.science_shorts_voice VIDEO_ID --lang en
python -m tools.science_shorts_voice VIDEO_ID --lang vi
```

This reads the active language line(s) and renders them with the OmniVoice engine, explicit `English` / `Vietnamese` language, `SCIENCE_SHORTS_OMNIVOICE_PROFILE_ID`, and a calm documentary pace (`0.90` default, overridden via `--speed` or `SCIENCE_SHORTS_OMNIVOICE_SPEED`). It prints each measured duration and saves canonical `tts/<lang>/scene_NNN_ID.wav` files under the project output directory. On a resumed run, pass repeatable `--scene N` and `--lang <code|both>` arguments for missing or edited lines.

Allow about `0.15 s` lead-in and `0.75 s` pause after each line (`cut ≈ tts + 0.90 s`). For each shot, pick the smallest Omni duration of `4, 6, 8, or 10 s` that covers `max(cut)` across the active language(s) (both EN and VI in default mode, or the single requested language). Rewrite and re-voice any line that exceeds that limit or pushes its language cut outside `30–50 s`. Patch each scene's `duration` and `video_prompt` to match the shared source clip (`6s` or `8s`, etc.), and place the visual reveal inside `min(cut)` so every active language retains the payoff before the cut.

## Generate and review

Use one `POST /api/requests/batch` per stage with a `requests` array. Set `provider: "flow"` on **every** item. Store the returned request IDs. Poll `GET /api/requests/batch-status` with the indicated filter until `done`. Verify current request outcomes and asset IDs before advancing, including after a retry.

| Stage | Batch items | Poll filter and completion check |
| --- | --- | --- |
| Entity references | `GENERATE_CHARACTER_IMAGE` with `character_id`, `project_id`. Locations use landscape, other entities portrait. | `project_id` and `type`. Check every linked entity has a UUID `media_id` via `GET /api/projects/{pid}/characters`. Inspect the anatomy or geometry that later shots depend on, then run `python -m tools.science_shorts_media clean-refs PROJECT_ID` (and verify no residual corner `"AI"` badge remains) to erase corner logos and re-upload clean reference `media_id`s. |
| Scene stills | `GENERATE_IMAGE` with `scene_id`, `project_id`, `video_id`, `orientation: "VERTICAL"`. | `video_id`, `type`, `orientation`. Check every scene has a UUID `vertical_image_media_id` and the intended reference and action are visible. Before starting motion, run `python -m tools.science_shorts_media clean-stills VIDEO_ID` (or `--scene N` after regenerating a still) and confirm no corner Gemini/AI watermark remains before re-uploading clean first frames. |
| Motion | `GENERATE_VIDEO` with the same scene IDs and orientation. The worker animates each approved clean still as the first frame. | Same filter with the video request type. Check every scene has a playable `vertical_video_url`, then run `python -m tools.science_shorts_media clean-videos VIDEO_ID` (or `--scene N` after regenerating a clip) to erase the Flow corner logo and point scenes at the clean local clips under `clips/` (and `4k/`). |

Run a light review using `POST /api/videos/{vid}/review?project_id={pid}&mode=light&orientation=VERTICAL` (which reads the cleaned local clips; or `POST /api/videos/{vid}/review-sheets` + inspect sheets + `POST /api/videos/{vid}/review-submit` when no CLI reviewer is configured). Also compare each illustrated mechanism with its cited source. For a failed shot (score below 7.5 or a factual error), patch the affected prompt, regenerate the affected asset via batch, re-clean the regenerated still (`clean-stills --scene N`) or clip (`clean-videos --scene N`), and review again. Correcting a still invalidates its downstream clip. Allow at most two review/regeneration cycles and report unresolved scenes before final assembly.

## Deliver

Run the dedicated Science Shorts assembler from the repo root:

```sh
# Default bilingual mode (outputs both <slug>_en_final.mp4 and <slug>_vi_final.mp4):
python -m tools.science_shorts_assemble VIDEO_ID --lang both

# Single-language override when requested:
python -m tools.science_shorts_assemble VIDEO_ID --lang en
python -m tools.science_shorts_assemble VIDEO_ID --lang vi
```

For each active language, this trims the shared cleaned `clips/` (or `4k/`) scenes to `0.15 s` lead-in + Zhan WAV + `0.75 s` pause, mixes localized Zhan narration with native clip ambience, prompt-matched documentary SFX (cut whooshes, label chimes, heartbeat pulses, CT hums, motion whooshes, and foley from `assets/sfx/`), and a continuous curiosity BGM bed (`--bgm auto`, resolved from `assets/bgm/science/` or synthesized and ducked via `sidechaincompress`; disable with `--bgm none`), applies optional per-scene `punch` zooms, burns animated ASS graphics (sleek top progress bar, keyword-highlighted `76 px` speech captions, `42 px` section labels, and `48 px` pill callouts from `overlays_<lang>.json`), and loudness-normalizes the `1080 × 1920` master MP4. Verify every produced MP4 with `ffprobe` for portrait dimensions, audio, and `30–50 s` duration. Inspect opening, middle, and ending frames and audio tails for each output MP4 to confirm caption legibility (including Vietnamese diacritics), clean callout placement, SFX + BGM balance, unclipped final spoken words, and zero remaining Gemini/Flow/AI corner watermarks. Return all produced MP4 links, actual runtimes, and the research notes.
