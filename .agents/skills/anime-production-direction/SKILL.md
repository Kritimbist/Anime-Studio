---
name: anime-production-direction
description: >-
  0-credit video firewall for anime Production: Layout (framing/blocking still),
  Enshutsu (staging, acting, eye-line, 180-degree rule, timing), Sakkan (Kling
  Image 4.0 Start/End frame composition & Continuity Critic QA), and COC
  (cross-cut scene consistency contact-sheet lock). Activate before generating
  any paid Kling video clips.
---

# Anime Production: Direction & Keyframe QA (0-Credit Video Firewall)

**Hard Rule:** **Zero paid video credits** may be spent inside this skill. Fix framing, staging, acting, likeness, lighting integration, and cross-cut continuity in **stills** before advancing to `anime-production-animation`.

## Parallelization Boundary
- Cuts with `depends_on_cut: null` may prepare Layout/Start frames in parallel.
- **Sequential continuity chains** (match cuts, reverse-shots, continuous camera moves where Cut B Start depends on Cut A End) must execute strictly in order.

## Stage 1: Layout (Framing & Blocking Still)
- Tool: **Nano Banana (`image-generator`)** (0-credit / cheap rough framing).
- Inputs: `e_konte.json` row (`storyboard_frame`, `bleed_area`, `acting_instructions`, `env_id`, `chars`).
- Produce rough blocking layout specifying:
  - Camera focal length / angle / shot size (WS / MS / CU / ECU / OTS).
  - Safe Frame vs **5–10% Bleed Area** (margin for pans, camera shake, and `1888x1072 → 1920x1080` ~1.7% rescale).
  - Depth planes: Foreground (FG) / Midground (MG) / Background (BG).
  - Character silhouette placement and screen-direction arrows.
- **Do not** proceed to Kling Image 4.0 keyframe lock until blocking reads clearly as a thumbnail.

## Stage 2: Enshutsu (Episode Direction Review)
Run this pass/fail check on every Layout against `e_konte.json` & the locked Stillomatic EDL:
- [ ] **Staging & Silhouette:** Action and emotional beat read unmistakably in <1 second.
- [ ] **Eye-Line & 180° Rule:** Screen direction and gaze vectors match adjacent cuts (no accidental axis jump).
- [ ] **Acting Beats:** Start pose → end pose progression supports the line/SFX/emotion without overcrowding a single cut.
- [ ] **Cut Duration Discipline:** Action cuts stay within **10–15s max** (when lacking Precision Mode/seed control); landing pose has a dedicated End Frame plan.
- [ ] **VFX Offloading:** Crisp anime VFX (impact frames, speed lines, rain/debris) are marked for `anime-production-assets` + Post compositing—not left for the video model to invent.
- [ ] **Dialogue / L-Cut Alignment:** Breath and lip-motion beats leave room for J/L-cut overlaps marked in the EDL.

Fail any item → revise the cheap Layout still immediately before spending Image 4.0 credits.

## Stage 3: Sakkan (Animation Director / Composed Start & End Keyframes)
Compose the **actual Start Frame** (and optional **End Frame** for Keyframes mode / landing pose control) using **Kling Image 4.0**:
- **Mandatory Inputs (via `@` reference mapping, up to 10 refs):**
  1. `bible/style_plate.png` (locks flat ink vs painterly BG & lighting mood)
  2. `environments/{env_id}.png` (reusable BG plate)
  3. `settei/chars/{char_id}/` turnarounds + face close-ups for every character in frame
  4. Layout still from Stage 1 (locks pose/blocking)
  5. `bible/palette.json` (6–8 dominant hex colors for `mood_id`) + `visual_rules.md` + `anchor_tags.json`
- **CRITICAL:** **NEVER** pass a raw gray-background character turnaround directly into Kling 4.5 Preview. Always bake character lighting, rim light, cast shadow, and flat graphic ink onto the painted BG plate here.
- **Series Mode tip:** When generating tightly coupled consecutive keyframes (e.g., Cut A Start/End or match-cut pair), use Image 4.0 **Series Mode** (up to 10 related images in one prompt) to lock style continuity.
- **Outputs:** `episodes/{ep_id}/keyframes/{cut_id}_start.png` (and `{cut_id}_end.png` when needed). Record paths and prompt hash in `cut_log.json`.

### Continuity Critic (Sakkan QA Rubric)
Inspect each composed keyframe against `settei/` and `style_plate.png`:
- [ ] **Face & Hair Likeness:** Proportions, eye color/shape, hairstyle, age match `settei/`.
- [ ] **Anchor Tags Present:** All 2–3 exact repeating visual anchor phrases from `anchor_tags.json` are visibly accurate (no missing accessories, wrong cuffs/ribbons/props).
- [ ] **Hands & Limbs:** Correct finger count, natural joint angles, no fused anatomy.
- [ ] **Style Contrast:** Flat graphic anime ink character against painterly textured BG (no glossy 3D/CGI drift).
- [ ] **Lighting & Palette:** Rim light direction and hex palette match `mood_id` and `env_id`.
- [ ] **Bleed / Framing Safety:** No key faces/props clipped at the 5% bleed border.

**Rework Cap:** Maximum **2 automated targeted still fixes** per cut (`rework_count <= 2` in `pipeline_state.json`). If a cut still fails after 2 fixes, stop and escalate to the user with the specific defect and 2–3 options (simplify pose, adjust camera distance, relax prompt, or manual paint-over).

## Stage 4: COC (Correction of Correction — Cross-Cut Scene Lock)
Once all cuts in a scene (or the 1-cut vertical slice) pass Sakkan:
1. Stitch all Start/End keyframes for the scene (ordered by `cut_id`) into **1 `<=1280px` wide RGB JPEG contact sheet** (`quality ~85`, e.g., `episodes/{ep_id}/keyframes/coc_S{scene:02d}_sheet.jpg`).
2. Read **only that 1 contact sheet** with `MediaResolution: "medium"` (never open 6–10 separate high-res PNGs).
3. **COC Cross-Cut Sweep Rubric:**
   - [ ] Consistent head-to-body ratio and character scale across adjacent cuts.
   - [ ] Continuous color temperature, shadow hue, and time-of-day exposure across the scene.
   - [ ] Prop state continuity (damage, pocket watch position, wet/dry clothes, held hand).
   - [ ] Paired dissolve shots share matching visual mood and composition balance.
4. Log `qa_status` (`coc_pass` / `coc_fail`) and notes in `cut_log.json`.

## Mandatory COC Keyframe Lock Gate
Present the 1-image contact sheet link, any escalated cuts (`rework_count == 2`), and the ready-cut list.
- **Stop and wait for explicit user `approved`** (`pipeline_state.json -> gates.coc_keyframe_lock_approved = true`) before invoking `anime-production-animation` or spending a single video credit.

