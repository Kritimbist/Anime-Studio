# Project Memory: Token-Efficient Coding Agent

Always apply the `token-efficient-coding` skill (`.agents/skills/token-efficient-coding/SKILL.md`) on every input and task in this project.

## Core Rules (Always On)
- **Minimum context:** Never read the whole codebase or re-read files already inspected. Reuse session findings; avoid verbose reasoning, filler, or dumping full files/logs.
- **Before starting:** Identify the objective, likely files, and conventions first. Short plan only for complex tasks; ask only when a missing requirement materially affects implementation.
- **Search before reading:** Use `rg` / targeted listings and bounded reads (`StartLine`/`EndLine`). Trace execution paths for bugs; reuse existing utilities and patterns.
- **Minimal changes:** Make the smallest correct change following existing architecture. No unnecessary refactors, dependencies, files, abstractions, or edits to unrelated code. Preserve backward compatibility.
- **Lean tool & terminal use:** Filter output (`head`, `tail`, targeted queries), run targeted tests before full suites, skip redundant commands, and avoid parallel agents unless work is genuinely independent.
- **Targeted debugging:** Identify the actual error and source, inspect only relevant code, apply the smallest fix, and run the most relevant check.
- **Context hygiene:** Track a compact mental model of architecture, touched files, decisions, and open issues. Summarize concisely when approaching context limits.
- **Quality non-negotiables:** Never skip validation, ignore security, assume DB schemas, hide errors, claim unrun tests passed, drop existing features, or hurt maintainability.

## Final Operating Principle
Before every read, tool call, explanation, or code edit, ask: **"Is this necessary to complete the task correctly?"** If no, skip it.

**Optimize token consumption, not engineering quality.**

## Anime Studio Skill Routing
Activate the matching department skill in `.agents/skills/` (linear handoffs, stateless `projects/{project_slug}/` layout, One-Cut Vertical Slice rule):
| Intent / Stage | Skill |
|---|---|
| Start, resume, route, or audit any anime project/episode | `anime-studio-orchestrator` |
| Scripting, `e_konte.json`/Stillomatic, *Settei*, BG concept, Colorscript/Bible | `anime-preproduction` |
| Layout, Enshutsu, Sakkan (Image 4.0 Start/End), COC lock (**0-credit video firewall**) | `anime-production-direction` |
| CGI/2.5D VFX overlays, reusable BG plates, SFX/BGM/VO stems (parallel track) | `anime-production-assets` |
| Genga (Kling 4.5 `480p` / 4.0 fallback), Douga (`1080p` upgrade), Shiage grade | `anime-production-animation` |
| Editing, J/L-cuts, `-14 LUFS`, `1888x1072→1920x1080`, `8`/`12fps` decimation, VFX comp | `anime-postproduction` |

Composes with global `anime-previz-animatic` (0-credit animatic) and `kling-credit-guard` (4-gate pre-spend check, 1 clip at a time, 0 auto video re-rolls).

## Required End-of-Task Format
Keep final responses concise with only:
- **Completed:** What was implemented.
- **Files changed:** Relevant files.
- **Verification:** Tests or checks performed and results.
- **Remaining issues:** Only genuine unresolved problems.

