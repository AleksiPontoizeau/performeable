# Verification on 6 December 2026

Both repositories are private. The two proof pull requests in the main project stay open for inspection.

| Proof | Expected change | Result |
|---|---|---|
| Token-based gap | Keep the 16 px gap at all three widths | Six executable checks passed. [PR table](https://github.com/AleksiPontoizeau/performeable/pull/1#issuecomment-7462836561) |
| Off-scale gap | Set the stack to 19 px | Only layout failed. The browser measured 19 px against 16 px. [PR table](https://github.com/AleksiPontoizeau/performeable/pull/2#issuecomment-7462837950) |

## Footer task

Each journey began with “add a footer with my name to the sandbox landing page”. The project brief supplied **Alexis**. All three used the production Telegram handler with a simulated Telegram HTTP transport. The local spec generator and the GitHub Actions worker both called Codex with the Mac’s ChatGPT plan login. GitHub issues, commits, branches, PRs and CI were real. The first merge used a disposable QA branch.

| Journey | Conversation and outcome | GitHub evidence |
|---|---|---|
| 1 | Reviewed spec, go, six checks passed, merge. The rendered footer read **Alexis**. | [Issue](https://github.com/AleksiPontoizeau/performeable-sandbox/issues/3) · [Worker](https://github.com/AleksiPontoizeau/performeable-sandbox/actions/runs/47688462559) · [Merged PR and table](https://github.com/AleksiPontoizeau/performeable-sandbox/pull/6#issuecomment-7462968921) |
| 2 | Reviewed spec, go, one correction on the same branch, six checks passed, close. The footer read **Built by Alexis**. | [Issue and correction](https://github.com/AleksiPontoizeau/performeable-sandbox/issues/1) · [Retry](https://github.com/AleksiPontoizeau/performeable-sandbox/actions/runs/47688934266) · [Closed PR and table](https://github.com/AleksiPontoizeau/performeable-sandbox/pull/4#issuecomment-7462953777) |
| 3 | Reviewed spec, go, two corrections on the same branch, six checks passed. The third correction stopped at the limit. The test owner closed the PR. The footer read **A page by Alexis.** | [Issue and corrections](https://github.com/AleksiPontoizeau/performeable-sandbox/issues/2) · [Second retry](https://github.com/AleksiPontoizeau/performeable-sandbox/actions/runs/47689116317) · [Closed PR and table](https://github.com/AleksiPontoizeau/performeable-sandbox/pull/5#issuecomment-7462961229) |

Each journey also supplied a message from another user and a group message. Neither produced a reply. All nine final Google Chrome captures showed the expected footer. At 375, 768 and 1440 px, clicking the disclosure from its collapsed state revealed its description and a second click hid it. The heading matched its approved reference at all three sizes. The visible change from the original sandbox page was the footer below the disclosure.

The test harness writes the complete simulated conversations under `runs/footer-<tag>/report.md`, the isolated correction memories under each run, and labeled task events to the private journal.

## What broke during setup

- The first sandbox checks received HTTP 403 while loading the approved issue. Giving the trusted CI job `issues: read` allowed it to run the issue-specific browser assertions.
- GitHub’s combined-status response omitted the creator. The bot now verifies the author from the commit-status list and checks the table against the reviewed SHA before merging.
- macOS denied the LaunchAgents access to Documents. The installer now runs a private copy under Application Support and links its mutable data into the checkout.
- iCloud evicted files in the original in-project Python environment and delayed startup. Mac launchers now use a pinned environment outside Documents.

## Weekly review on December 6, 2026

The historical baseline replay recovered 676 corrections from 1,903 eligible user inputs across 168 chats. The first December 6 message counted 70 corrections in 25 sessions before applying the intervention cutoff. The corrected report below supersedes that figure.

## December 7 bot verification

The paired Mac runs the updated bot and the sandbox worker is published on its default branch. Sandbox issue #7 was closed as unplanned. Its only worker run was attempt 1, which failed before the closure and produced no PR. [Closed issue](https://github.com/AleksiPontoizeau/performeable-sandbox/issues/7) · [Earlier run](https://github.com/AleksiPontoizeau/performeable-sandbox/actions/runs/47864953693) · [Deployed sandbox worker](https://github.com/AleksiPontoizeau/performeable-sandbox/tree/eb38c0c98528b8382f362d4806aa05abf45f082e/orchestrator)

Six requests were rejected before a spec was written. Sending **go** after each rejection produced no issue. The valid requests each received a preview naming **gpt-6.2-astra** with **max** reasoning. The live test used the signed-in Codex plan, the real GitHub sandbox tree and an isolated Telegram transport. Each accepted spec then went through the production worker proposal function and the CI manifest compiler in a temporary Git repository. The test permitted only read operations on GitHub.

| Request | Result | Reply or verification |
|---|---|---|
| Issue #7 launch video, supplied project video, live campaign, waitlist signup and GPT 6 Luna Max | Rejected | Identified the unavailable media and campaign tools, the external signup condition, the missing reference and the different configured model. Offered a static launch and waitlist section. |
| Add launch copy and post it to Telegram | Rejected | Explained the missing publishing tool and offered to put the announcement on the sandbox page. |
| Generate a voiceover | Rejected | Explained the missing audio tool and offered a written voiceover prompt on the page. |
| Add a Welcome footer and wait for customer approval next week | Rejected | Offered the same footer with an exact-text test in CI. |
| Use GPT-99-Nova for a footer | Rejected | Reported the requested model absent from the plan catalog, named the configured model and offered a local footer edit. |
| Use the pasted launch-brief.md | Rejected | Asked for its exact path after a search of the sandbox tree. Offered a paragraph using supplied text. |
| Add a footer with my name | Accepted | Chrome found a visible footer containing Alexis. |
| Add a paragraph beneath the disclosure using the reference heading | Accepted | Resolved the file to **perf-evals/fixture/reference.html** and pinned its blob. The paragraph exactly matched “Performeable sandbox”. |
| Set the disclosure’s font weight to 600 | Accepted | Chrome measured a computed font weight of 600 on the summary. |

Each generated change passed reference, scope, layout, flow, brand and coverage at the configured test sizes of 375, 768 and 1440 px. Facts, finish, repeat and tone are count-only. A separate check captured screenshots at all three widths and verified that the stylesheet existed. Deliberately expecting the wrong CSS value produced exit 1.

The installed status handler read the signed-in pairing, Mac filesystem and live GitHub runner and workflow APIs. The runner was online, disk free was 6.8 GiB, the queue was empty and there was no active worker task. Its three results were the earlier failure for #7, the successful task #2 and the successful task #1. The test of the installed handler used a simulated inbound update. Telegram itself authenticated the bot and accepted the corrected weekly message. [Task #2 PR](https://github.com/AleksiPontoizeau/performeable-sandbox/pull/5) · [Task #1 PR](https://github.com/AleksiPontoizeau/performeable-sandbox/pull/4)

The global rules were applied on December 6 at 11:42:05.880072 Paris time. The frozen recount found zero eligible sessions started by 18:00 that Sunday. The overall result and all 47 patterns were labeled **too few data**. Telegram accepted the corrected top-ten summary as message **13**, superseding message **4**. Running the same weekly command again returned the saved receipt.

Run the regression tests locally with these commands.

```sh
. ./perf-evals/python-env.sh
uv run --locked --project perf-evals --group telegram python -m unittest discover -s tests -p 'test_*.py'
uv run --locked --project perf-evals --group telegram python tests/test_feasibility.py --live
```
