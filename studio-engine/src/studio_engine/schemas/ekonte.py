from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ContinuityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["independent", "match_last_frame", "reverse_shot"] = "independent"
    depends_on_cut: str | None = None
    inherit_last_frame_as_start: bool = False


class RoutingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_model: Literal["kling_4_5_preview", "kling_4_0"] = "kling_4_5_preview"
    fallback_model: Literal["kling_4_0", "kling_4_5_preview"] = "kling_4_0"
    fallback_triggers: list[str] = Field(default_factory=list)
    draft_resolution: Literal["480p", "720p"] = "480p"
    final_resolution: Literal["1080p", "720p"] = "1080p"
    use_end_frame: bool = True
    precision_mode: bool = False
    render_mode: Literal["kling_video", "still_ken_burns", "parallax_2_5d"] = "kling_video"
    motion_2d: dict[str, Any] | None = None


class CharacterRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_code: str
    slot: str
    view_hint: str | None = None
    anchor_phrases: list[str] = Field(default_factory=list)


class PropRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_code: str
    slot: str
    anchor_phrases: list[str] = Field(default_factory=list)


class ReferencesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style_plate_key: str
    palette_mood: str
    bg_plate_code: str | None = None
    characters: list[CharacterRef] = Field(default_factory=list)
    props: list[PropRef] = Field(default_factory=list)


class KeyframesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aspect_ratio: str = "16:9"
    resolution: Literal["2K", "4K", "8K"] = "2K"
    start_prompt: str
    end_prompt: str | None = None


class Kling45PromptBlocks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    medium_and_visual_rules: str
    subject_and_prop_anchors: str
    start_to_end_motion_and_camera: str
    cut_timing_and_shot_order: str
    audio_dialogue_music_foley: str


class DialogueLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speaker_code: str
    start_sec: float = Field(ge=0.0)
    end_sec: float = Field(ge=0.0)
    text: str
    emotion: str = "neutral"


class AudioDialogueConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    replace_audio_stem: bool = False
    lines: list[DialogueLine] = Field(default_factory=list)
    bgm_cue: str | None = None
    foley_cues: list[str] = Field(default_factory=list)


class PostProcessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_size: str = "1920x1080"
    scale_mode: Literal["lanczos_crop_or_pad", "lanczos_crop", "pad"] = "lanczos_crop_or_pad"
    container_fps: int = Field(default=24, ge=1)
    decimate_fps: int = Field(default=12, ge=1)
    hold_pattern: Literal["on_ones", "on_twos", "on_threes"] = "on_twos"
    # Project default is -14.0 LUFS; individual cuts/projects may override (e.g., -16.0 or -23.0)
    target_lufs: float = -14.0
    target_tp: float = -1.5
    target_lra: float = 11.0
    lut_preset: str | None = None
    vfx_overlays: list[str] = Field(default_factory=list)


class QAChecklistConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_timestamps_sec: list[float] = Field(default_factory=list)
    required_anchors: list[str] = Field(default_factory=list)
    max_drift_score: float = Field(default=0.25, ge=0.0, le=1.0)
    forbidden_artifacts: list[str] = Field(default_factory=list)


class CutShotSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_code: str
    cut_code: str
    seq_order: int = Field(ge=0)
    shot_category: Literal["dialogue", "action", "establishing", "insert", "transition"]
    duration_sec: int = Field(ge=1)
    continuity: ContinuityConfig = Field(default_factory=ContinuityConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    references: ReferencesConfig
    keyframes: KeyframesConfig
    kling_4_5_prompt_blocks: Kling45PromptBlocks
    audio_and_dialogue: AudioDialogueConfig = Field(default_factory=AudioDialogueConfig)
    post_process: PostProcessConfig = Field(default_factory=PostProcessConfig)
    qa_checklist: QAChecklistConfig = Field(default_factory=QAChecklistConfig)

    @property
    def cut_key(self) -> str:
        return f"{self.scene_code}-{self.cut_code}"


class EKonteDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0.0"
    project_slug: str
    episode_slug: str
    bible_version: int = Field(ge=1)
    cuts: list[CutShotSpec] = Field(min_length=1)


def compile_kling_4_5_prompt(blocks: Kling45PromptBlocks, prompt_delta: str = "") -> str:
    sections = [
        f"[1. HAND-DRAWN MEDIUM & VISUAL RULES]\n{blocks.medium_and_visual_rules.strip()}",
        f"[2. SUBJECT & PROP ANCHORS]\n{blocks.subject_and_prop_anchors.strip()}",
        f"[3. START-TO-END MOTION & CAMERA]\n{blocks.start_to_end_motion_and_camera.strip()}",
        f"[4. CUT TIMING / SHOT ORDER]\n{blocks.cut_timing_and_shot_order.strip()}",
        f"[5. AUDIO / DIALOGUE / MUSIC / FOLEY]\n{blocks.audio_dialogue_music_foley.strip()}",
    ]
    if prompt_delta.strip():
        sections.append(f"[PATCH DELTA]\n{prompt_delta.strip()}")
    return "\n\n".join(sections)


def _check_dag_cycles(cuts_by_key: dict[str, CutShotSpec]) -> list[str]:
    errors: list[str] = []
    # 0 = unvisited, 1 = visiting, 2 = visited
    state: dict[str, int] = {k: 0 for k in cuts_by_key}

    def dfs(node: str, trail: list[str]) -> None:
        state[node] = 1
        dep = cuts_by_key[node].continuity.depends_on_cut
        if dep is not None and dep in cuts_by_key:
            if state[dep] == 1:
                cycle = " -> ".join([*trail[trail.index(dep) :], dep])
                errors.append(f"Invariant 5 (DAG): cycle detected: {cycle}")
            elif state[dep] == 0:
                dfs(dep, [*trail, dep])
        state[node] = 2

    for key in cuts_by_key:
        if state[key] == 0:
            dfs(key, [key])
    return errors


def validate_ekonte_document(
    doc: EKonteDocument,
    *,
    max_prompt_chars: int = 10000,
    max_ref_slots: int = 10,
) -> list[str]:
    """Enforces all 5 pre-flight invariants. Returns a list of violation strings (empty = valid)."""
    errors: list[str] = []
    cuts_by_key: dict[str, CutShotSpec] = {}

    for cut in doc.cuts:
        ck = cut.cut_key
        if ck in cuts_by_key:
            errors.append(f"Duplicate cut key: {ck}")
            continue
        cuts_by_key[ck] = cut

        # Invariant 1: model duration bounds
        model = cut.routing.primary_model
        if model == "kling_4_5_preview" and not (3 <= cut.duration_sec <= 45):
            errors.append(
                f"{ck}: Invariant 1 (duration): {cut.duration_sec}s outside 3-45s for kling_4_5_preview"
            )
        elif model == "kling_4_0" and not (3 <= cut.duration_sec <= 30):
            errors.append(
                f"{ck}: Invariant 1 (duration): {cut.duration_sec}s outside 3-30s for kling_4_0"
            )

        # Invariant 2: total @ reference slots <= 10 (counting @1 as style_plate_key)
        slots: set[str] = {"@1"}
        for cref in cut.references.characters:
            slots.add(cref.slot)
        for pref in cut.references.props:
            slots.add(pref.slot)
        total_slots = len(slots) + (1 if cut.references.bg_plate_code else 0)
        if total_slots > max_ref_slots:
            errors.append(
                f"{ck}: Invariant 2 (refs): {total_slots} reference slots exceed max {max_ref_slots}"
            )

        # Invariant 3: compiled 5-block prompt cap (< max_prompt_chars)
        compiled = compile_kling_4_5_prompt(cut.kling_4_5_prompt_blocks)
        if len(compiled) >= max_prompt_chars:
            errors.append(
                f"{ck}: Invariant 3 (prompt length): {len(compiled)} chars >= limit {max_prompt_chars}"
            )

        # Invariant 4: every anchor phrase appears in subject_and_prop_anchors
        anchors_haystack = cut.kling_4_5_prompt_blocks.subject_and_prop_anchors.lower()
        all_phrases = [
            *(p for c in cut.references.characters for p in c.anchor_phrases),
            *(p for p in cut.references.props for p in p.anchor_phrases),
        ]
        for phrase in all_phrases:
            if phrase.lower() not in anchors_haystack:
                errors.append(
                    f"{ck}: Invariant 4 (anchors): missing anchor phrase {phrase!r} in subject_and_prop_anchors"
                )

    # Invariant 5: depends_on_cut exists & graph is a DAG (no cycles)
    for ck, cut in cuts_by_key.items():
        dep = cut.continuity.depends_on_cut
        if dep is not None:
            if dep == ck:
                errors.append(f"{ck}: Invariant 5 (DAG): cut cannot depend on itself")
            elif dep not in cuts_by_key:
                errors.append(f"{ck}: Invariant 5 (DAG): depends_on_cut {dep!r} not found in document")

    errors.extend(_check_dag_cycles(cuts_by_key))
    return errors

