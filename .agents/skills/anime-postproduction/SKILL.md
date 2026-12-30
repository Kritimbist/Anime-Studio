---
name: anime-postproduction
description: >-
  Post-production phase of the AI-native Anime Studio pipeline: Editing (EDL
  assembly, J/L-cuts, intertitles, stem replacement, -14 LUFS EBU R128 mix) and
  Compositing / Satsuei (MAPPA Polish formula: 1888x1072 -> 1920x1080 rescale,
  8fps/12fps frame decimation back to 24fps CFR, 2D VFX overlays, bloom/halation,
  grain, final QA). Activate when assembling or finishing cuts and episodes.
---

# Anime Post-Production: Editing & Compositing (*Satsuei* / MAPPA Polish)

Turns graded `finals_1080p/` cuts, VFX plates, and audio stems into a theatrical, hand-drawn-feeling **`1920x1080`, `24fps` CFR, `-14 LUFS`** master (or project-specified override in `pipeline_state.json`). Run FFmpeg/Python deterministically at low priority (`nice -n 19`, `-threads 1` or hardware `h264_vaapi` when available).

## Stage 1: Editing (Assembly & Audio Mix)
Assemble from `episodes/{ep_id}/e_konte.json` and the locked Stillomatic EDL:
1. **Exact Cut Assembly:** Trim each `finals_1080p/{cut_id}_1080p.mp4` strictly to `duration_sec + duration_frames / 24` (frame-accurate at `24fps` CFR).
2. **Narrative Glue & Transitions:**
   - **Intertitle cards:** `1.3–1.6s` clean typographic breaks between acts where planned.
   - **Black breaths:** `0.5–0.8s` intentional dark holds before climax/finale shifts.
   - **Paired cross-dissolves:** `0.35–0.45s` (`xfade`) on matched glance/hand/sky pairs flagged in Previz.
   - **J-cuts / L-cuts:** Lead or trail VO lines across cut boundaries per `audio_spotting.json`.
3. **Audio Stem Replacement & Mix:**
   - **Strip Kling native audio** (`-an`) whenever external VO/SFX/BGM is primary (several Kling 4.5 endpoints force AAC at ~−24 to −27 LUFS). Keep Kling Foley only if explicitly marked in `audio_spotting.json` and level-matched.
   - Mix discrete `vo`, `sfx`, `amb`, and `bgm` stems with **sidechain/envelope ducking** under dialogue (per `bible/audio_rules.md`).
   - Preserve intentional silence drops before climax/finale.
4. **EBU R128 Loudness Normalization:**
   - Two-pass (or measured) FFmpeg loudnorm targeting **`-14 LUFS` integrated, `-1.5 dBTP` true peak, `LRA 11`** (stereo 48kHz AAC 192–320kbps):
     ```bash
     -af "loudnorm=I=-14:TP=-1.5:LRA=11" -ar 48000 -ac 2
     ```

## Stage 2: Compositing (*Satsuei* — The MAPPA Polish Formula)
Raw AI video looks overly smooth like CGI because models output continuous 24fps motion and photographic glow. Apply these deterministic fixes in order:

### 1. Resolution Fix (`1888x1072` → `1920x1080`)
Kling 4.5 Preview "1080p" typically arrives at **`1888x1072`**. Automate the **~1.7% smart scale/crop** (or letterbox/pad when aspect preservation demands it) to exact `1920x1080`:
```bash
scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080
```
*(For `9:16` projects, substitute the `pipeline_state.json -> tech_spec.master_res` dimensions.)*

### 2. Frame Decimation (Biggest Visual Win)
Convert continuous 24fps AI interpolation into snappy, hand-drawn anime cadence, then repack into a **24fps CFR** delivery container:
- **Dialogue / quiet cuts (*on threes*):** `fps=8,fps=24` (from `e_konte.json -> cadence_fps: 8`)
- **Action cuts (*on twos*):** `fps=12,fps=24` (from `e_konte.json -> cadence_fps: 12`)
- *(Note: never apply global `fps=8` to fast camera pans that require smooth tracking—use `12` or `24` selectively for pure BG parallax shots.)*

### 3. Layered 2D VFX & Theatrical Finishing
Composite assets from `assets/vfx/vfx_manifest.json` **over** the decimated character animation (preserving flat graphic character readability):
- Speed lines, 1–3 frame impact flashes, rain/sakura/embers/debris alpha overlays.
- **Subtle bloom / halation** on bright highlights (light screen blend, restrained opacity).
- **Fine film grain** (e.g., `noise=alls=4:allf=t+u`) to bind flat ink and painterly BG textures together.
- **Micro camera shake** on hits/explosions using bleed-area margin (never exposing black edges).
- Optional subtle chromatic aberration on climax edges (`rgbashift` tiny ±1px on extreme hits only).
- **Color Grade:** Apply project/scene LUT or `eq`/`curves` match verified in *Shiage* against `bible/style_plate.png` (for theatrical finish, DaVinci Resolve / optional Topaz cleanup can consume the clean `1920x1080` decimated masters).

### Example Deterministic Cut Filtergraph (Action Cut)
```bash
nice -n 19 ffmpeg -y -threads 1 -i finals_1080p/S01_C001_1080p.mp4 \
  -vf "scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,crop=1920:1080,fps=12,fps=24,noise=alls=4:allf=t+u,format=yuv420p" \
  -c:v libx264 -crf 18 -preset medium -r 24 -an \
  renders/comp_S01_C001.mp4
```

### Automated Per-Cut Worker (`studio_engine.postprocess.worker`)
`make_post_process_fn()` implements the deterministic cut processor for `studio_graph.post_process_cut`:
- **Geometry:** `lanczos+accurate_rnd+full_chroma_int` cover-scale + center crop (`crop_ar_tolerance=0.02`, ~5 px top/bottom for `1888x1072 → 1920x1080`); black-pads if aspect drift exceeds 2%; enforces `setsar=1`.
- **Cadence:** `setpts=PTS-STARTPTS` → `fps={decimate_fps}:start_time=0:round=near` (`8` *on threes*, `12` *on twos*) → `fps={container_fps}:start_time=0:round=near`.
- **Encoding:** Pinned `-c:v libx264 -preset slow -crf 16 -pix_fmt yuv420p -colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv -fflags +bitexact -flags +bitexact` (set `X264_THREADS=1` for strict cross-host bit-exact SHA-256).
- **Two-Pass BS.1770 / EBU R128 Audio:** Pass 1 measures `input_i`/`input_tp`/`input_lra`/`input_thresh`/`target_offset`; Pass 2 applies `linear=true` normalized to `target_lufs` (default `-14.0`, overridable per cut e.g. `-16.0` or `-23.0`), `48 kHz` stereo AAC. Near-silent tracks (`<= -70 LUFS` / `-inf`) bypass `loudnorm` safely.
- **Exact Last-Frame PNG:** Counts decoded frames via `ffprobe -count_frames` and extracts `select=eq(n\,N-1)` from the graded MP4 so downstream `match_last_frame` cuts inherit exact color grade and crop.

### Multi-Cut Episode Assembly (`studio_engine.postprocess.assemble_episode`)
Use `studio-engine assemble-episode --project <slug> --episode <ep> [--audio-plan <json>] [--x264-threads 1] [--allow-partial] [--lock-episode]` to stitch approved cuts without AAC priming drift:
- **Pre-flight:** Verifies `studio.cuts` approval, SHA-256 digests against `studio.assets`, and exact `1920x1080` `24fps` geometry.
- **Sample-exact PCM audio buses:** `48 kHz / 24 fps = 2,000` samples/frame (`pcm_s24le`); pads/trims every cut WAV to `nb_frames * 2000` samples.
- **Sidechain ducking (`audio_plan.json`):** Ducks `bgm_bus` against a separate `duck_key_bus` (custom `dialogue_stems` + `180 Hz–3.8 kHz` embedded speech windows when `replace_audio_stem=false`), then applies two-pass EBU R128 normalization (default `-14.0 LUFS`, overridable e.g. `-16.0` web / `-23.0` broadcast).
- **Single final encode & provenance:** Muxes concatenated frames + master WAV (`libx264 -preset slow -crf 15 bt709`, `aac 256k 48kHz`) and exports a **CMX 3600 24 fps NDF EDL** (`AA/V` keep vs `V` replaced) + **manifest JSON** (digests, timecodes, mix settings, measured loudness).

## Stage 3: Final Master QA & Delivery Gate
1. Export final master to `projects/{project_slug}/renders/{ep_id}-master-1080p.mp4` (`yuv420p`, `+faststart`, `24fps` CFR).
2. **Automated Technical Verification (Run via Shell):**
   - `ffprobe`: confirm exact resolution (`1920x1080`), `r_frame_rate=24/1`, duration matches `e_konte.json` total time, stereo `48000 Hz` AAC audio present.
   - Loudness check: confirm integrated LUFS within **`-14 ± 1.0 LUFS`** and true peak `<= -1.0 dBTP`.
   - Black-frame / freeze check: confirm no unintentional black frames outside scheduled black breaths (`blackdetect`).
3. **Visual QA Contact Sheet:** Stitch representative frames across every act/transition into **1 `<=1280px` wide RGB JPEG contact sheet** (`renders/{ep_id}-master-qa.jpg`, `MediaResolution: "medium"`). Verify consistent color mood, no clipped bleed edges, and clean intertitles.
4. **Update State & Gate:**
   - If running the **One-Cut Vertical Slice**, mark `pipeline_state.json -> vertical_slice_locked = true` only after user approves the look, then unlock remaining cuts.
   - For the full episode, pause at the **Final Cut Gate** and await explicit user `approved` (`gates.final_cut_approved = true`).

