# VideoEditor team

## Open the team

From Windows PowerShell, launch the installed PowerShell 7 host once.

```powershell
pwsh -NoProfile -File D:\VideoEditor\Start-VideoEditorTeam.ps1
```

The existing project is a Git checkout on `feature/videoeditor-autoedit` with a local `main` base. Use the same Windows user that owns the authenticated Codex, Claude and Herdr clients. The installed Orchestra distribution provides its own runtime. No WSL shell, change to the Docker backend, global model override or permission bypass is needed.

To see the team from a fresh terminal, use `herdr session attach VideoEditor`. Open the workspace containing **ve-lead**. On the audited host it is **w1**. Each role has a separate full-sized tab. Tab 2 is a retained shell. A separate workspace can display the same project label. Select the agent by name if a narrow terminal hides tabs.

```powershell
herdr --session VideoEditor agent focus ve-codex-backend
herdr --session VideoEditor agent focus ve-lead
```

| Role | Tab at deployment | Responsibility | Client and model |
| --- | --- | --- | --- |
| ve-lead | 1 | Native lead, event decisions, review evidence and integration | Codex gpt-6.3-astra max |
| ve-codex-reviewer | 3 | Official reviewer for privacy, correctness, integrity and tests | Codex gpt-6.3-astra max |
| ve-claude-reviewer | 4 | Independent media, architecture, timing, compatibility and UX review | Claude claude-opus-5-6 max |
| ve-codex-backend | 5 | M1 and M2, APIs, private transfers and recovery | Codex gpt-6.3-astra max |
| ve-codex-frontend | 6 | M6, responsive dashboard and controls | Codex gpt-6.3-astra max |
| ve-claude-backend | 7 | M4 and M5, vision, captions, audio and renders | Claude claude-opus-5-6 max |
| ve-claude-frontend | 8 | M3 and M7, recommendations and integrated experience | Claude claude-opus-5-6 max |

The model catalog in Orchestra 6.63.9 returns UNRATED for both exact models. Their native client selectors accept them. Claude effort is set by the client because the installed Orchestra registry does not supply its effort flag. Leave all organization and model restrictions in effect. When a client needs trust, sign-in or an unavailable model, inspect its tab. Do not enter credentials into agents or swap models.

## Inspect or resume

```powershell
Set-Location D:\VideoEditor
pwsh -NoProfile -File .\scripts\Get-VideoEditorStatus.ps1
pwsh -NoProfile -File .\scripts\Resume-VideoEditorTeam.ps1
```

The status command verifies real clients, current directories, model evidence and distinct conversations. Idle engineers are available for work. A tab title alone proves nothing. The launcher targets only the named session. It retains existing clients, remembers local conversation IDs in the ignored run directory, uses one exclusive startup lock and checks the native manager lease. It compares the terminal IDs seen by Herdr and Orchestra. The installed Windows runtime checks the manager's process, working directory and session. The scripts require the audited Herdr and Orchestra versions. Review command compatibility before changing those version checks.

[VideoEditorPlan.md](../scripts/VideoEditorPlan.md) is the reproducible plan. The private copy, state, review patches and logs live under `.orchestrate`. A saved run can carry additional one-line bullets at the start of each milestone’s `Notes from user` section. The launcher preserves those notes and verifies the required plan lines, assignments, dependencies, models and reviews. Reconcile any other difference before resuming. Keep the saved tasks and review evidence intact.

An enabled heading is eligible for dispatch. Saved native state tracks actual progress. The four isolated worktrees are siblings under `D:\VideoEditor-wt`. Setup uses locked project dependencies. Never point a worker at the production data directory.

The first startup validates the plan, checks the existing branch and runs native startup, a team dry run and the M1 dispatch. A running manager stays in place. A stopped run uses native resume. The lead handles native wake-ups using `orch events` from its own pane. Other observers can inspect `orch events --peek` with `$env:HERDR_SESSION='VideoEditor'` in a dedicated PowerShell. Leave the event queue to the lead. A named worktree or successful dry run does not establish task delivery. Confirm the milestone, assignment and log.

## Independent reviews

The project launcher disables Orchestra's extra between-task `/compact` prompt for its own manager process. The installed Windows bridge passed that prompt as a filesystem path. A completed compact event could therefore leave a worker waiting for a path and change the next assignment. Codex and Claude retain their built-in context management. This setting takes effect on the next manager launch and leaves other projects unchanged.

The launcher allows up to 180 minutes per coding attempt and 60 minutes per native review. The longest planned task takes 150 minutes before validation. The installed 45-minute default interrupted a healthy Windows integration run. A timeout parks the work on a local Orchestra ref. Check the pause reason, inspect `git show --stat refs/orch/feature-videoeditor-autoedit/M2` for an M2 pause and confirm the affected pane and checkout are idle. The lead can then run `orch dispatch M2 --to ve-codex-frontend` for that assignment. Use the actual task and worker shown in the saved run. Verify the recovered files, rerun checks and require both reviews. Never infer success from a parked commit.

For every native review round, the official reviewer alerts ve-lead with VE_DIFF_READY, the milestone, round and SHA-256 of `.orchestrate/review/Mn/diff.patch`. The lead dispatches that exact diff to ve-claude-reviewer. The reviewers inspect code, affected callers and tests independently. Each reports concrete evidence, remaining test gaps and BLOCKER, HIGH, MEDIUM or LOW findings. The lead records the second review in `.orchestrate/independent/Mn.md` against that hash and round. A pending record or baseline report cannot approve a patch. The official reviewer checks the matching evidence before approval and returns serious findings through the native fix cycle. Recheck the actual fix and rerun tests on the integration branch. Neither reviewer may push, merge, use personal data or grant approval on a user's behalf. M7 requires separate evidence for live and physical checks.

## Safe interruption

The integration checkout belongs to Orchestra during a branch check. Before any separate operator edit or commit, confirm the `merging` field in `.orchestrate/state.json` is null and the index has no staged milestone. Keep parallel work in the assigned worktrees. While Orchestra is testing a staged merge, do not edit, stage or commit in the primary checkout. The installed runtime can roll back its staged changes on failure. A second writer in that interval risks losing work or including unverified files. Use explicit paths for operator commits. Wait for a clean checkout between integrations.

```powershell
pwsh -NoProfile -File D:\VideoEditor\scripts\Stop-VideoEditorTeam.ps1
```

The stop command requests a graceful stop of the project event manager. It retains client conversations, files, active shell panes and services. Let an in-flight client finish before shutting down. No task executes while the computer is powered off. After signing back in, resume with the same launch command.

If startup cannot identify a client, inspect its named tab and `.orchestrate/team.log`. Check `.orchestrate/autopilot.log`, `.orchestrate/manager.out`, the latest native event and the corresponding worktree before recovery. Preserve the worktree diff, task report and uncommitted files. Repair the specific missing dependency or sign-in first. For a stale pane, verify that its client has exited and Herdr sees an interactive shell. Resume to reopen the saved conversation. If a different conversation is active, preserve its work and resume the recorded conversation in that tab. Never overwrite the map with unverified identities.

The launcher pauses a verified manager before reconstructing missing roles. It refuses ambiguous identities and has bounded waits. Never delete state, locks, worker branches, original media or Docker volumes to clear a failure. A stopped manager is safe to resume after diagnosis. Escalate an unresolved conflict to ve-lead with the colliding files and the failed check. Keep integration and publication limited to the approved feature branch.
