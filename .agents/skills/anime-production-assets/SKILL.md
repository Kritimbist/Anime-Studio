---
name: anime-production-assets
description: >-
  Parallel production track of the AI-native Anime Studio pipeline: CGI & 2D/2.5D
  VFX overlays (Python Pillow/OpenCV + FFmpeg), reusable BG Environment plates
  (Kling Image 4.0 2K/4K/8K), and SFX/BGM/VO audio stems (spotting sheet, RMS
  envelope check, external audio prep). Activate when creating backgrounds,
  overlays, parallax VFX, or audio stems.
---

# Anime Production: Parallel Assets Track (CGI · BG Environment · SFX/BGM)

Runs **concurrently** with `anime-production-direction` after the Pre-production Bible & `e_konte.json` lock, and rejoins before `anime-postproduction`. Independent assets fan out safely without touching sequential character continuity lanes.

## Track A: CGI & 2D/2.5D VFX Plates (Deterministic Local Compute)
Never trust raw video AI to invent crisp anime VFX (impact frames, speed lines, rain, debris, energy flashes). Build reusable alpha-channel overlays locally using **Python (Pillow / OpenCV / NumPy)** and **FFmpeg** under `projects/{project_slug}/episodes/{ep_id}/assets/vfx/`:
- **2.5D Parallax:** Split layered BG plates (FG / MG / sky) and drive smooth sub-pixel camera drift/push-in via FFmpeg `zoompan` or OpenCV affine warp at `1920x1080`, `24fps` CFR.
- **Speed Lines & Action Framing:** Radial or directional ink speed lines synced to `cut_id` action beats (`blend=screen` / `alpha` WebM or PNG sequence).
- **Impact Frames:** High-contrast 1–3 frame black/white/accent flash silhouettes matching `palette.json` climax hex colors.
- **Atmospheric Particles:** Deterministic rain streaks, falling sakura petals, dust motes, embers, snow, or light rays rendered with alpha channel so characters stay flat and crisp underneath.
- **Glow / Halation Masks:** Soft thresholded bloom/halation pass descriptors queued for `anime-postproduction` compositing.
- Record target `cut_id`, `in_frame`, `out_frame`, blend mode, and opacity in `assets/vfx/vfx_manifest.json`.

## Track B: BG Environment Plates (Reusable Per Location)
- Tool: **Kling Image 4.0** (2K / 4K / 8K native output), referencing `bible/style_plate.png`, `bible/palette.json`, and `bible/visual_rules.md`.
- **Generate once per location** and store permanently in `projects/{project_slug}/environments/`:
  - Master wide plate: `{env_id}_master.png`
  - Optional angle variants: `{env_id}_reverse.png`, `{env_id}_ext.png`
  - Time-of-day variants aligned to `mood_id`: `{env_id}_{mood_id}.png`
  - Layer separates when parallax is needed: `{env_id}_fg.png`, `{env_id}_mg.png`, `{env_id}_sky.png`
- **Style lock:** Backgrounds must remain **painterly and richly textured** (watercolor/gouache brushwork, atmospheric depth) with slightly softer edge contrast than characters so flat-ink characters pop cleanly in `anime-production-direction`.
- Log prompt + resolution + cost in project asset ledger. Reuse existing plates across episodes—never regenerate the same room twice.

## Track C: SFX / BGM / VO Stems
Follow `bible/audio_rules.md` and `e_konte.json` timestamps (`sec + frames` at `24fps`). Store discrete **48kHz / 24-bit WAV** stems under `projects/{project_slug}/episodes/{ep_id}/assets/audio/`:

1. **Audio Spotting Sheet (`audio_spotting.json`):**
   - Columns per cue: `cut_id`, `stem_type` (`vo` | `sfx` | `amb` | `bgm`), `start_time`, `end_time`, `j_l_cut_offset_sec`, `gain_db`, `ducking_target_db`, `source_file`, `status`.
2. **External Audio Sources (Preferred Default):**
   - **VO / Dialogue:** External TTS or recorded human voice acting matched to `audio_rules.md` voice profiles (consistent accent/timbre across episodes).
   - **BGM:** Suno / Udio / licensed or local instrumental tracks.
   - **SFX / Ambience:** Local SFX library or dedicated SFX tools (layered cleanly: room tone + contact Foley + cinematic risers/hits).
3. **BGM RMS Envelope Check:**
   - Run a lightweight Python/FFmpeg RMS envelope check (`astats` or numpy RMS in 0.25s bins) on the BGM track against `e_konte.json`.
   - Flag **unintended dead rests** landing on empty visual holds (shift/crossfade/bridge them).
   - **Preserve intentional silence drops** before Act 3 climax or Act 4 finale.
4. **Handling Kling 4.5 Forced Native Audio:**
   - Remember several Kling 4.5 Preview endpoints return **always-on stereo AAC audio** varying around **−24 to −27 LUFS**.
   - Default policy: **strip Kling audio** when external VO/SFX/BGM is primary; optionally extract clean Foley peaks only if inspected and approved, then EBU R128 normalize in Post.
   - Do **not** inspect audio files repeatedly across turns—only listen (`read_file` on a short trimmed clip) when VO/SFX sync QA genuinely requires it.

## Assets Exit Checklist
- [ ] Every `env_id` referenced in `e_konte.json` has a locked plate in `environments/`.
- [ ] Scheduled VFX/parallax plates exist with alpha/blend metadata in `vfx_manifest.json`.
- [ ] Discrete 48kHz WAV stems + `audio_spotting.json` align to `e_konte.json` frames with BGM RMS envelope checked.

