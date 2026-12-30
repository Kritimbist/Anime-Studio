---
name: anime-preproduction
description: >-
  Pre-production phase of the AI-native Anime Studio pipeline: Scripting,
  Storyboard/Stillomatic (e_konte.json + timed 480p animatic), Character Concept
  (Settei turnarounds & anchor tags), Background Concept, and Colorscript/Project
  Bible locking. Activate when creating a new anime project/episode bible,
  writing an e-konte shot list, or designing characters, backgrounds, and palettes.
---

# Anime Pre-Production Department

Produces the locked **Project Bible**, **Settei**, **BG Concept**, and **`e_konte.json`** contract inside `projects/{project_slug}/` before any Production work begins.

## Stage 1: Scripting (Human-Led)
- Keep core story beats, pacing, dialogue subtext, and emotional hooks **human-authored** (LLM-only anime scripts tend to read flat).
- Agent role: structure the human draft into an episode brief (`episodes/{ep_id}/brief.md`) capturing:
  - Act structure (Act 1 Ordinary World / Warmth → Act 2 Distance / Fracture → Act 3 Climax → Act 4 Aftermath / Silence drop).
  - Scene list, locations (`env_id`), characters (`char_id`), mood keys (`mood_id`), and target runtime.
  - Intertitle cards (`1.3–1.6s`) and intentional silence drops.

## Stage 2: Storyboard / Stillomatic (`e_konte.json`)
Translate the approved script into the Japanese *e-konte* data contract at `projects/{project_slug}/episodes/{ep_id}/e_konte.json`. Each row maps directly to the traditional *e-konte* sheet fields:
- `page` (Page #), `scene` & `cut` (S/C), `cut_id` (`S01_C001`)
- `acting_instructions` (Acting / Actions / Camera instructions)
- `storyboard_frame` (safe Frame content) & `bleed_area` (camera move / pan / shake margin)
- `dialogue_sfx` (Speaker-tagged dialogue + SFX + music cue)
- `duration_sec` + `duration_frames` (`0–23` at `24fps`) & `total_time_running`

```json
{
  "episode": "ep01",
  "fps": 24,
  "total_time": { "sec": 0, "frames": 0 },
  "cuts": [
    {
      "page": 1,
      "scene": 1,
      "cut": 1,
      "cut_id": "S01_C001",
      "act": 1,
      "env_id": "classroom_dusk",
      "mood_id": "warm_nostalgia",
      "chars": ["char_a"],
      "acting_instructions": "Wide establishing push-in. Char A looks up from desk, turns toward sunlit window.",
      "storyboard_frame": "Rule-of-thirds right; window left casting long amber shafts.",
      "bleed_area": "5% right/top margin for slow push-in + subtle camera drift.",
      "dialogue_sfx": "VO (Char A): '...' | SFX: chalk tap, distant cicadas | BGM: piano intro.",
      "duration_sec": 4,
      "duration_frames": 12,
      "total_time_running": "00:04+12",
      "kling_render_dur": 5,
      "cadence_fps": 8,
      "transition": "cut",
      "continuity_anchors": [
        "charcoal blazer with torn left cuff",
        "crimson hair ribbon",
        "rusted brass pocket watch"
      ],
      "depends_on_cut": null,
      "video_route": "kling-video-v4_5_preview"
    }
  ]
}
```
- **Cut sizing discipline:** Map `kling_render_dur` to the **shortest sufficient** supported duration. For action cuts without Precision Mode/seed control, cap cuts at **10–15s** rather than cramming into 45s.
- **Cadence tagging:** Set `cadence_fps: 8` (*on threes*) for dialogue/quiet cuts and `12` (*on twos*) for action cuts.
- **Video route tagging:** Default to `kling-video-v4_5_preview`; tag `kling-4.0-fallback` if shot needs >2 keyframes, multi-character Omni-Ref (up to 15 refs), or video extension.
- **Timed Stillomatic Build:** Delegate the **0-credit `480p` timed still animatic** (`renders/previz-animatic-480p.mp4`), EDL, BGM RMS quiet-gap scan, J/L-cut VO overlap marking, and **Previz Audit Checklist** directly to global skill `anime-previz-animatic`.

### Dual-Model ShotSpec v1.0.0 & 5 Pre-Flight Invariants (`studio-engine`)
For automated execution with `studio-engine/`, author `e_konte.json` conforming to `studio_engine.schemas.ekonte.EKonteDocument` (reference: `studio-engine/examples/rainy_rooftop_ep01_ekonte.json`) and validate before queueing any cut via `studio-engine validate-ekonte <path>`:
1. `duration_sec` within **3–45s** for `kling_4_5_preview` (or **3–30s** for `kling_4_0`).
2. Total `@` reference slots per cut **≤ 10** (counting `@1` as `style_plate_key` + character/prop/BG slots).
3. Compiled 5-block prompt string length **< 10,000 characters** (safe wrapper cap).
4. Every string in `references.*.anchor_phrases` appears in `kling_4_5_prompt_blocks.subject_and_prop_anchors`.
5. `continuity.depends_on_cut` references an existing cut and forms a valid **DAG** (no cycles).
- Default `post_process.target_lufs` is `-14.0` (overridable per cut, e.g., `-16.0` web or `-23.0` broadcast).

## Stage 3: Character Concept (*Settei*)
1. **0-Credit Ideation:** Use Nano Banana (`image-generator`) to explore silhouettes, costumes, and expressions cheaply.
2. **Locked *Settei* (Kling Image 4.0):** Once approved, generate clean character sheets using **Kling Image 4.0** (up to 10 `@`-mapped reference images, **Series Mode** up to 10 consecutive related images in one prompt, 15k-token prompt, 2K/4K output):
   - Front / 3/4 / side full-body turnaround + neutral & key expression close-ups.
   - Save under `projects/{project_slug}/settei/chars/{char_id}/`.
3. **Anchor Tags (`anchor_tags.json`):** Lock **2–3 exact repeating visual anchor phrases** per character and signature prop that will be copied verbatim into every cut prompt:
   ```json
   {
     "char_id": "char_a",
     "display_name": "Ren",
     "anchor_tags": [
       "charcoal blazer with torn left cuff",
       "crimson hair ribbon",
       "rusted brass pocket watch"
     ],
     "negative_drift": ["wrong eye color", "missing ribbon", "modern smartphone"],
     "kling_element_id": null
   }
   ```
   - If the character is used in a `kling-4.0-fallback` Omni-Ref shot, upload the Element **once** and store `kling_element_id` here (never re-upload across sessions per `kling-credit-guard`).

## Stage 4: Background Concept
- Generate location exploration sketches via Nano Banana (`image-generator`).
- Lock primary painted background plates in **Kling Image 4.0** (2K/4K) at `projects/{project_slug}/environments/{env_id}.png` following `visual_rules.md`: **painterly, textured backgrounds** contrasting with **flat, graphic anime ink characters**.

## Stage 5: Colorscript & Project Bible Lock
Save all 4 master bible files in `projects/{project_slug}/bible/`:
1. **`style_plate.png`** *(Critical Secret Weapon)* — Single locked hero frame showing a character rendered in **flat, graphic anime ink** properly lit and composited against a **painterly, textured background** at target time of day. Because Kling 4.5 Preview cannot accept separate character-reference packs, every Start/End frame pulls this plate into Kling Image 4.0.
2. **`palette.json`** — **6–8 dominant hex colors** per scene mood (`warm_nostalgia`, `fracture_blue`, `climax_gold`, `aftermath_slate`, etc.).
3. **`visual_rules.md`** — Exact line weight, cel-shading tier (flat graphic vs 2-tone shadow), rim-light rules, lens/focal conventions, era constraints, and forbidden AI aesthetics (no glossy 3D/CGI skin, no photoreal fire/smoke).
4. **`audio_rules.md`** — Voice accent/profile per `char_id`, BGM ducking dB targets, Foley realism level, intentional silence rules, and EBU R128 `-14 LUFS` stereo master spec.

## Pre-Production Exit Gate (Stillomatic Gate)
Stop and request explicit user `approved` before entering Production:
- [ ] Human-approved script & episode brief present.
- [ ] `e_konte.json` complete with `cut_id`, `duration_sec`/`duration_frames`, `kling_render_dur`, `cadence_fps`, `continuity_anchors`, and `depends_on_cut`.
- [ ] `renders/previz-animatic-480p.mp4` built & passed global `anime-previz-animatic` checklist.
- [ ] `bible/{style_plate.png, palette.json, visual_rules.md, audio_rules.md}` locked.
- [ ] Primary `settei/chars/{char_id}/` sheets + `anchor_tags.json` locked.
- [ ] `pipeline_state.json -> gates.stillomatic_approved` set to `true` only after user confirmation.

