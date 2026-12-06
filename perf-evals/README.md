# Task manifests and historical recounts

The root manifest is a working specification for a local, static landing page. Every automated case has a name and a source for its expectations. Choose the task’s requirements before inspecting the candidate.

| Check | What to provide |
|---|---|
| reference | Candidate URL, viewport, reference image or distinct page, optional clip selector and comparison criteria. Use `judge: exact` for the portable fixture or omit it to request the structured vision judge. |
| scope | Repository, base and optional head or starting snapshot, allowed files/directories and optional required paths. A trailing slash allows descendants. |
| layout | Visible selectors, viewport and bounds in CSS pixels. Supported metrics include width, height, gap, left/top offset and centerline offset. |
| flow | Observable before/after assertions and the actual gesture between them. The case starts in a new browser context. |
| brand | Expected computed color, weight, font, border radius or asset path for named elements. The webfont option verifies actual font loading. |
| coverage | Explicit case names and the assertions for every case and viewport. Missing or extra definitions fail. |

The browser supports clicks, key presses, fill, check, uncheck and hover. Assertions cover visibility, text, URL, attributes, counts and checked state. Set `PERF_EVAL_CHROME` to an installed Chrome executable to use Google Chrome locally. Otherwise the launcher installs the locked Chromium revision. Browser evidence can be saved using `--artifacts runs/browser`. A semantic visual grade can tolerate small shifts, so use a separate geometry check for exact spacing.

## Recount

```sh
./perf-evals/recount --frozen --from 2026-11-01 --to 2026-11-30
./perf-evals/recount --frozen --baseline-window --reviewed-only
./perf-evals/recount --from 2026-12-01 --to 2026-12-05 --sessions /path/to/private/sessions --output /private/report.json
```

The parser reads eligible user turns from JSONL and Zstandard logs, joins split chats, suppresses replays and applies local withdrawal records. Date-only endpoints are inclusive Paris calendar dates. Offset timestamps specify precise instants. `--fresh` forces new contextual review. `--decisions` accepts prior decisions with matching source fingerprints. The detailed recount JSON can contain quotations and locations and belongs in private storage. `weekly_review.sh` discards its temporary detailed JSON and writes only the aggregate Markdown.

The original index, curated audit and local withdrawal exceptions reside outside the repo. For a verified original-window replay, point `PERF_AUDIT_DIR` at the private directory holding `corrections.json`, `reviewed-index.json.gz` and `withdrawals.json`. The SHA-256 digest connects the original corpus to the shared baseline. Unseen inputs use the pinned classifier on the Mac’s signed-in Codex plan. A missing source or unresolved input withholds comparisons.

[Installation and weekly scheduling](../README.md)
