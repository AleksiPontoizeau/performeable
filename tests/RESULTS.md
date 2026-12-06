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

## Weekly review

The historical replay recovered all 676 corrections from 1,903 eligible user inputs. The December 6 weekly report covered 158 inputs and 25 active sessions. It found 70 corrections, or 2.800 per session, compared with the historical 4.024 per session. The Markdown contains all 47 patterns. A delivery receipt requires a successfully paired Telegram chat.
