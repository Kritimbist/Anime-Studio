---
name: anime-production-animation
description: >-
  Paid video generation and finishing phase of the AI-native Anime Studio pipeline:
  Genga (5-block prompt + sequential Kling 4.5 Preview 480p drafts or Kling 4.0
  fallback), Douga (sampled-frame contact-sheet QA, 0 auto re-rolls, 1080p
  draft_to_final_video upgrade within 14-day expiry), and Shiage (LUT/exposure
  grade normalization). Always pairs with global kling-credit-guard.
---

# Anime Production: Animation & Finishing (Genga → Douga → Shiage)

Animates COC-locked keyframes via **Kling 4.5 Preview** (`kling-video-v4_5_preview`) with **Kling 4.0 fallback**, enforces strict credit/budget safety, verifies motion via Continuity Critic contact sheets, and normalizes grades before Post-production.

## 0. Mandatory Pre-Flight Checklist
Before **every** paid Kling tool call:
1. Activate and satisfy global `kling-credit-guard` (4-Gate Pre-Spend Check, `budget.json` hard stop, sequential **1 clip at a time**, explicit user confirmation with `[Action | Mode | Duration | Audio On/Off | Est. Credits | Remaining]`).
2. Confirm `gates.coc_keyframe_lock_approved == true` (or explicit vertical-slice test approval).
3. Enforce the **One-Cut Vertical Slice Rule**: if `vertical_slice_locked == false`, only run **1 representative cut** end-to-end (draft → QA → 1080p → decimate/LUT) before proceeding to other cuts.
4. Call Kling MCP `who_am_i` once per session to verify canonical model names, allowed durations, input keys, and native-audio toggle support—never guess parameter names.
5. Check `cut_log.json` for idempotency (if `draft_id` or output file already exists, poll/reuse—never resubmit).

## Stage 1: Genga (Key Animation & 480p Motion Draft)

### The 5-Block Structured Prompt Blueprint
Exploit Kling 4.5's long context window (up to ~16k tokens; note some third-party wrappers cap at ~10k chars) while stripping redundant fluff:
```text
[1. HAND-DRAWN MEDIUM & VISUAL RULES]
2D theatrical hand-drawn anime, flat cel-shaded characters with clean dark ink outlines over painterly textured background, {visual_rules_summary}, palette: {palette_hex_list}. No glossy 3D CGI rendering.

[2. SUBJECT & PROP ANCHORS]
{char_name}: {exact_anchor_tag_1}, {exact_anchor_tag_2}, {exact_anchor_tag_3}. Repeat anchor details consistently across every camera cut inside this shot.

[3. START-TO-END MOTION & CAMERA]
From the exact Start Frame pose, {specific_acting_and_physics_beats}. Camera: {camera_move_matching_bleed_area}. Arrive cleanly at the End Frame pose.

[4. CUT TIMING / SHOT ORDER]
0.0–{t1}s: {beat_1}. {t1}–{dur}s: {beat_2_and_landing_hold}.

[5. AUDIO / FOLEY CUE]
{speaker_tagged_dialogue_or_silence} | Ambient/Foley: {sfx_cues} | Music dip: {bgm_cue_note}.
```
- **Anchor repetition rule:** Repeat the **2–3 exact visual anchor phrases** from `settei/chars/{char_id}/anchor_tags.json` after every internal cut beat.
- **No raw turnarounds:** Input frames **must** come from `episodes/{ep_id}/keyframes/` (never raw gray-BG `settei/` sheets).

### Model Routing & Real-World Limits
- **Primary (`kling-video-v4_5_preview`):**
  - Supports T2V, First-Frame, or **First+Last Frame Keyframes mode** (`first_image` + optional `tail_image`). **Does NOT support Omni-Ref images or intermediate keyframes.**
  - Draft output: **`848x480`, 24fps** (separate billing from 1080p conversion). Published mid-Dec 2026 list reference: `~$0.048–$0.066/s` 480p draft, `~$0.179–$0.246/s` 1080p final (e.g., 10s draft+final `~$2.46`; 45s 1080p `~$11.07` + draft `~$2.97`). Verify live account pricing via `query_membership_and_credits` / pre-flight notice.
  - Native audio: Set **OFF** wherever the MCP/API endpoint supports toggling off (honoring `kling-credit-guard`). On endpoints where stereo AAC is always-on (~−24 to −27 LUFS), note `forced_native_audio: true` in `cut_log.json` for Post strip/normalization.
  - Action cuts: Keep **10–15s** when lacking Precision Mode/`seed`/`cfg`, always anchoring the landing pose with `tail_image`.
- **Fallback (`Kling 4.0` — `omni_ref_video` / multi-ref):**
  - Route here **only** when a shot strictly requires multi-character multimodal conditioning (up to 15 refs / 10 keyframes), persistent Element IDs, or video-extend editing (3–30s, 720p/1080p). Log `fallback_reason` in `cut_log.json`.

### Async Polling & Logging
- Single-shot long waits (per `token-optimization`): wait **`~75–90s`** before first `query_tasks` call, then `~45s` between follow-ups. Expect **1.5–3 min** for short clips and **~9 min+** for 45s 1080p takes.
- Immediately save `draft_id`, `draft_created_at`, **`draft_expires_at` (+14 days)**, `task_id`, `model_video`, `cost_draft`, and output path (`drafts_480p/{cut_id}_draft.mp4`) in `cut_log.json` and `budget.json`.

## Stage 2: Douga (Clean-up / In-between QA & 1080p Upgrade)
1. **Sampled-Frame Contact Sheet (1 Image):** Extract keyframes from the draft (e.g., start, `2.5s`, `7.5s`, `15.5s`, or evenly spaced 4–6 frames covering cut duration) and stitch into **1 `<=1280px` wide RGB JPEG contact sheet** (`quality ~85`, `drafts_480p/{cut_id}_qa.jpg`). Inspect with `MediaResolution: "medium"`.
2. **Continuity Critic Video Rubric:**
   - [ ] Face/hair/eye/costume likeness holds across start → mid → end against `settei/`.
   - [ ] Anchor props intact (no vanishing watch/ribbon/cuff).
   - [ ] Limbs/hands/weapons clean (no extra fingers, melting, teleporting).
   - [ ] Background stable (no warping/breathing architecture).
   - [ ] Motion timing matches `e_konte.json` & lands smoothly on End Frame / cut point.
   - [ ] No unwanted photoreal CGI fire/smoke/water artifacts.
3. **Zero Automatic Video Re-rolls:** If defective, **stop and report**. Propose cheapest fix first (`studio-engine` enforces `auto_retry_draft=False` by default so `critic_eval_draft` always pauses at `gate_draft_approval` before any paid retry):
   - End-tail defect only → FFmpeg trim to shorter EDL cut.
   - Framing/likeness drift at start → adjust Start/End still in `anime-production-direction`.
   - Motion glitch → tighten Block 3/4 prompt before proposing a new paid draft.
- **Structured Continuity Critic (`studio_engine.critic`):**
   - Uses Draft 2020-12 `ContinuityCriticVerdict` JSON schema (`additionalProperties: false`) over ordered native-resolution PNG slots (`REF_STYLE_PLATE` → `REF_SETTEI:{code}` → `REF_BG_PLATE:{code}` → `KEYFRAME_START` → `KEYFRAME_END` → `SAMPLE_FRAME t=...s`).
   - Deterministic Python guardrail `enforce_critic_policy()` recomputes weighted drift (`identity_settei` **0.35**, `outfit_prop` **0.25**, `anatomy_temporal` **0.20**, `style_palette` **0.15**, `keyframe_lock` **0.05**) and overrides optimistic LLM `"approve"` labels whenever `computed_drift > max_drift_score`, any `critical` finding exists, or a `fallback_triggers` entry matches.
4. **1080p Upgrade (`draft_to_final_video`):**
   - Only after explicit user approval of the exact draft take, and **confirming current date < `draft_expires_at - 6h safety buffer`** (`DRAFT_EXPIRY_SAFETY_BUFFER` within the 14-day window).
   - Call `draft_to_final_video` with `source_work=<draft_id>` (never re-roll 1080p from scratch).
   - Save to `finals_1080p/{cut_id}_1080p.mp4` (expect **~`1888x1072` at `24fps`**, fixed in Post-production). Log `cost_final` and `qa_status: "final_ready"` in `cut_log.json`.

## Stage 3: Shiage (Coloring & Grade Normalization)
Normalize cut-to-cut exposure, contrast, white balance, and saturation against `bible/style_plate.png` and `bible/palette.json` using deterministic **FFmpeg** (`eq`, `curves`, `lut3d`) or **Python (OpenCV/NumPy)** before handing clips to `anime-postproduction`.
- Check average luminance & RGB histogram deltas across paired shots in the same `mood_id` so dissolves blend invisibly.
- Output graded intermediates (or deterministic filter JSON sidecar per cut) so raw `finals_1080p/` masters remain immutable for provenance.
- If `vertical_slice_locked == false`, hand this single cut directly to `anime-postproduction` to complete the vertical-slice lock.

