# Performeable — project brief

## Mission
Make advanced agent workflows usable by any founder who already uses
Codex or Claude Code: prompting, memory, skills, eval loops, and
subagent orchestration. Core promise: "A correction should stick."

## First user
Me (Alexis). Dogfood target: my weekly SEO agent. Every feature must
work on that workflow before it is generalized.

## Principles
- Plain files over databases: memory, skills, evals live as markdown/JSON
  in the user's repo, readable and editable by humans.
- Works with existing harnesses (Codex CLI, Claude Code). Do not build
  our own model or agent runtime.
- Every automatic change to a skill must be backed by an eval result
  and be reversible (versioned, diffable).
- Human approves before any change is promoted.
- Small, tested increments. Each phase ends with a working demo.

## Core concepts
- Skill: a SKILL.md file with instructions + rules for one recurring task.
- Memory: memory/ folder of facts, decisions, and corrections, with
  source and date for each entry.
- Eval case: input + bad output + correction + expected properties.
- Check: deterministic (code) or LLM-judged (rubric prompt), returns
  pass/fail + reason.
- Loop: propose skill change -> replay all eval cases -> compare scores
  -> keep only if better and no regressions -> ask human to approve.

## Tech
TypeScript (or Python), CLI first: `perf` command. Web UI later.
Use the OpenAI/Anthropic APIs for judging. Log every run to runs/.

## Out of scope for now
Multi-user SaaS, billing, marketplace, fine-tuning, UI polish.

## Apply recurring feedback

Before editing:
- Restate the task in one line and list the files you plan to touch. If the
  request is ambiguous or needs files outside that list, ask first.

While working:
- Visual reference given: screenshot your result at the same size as the
  reference (desktop + mobile) and list every visible difference before
  saying done. Fix them or explain why not.
- Spacing/layout: use the project's spacing scale and tokens only. Check
  at 375px, 768px and 1440px.
- Brand: use only the colors, fonts and assets in the project's design file
  (e.g. design.md). If none exists, ask me before choosing.
- Interactions: test the exact gesture I described, from the starting state
  I described, in the browser (Google Chrome). Report the steps and the result.
- Facts about me, my company or customers: use AGENTS.md or my latest
  message. If unsure or possibly outdated, ask. Never invent.
- Writing for me: match the tone of my examples, write to the reader I named,
  and keep the purpose I stated. If I gave no example, ask for one.

Before saying done, end with a "Done report":
- Files changed (must match the planned list, or explain why not)
- Every item I asked for, each marked checked / not checked
- Screenshots or test output as proof
- Result of `run_checks` if the project has perf-evals
- Final action taken (deploy, send, merge) with proof: URL, log or ID
- Anything left undone
