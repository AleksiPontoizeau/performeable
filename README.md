# Performeable

Performeable turns recurring corrections into checks that run on a pull request. The Mac also measures correction frequency and runs a single-owner Telegram bot for VoxClone feature builds and a private landing-page sandbox.

Performeable saves corrections to recurring Codex work, turns them into regression tests, and compares revised instructions with the skill you use today. You approve each change. The CLI and the paired Telegram bot share the same workflow files.

## Teach a recurring workflow

Install Python 3.10+ and sign in to the Codex CLI with your ChatGPT plan. The workflow runner uses the configured model and reasoning setting. The existing pull request and weekly correction checks are described below.

```sh
./scripts/perf init weekly-seo
./scripts/perf run weekly-seo --input weekly-evidence.md
./scripts/perf feedback weekly-seo RUN_ID "Compare two complete 28-day periods."
./scripts/perf improve weekly-seo
./scripts/perf show weekly-seo PROPOSAL_ID
./scripts/perf approve weekly-seo PROPOSAL_ID
```

Replace the IDs with those printed by the preceding command. Supply a short evidence file from your review. `--expected-file corrected-report.md` on feedback supplies your own example. Praise and new tasks do not become corrections. Each correction records its source run and date. A regression test enters the suite only after the original output fails a property and a corrected example passes every property.

A coordinator chooses one or two specialists for the input. They inspect the evidence in separate read-only Codex sessions. An author writes the report and a verifier checks it against the evidence and skill. The author gets one repair attempt. Run records contain the output, assignments and verification result.

`perf eval` replays every case. `perf improve` reuses each case’s evidence and specialist findings for both skill versions. The author never receives the expected answer or the test properties. The score counts each property and the independent verification. A proposal needs at least one newly passing property and zero newly failing properties. One replay per version is a sample of model behavior. Review the diff and individual verdicts before approval. An edit to the active skill, eval suite or role configuration invalidates the approval. `perf rollback weekly-seo PROPOSAL_ID` restores the previous version while the approved revision is still active.

### Connect your weekly SEO/GEO review

Connect the folder that receives dated reports. The adapter reads the Search Console period header and whitelisted numeric rows. It treats GEO observations outside that extract as unavailable. Your original reports stay in their source folder.

```sh
./scripts/perf connect weekly-seo /path/to/weekly-reviews \
  --glob '????-??-??/RELEVE.md' --seo-aggregates --future-only
./scripts/perf cycle weekly-seo
./scripts/perf watch weekly-seo --interval 300
```

Use `watch` for a foreground loop (Ctrl-C stops it). The installed Mac bot also checks connected workflows every five minutes. Each new or changed input runs once per content version. A failed verification can generate a verifier-sourced case. A changing suite triggers a new comparison and eligible proposals wait for approval. Three failed attempts pause an event. Fix the source or sign-in, then use `perf cycle weekly-seo --retry`. Use `perf disconnect weekly-seo` to stop following the source. Your existing SEO collection schedule remains responsible for creating the evidence.

### Use Telegram

Send `/perf` in your paired private chat. Send `/perf run <aggregate evidence>`, then `/perf go`. Reply to the run receipt with a correction and confirm with `/perf go`. Use `/perf improve` and confirm to benchmark it. `/perf status` lists recent runs and pending proposals. `/perf show PROPOSAL_ID` shows the scores and gives the local diff command. `/perf approve PROPOSAL_ID` applies the revision. `/perf rollback PROPOSAL_ID` restores its predecessor. Messages contain IDs, counts and verdicts. Full reports and diffs stay on your Mac.

### Bring a different skill

```sh
./scripts/perf --workspace ./agent-work init release-notes --skill-from ./SKILL.md
export PERF_WORKSPACE="$PWD/agent-work"
./scripts/perf enqueue release-notes --input change-summary.md
./scripts/perf cycle release-notes
```

The default Mac workspace is `~/Library/Application Support/Performeable/improvements`. Linux uses `~/.local/share/performeable/improvements`. Set `PERF_WORKSPACE` or pass `--workspace` before the command to choose a different location. On Telegram, `/perf use release-notes` selects an initialized workflow in the bot’s workspace. The installed entry point can also be linked into your PATH as `perf`.

| Path in the workspace | Contents |
| --- | --- |
| `skills/<workflow>/` | Active `SKILL.md` and editable specialist descriptions in `workflow.json` |
| `memory/<workflow>/` | Dated corrections with their source |
| `evals/<workflow>/` | Inputs, original outputs, corrected examples, properties and calibration results |
| `runs/<workflow>/` | Reports, individual verdicts, comparisons and both skill revisions |
| `inbox/<workflow>/` | Queued task and feedback files |
| `.performeable/` | Private source connection, queue state and delivery receipts |

New workflow folders ignore private evidence in Git. Review cases before deliberately sharing them. Use `--json` before any CLI command to inspect its complete record.

## Run the evals

Install Git and uv. CI uses uv 0.11.7, Python 3.12.13 and the versions in `perf-evals/uv.lock`, including Playwright 1.65.3. From a clean checkout run:

```sh
./perf-evals/run_checks
```

The runner installs its locked Python dependencies and matching Chromium. On minimal Linux images install the system libraries first:

```sh
uv run --locked --project perf-evals playwright install --with-deps chromium
```

The bundled task serves the candidate and reference on loopback. It checks the heading reference, changed paths, 16 px stack gap, details disclosure, heading weight and coverage at 375, 768 and 1440 px. Four additional patterns are measured by recount. The default task uses exact screenshot comparison and needs no model account. Exit 0 means every requested executable check passed. A failed expectation exits 1 and invalid input exits 2.

```sh
./perf-evals/run_checks --task perf-evals.task.json --only layout,flow
./perf-evals/run_checks --artifacts runs/browser
./perf-evals/run_checks --repo . --snapshot /tmp/perf-start.json
```

### How to add perf-evals to another repo

1. Copy `perf-evals/`, `perf-evals.task.json`, `scripts/ci.py` and `.github/workflows/perf-evals.yml` from a Git checkout. Copy tracked source files only. Add the ignore rules for transcripts, environments, runs and reviews to the destination.
2. Set `sites.candidate` to the destination’s static landing page or prebuilt static assets. Set `sites.reference` to a separate approved reference. Replace the sandbox expectations, allowed paths, selectors, gestures and viewports with the destination’s requirements. The CI worker serves static files from the PR and reads expectations from the trusted default branch. For a compiled site, produce the build in a separate, unprivileged job and serve its static output.
3. Keep the fixture’s `judge: exact` for pixel-identical captures. For semantic visual grading, omit that field and supply the reference and grading criteria. Each of composition, typography and styling must reach 4/5. A hosted semantic grade requires a repository Actions secret named `PERF_JUDGE_OPENAI_KEY`. Missing credentials fail the requested grade. The deployed sandbox uses exact comparison and makes zero paid judge requests.
4. Commit the harness to the default branch and run the command above in a fresh clone. Enable Actions, open a pull request and inspect the `perf-evals` comment and commit status. Make the status required in the target branch’s rules if desired. A simple negative control is a 19 px gap against the fixture’s 16 px requirement.

You can supply HTTP(S) pages instead of bundled static files for local work. For a Git scope check, name an explicit base and head or use `@base` and `@head` for the PR commits. In a clean local tree the latter compare HEAD with the working tree. A scope snapshot also includes staged, unstaged and untracked changes. More task-manifest detail is in [the eval guide](perf-evals/README.md).

## Weekly review

The baseline contains 676 corrections, 47 patterns and 168 distinct chats with eligible user inputs in the original 60-day window. Each such chat counts once, including sessions with zero corrections. The source folder contained no history CSV. The first row of [history.csv](perf-evals/history.csv) is explicitly reconstructed from the verified audit and reviewed index. The Mac keeps the historical evidence under `~/Library/Application Support/Performeable/audit/`. Override the input directory with `PERF_AUDIT_DIR`.

The weekly run counts active chats whose first recorded session started strictly after the offset-aware timestamp in `perf-evals/baseline.json` (`rules_applied_at`). Resuming an older chat keeps its original start. Each pattern’s corrections per eligible session are compared with its original baseline rate. A decrease of at least 30% is improved, an increase of at least 30% is worse, and values between those boundaries are unchanged. The overall rate and each pattern require at least three corrections in both periods. Smaller samples are labeled “too few data.” A window without eligible sessions has no rate. Telegram receives only dates, aggregate numbers and the frozen pattern labels. The Markdown report covers all patterns. The evolving aggregate history is in `perf-evals/reviews/history.csv`. Raw transcript data stays out of Git and Telegram. Unseen inputs are reviewed through the signed-in Codex plan using the original contextual rubric.

```sh
./weekly_review.sh --report-only
./weekly_review.sh                  # send the report to the paired chat
./weekly_review.sh --scheduled      # run or retry the latest Sunday 18:00 Paris slot
./weekly_review.sh --week-ending 2026-12-06  # reuses the saved delivery receipt
./perf-evals/recount --frozen --baseline-window --reviewed-only
```

Reports and delivery receipts live in `perf-evals/reviews/`. A saved successful delivery prevents duplicate scheduled messages. A missing Telegram pairing leaves the report pending for delivery. The classifier lock records hashes of the counting code, rubric and baseline, and its requested Codex model ID. Historical decisions are reused only when the audited input fingerprint matches. The provider controls the model behind that ID.

### Pair Telegram on the Mac

1. Open [@BotFather](https://t.me/BotFather), send `/newbot`, choose a display name and an available username ending in `bot`. Open the new bot and tap **Start**.
2. Run `./scripts/pair-telegram` in Terminal from this checkout. Enter the token at the hidden prompt. Send the one-time pairing message to your bot in your own private chat. The helper reads the matching update, displays your own chat ID and stores the token, user ID and chat ID in a mode-600, gitignored `.env`.
3. Run `./scripts/install-launchd` to install or refresh the two LaunchAgents. Pairing also wakes already installed jobs. The bot uses long polling and accepts messages only from the paired user in that private chat. Keep one receiver running for the token.

The weekly job is due Sunday at 18:00 in `Europe/Paris`. It also checks its due date every 15 minutes and at login to catch a sleeping or traveling Mac. The next eligible run delivers the latest due report. LaunchAgents run in the signed-in macOS user session. macOS restricts background access to Documents, so the installer copies the runtime to Application Support and links its private reports, memory, logs and credentials into the working checkout. Rerun the installer after changing the local bot or weekly scripts.

```sh
launchctl print "gui/$(id -u)/com.performeable.weekly-review"
launchctl disable "gui/$(id -u)/com.performeable.weekly-review"
launchctl bootout "gui/$(id -u)/com.performeable.weekly-review"
```

Run `./scripts/install-launchd weekly-review` to re-enable it. The bot’s label is `com.performeable.bot`. Run `./scripts/bot` in the foreground when its LaunchAgent is stopped.

## Telegram sandbox orchestrator

The Mac needs a GitHub CLI login with access to the private sandbox and `codex login status` must report ChatGPT. The worker uses subscription quota. It checks the login type and removes API key variables before invoking `codex exec`. A timeout and a maximum of two correction runs bound each task. GitHub-hosted CI uses the repository’s normal Actions allowance.

For a new installation, create a private `performeable-sandbox` owned by the same individual GitHub account. Run `./scripts/seed-sandbox` and `./scripts/install-runner` from the main checkout. In the sandbox’s Actions settings allow GitHub Actions to create pull requests. The installer registers a repository-scoped macOS runner. Its label is `performeable-codex`. The user’s Codex login stays on this Mac. The local GitHub CLI creates issues as the repository owner. Only that owner’s approved task issues and structured retry comments start a worker.

1. Send the bot a task. It loads the global Codex `AGENTS.md`, the project rules and local `memory/*.md`. The bot first checks feasibility against the two editable sandbox page files. An unsupported clause stops the whole request and returns one smaller task. Named references are resolved on the sandbox branch and pinned to their blob revisions. Missing or ambiguous references require a repo path. The preview names the model and reasoning setting read from the signed-in Mac CLI and lists executable browser or file checks. Approval and execution recheck the model and references. Sending an unsupported draft revision discards the old approval prompt. Reply **go** to create the issue. You can revise or discard the draft first.
2. The issue workflow creates a task branch, asks Codex for proposed edits to the approved sandbox files, commits them and opens a PR. It explicitly dispatches hosted CI. The approved browser assertions run against the actual PR head at all three widths.
3. The bot sends the PR link, check table and a summary of the actual markup or styles changed and line totals. Reply **merge**, **close** or send a correction. Merge verifies the same head and a successful `perf-evals` status. Each correction is dated and linked to the PR in local `memory/corrections.md`. A third correction stops the task for a human decision.
4. Use **/status** for pairing, Mac runner availability, free disk space, queued and running tasks, and the last three worker results with their PR links. A failed run before a PR exists links to its Actions log. The bot persists its active task and appends transitions to private `logs/tasks.jsonl`. No global instructions, raw chats or account tokens are copied to the sandbox.

The production target is sandbox `main`. The three integration journeys use disposable QA branches so they can exercise merging and closing without promoting a test change. Run the integration command below only when you intend to create real private issues, PRs and workflow runs. The Telegram HTTP transport is simulated in this harness. The spec generator, Codex worker, GitHub APIs and CI stay live.

```sh
. ./perf-evals/python-env.sh
uv run --locked --project perf-evals --group telegram python tests/footer_runs.py
```

To stop the Mac runner:

```sh
(cd ~/.local/share/performeable/actions-runner && ./svc.sh stop)
```

[Codex non-interactive execution](https://learn.chatgpt.com/docs/non-interactive-mode) · [Telegram bot setup](https://core.telegram.org/bots/tutorial) · [GitHub workflow triggers](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)

## Telegram repo builder for VoxClone

Send `/build F1` in the paired private chat to build the first feature. `/status` shows the feature, step, attempt and last eval. `/stop` cancels the running process and keeps the checkout, its edits and its local step branches. Other messages use the existing sandbox workflow.

Set `TARGET_REPO=/absolute/path/to/VoxClone` in the private bot `.env` or the bot environment. The Mac needs Node/npm, Git, an authenticated GitHub CLI with access to VoxClone, and a signed-in Codex CLI. The LaunchAgent needs a checkout it can read, e.g. `~/.local/share/performeable/VoxClone`. Run `./scripts/install-launchd bot` after installing the builder. The builder resolves the absolute Codex executable from PATH and uses high reasoning for implementation and review.

The contract is `docs/MANIFESTO.md` in that checkout. Its Features section uses headings such as `### F1. Voice quality` and a multiline `Done when:` for each feature. Optional `### F1 / Task 1: …` briefs supply ordered steps with their own acceptance criteria. A feature without subtask briefs uses its own acceptance criterion as one step. The final step also checks the feature-wide criterion. The next feature requires its predecessor's merged, passing feature PR.

Each build fetches the GitHub default branch into a fresh private checkout under `logs/builds/<run-id>/checkout`. It includes the pinned manifesto and writes `tasks/<feature-id>.md` in the feature branch. Each `feat/<id>-<step>` starts at the preceding checked commit. The controller runs the trusted guardrails against the cumulative diff, npm test, typecheck, lint, RLS tests and explicit step acceptance tests. It also runs VoxClone's full `npm run check` before publishing. Failed steps give Codex the diagnostic and stop after three attempts. Run `scripts/guardrails.sh <base-commit>` from a target checkout to check tracked and new files. It checks protected paths and provider config, then a separate read-only Codex review traces outbound DM calls and checks the actual acceptance tests. An inconclusive review fails the build.

Only the final step branch is pushed. The bot opens a single draft PR, waits for GitHub checks on the tested SHA and reports the changes, test instructions, results and open questions. An interrupted or failed run retains the checkout path in `logs/build.json`. Build eval records live alongside the checkout in `evals.jsonl`. Failed evals and the authenticated GitHub user's PR conversation comments, inline comments and review bodies enter `memory/corrections.md`. The bot polls for feedback every two minutes. Later implementation prompts include up to five relevant patterns.

Run the offline builder and sandbox regression suite with:

```sh
uv run --locked --project perf-evals --group telegram python -m unittest discover -s tests -p 'test_*.py'
```
