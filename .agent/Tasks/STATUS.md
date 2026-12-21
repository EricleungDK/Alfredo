# Current status (2026-10-24)

- **Product**: `alfredo-tui/` — native Rust ratatui terminal orchestrating local Ollama
  coding agents (autopilot `/go`). The earlier desktop app and Python orchestrator were removed. `context.md` is a
  historical log.
- **Branch**: the product is on `main` (`feat/rust-tui` merged; side pane and worker
  context merged as PR #98, #99; success-rate fixes #100). Version 0.1.0 tagged
  `v0.1.0` at `8226708` (after release fix #104); draft GitHub release created, not
  published. Later changes are under `[Unreleased]` in `CHANGELOG.md`.
- **Build**: Rust 1.96.0, `cargo build --release --locked --manifest-path alfredo-tui/Cargo.toml`.
- **Mechanical review** (ek #20): every PR gets a `mech-review` check and one sticky comment from ek `v0`, which follows each ek release (`.github/workflows/mech-review.yml`, `docs/agents/testing.md`).
- **Test**: see `alfredo-tui/README.md#test` (fmt, clippy, `cargo test --locked`, 6 PTY
  smokes, Python unittests incl. `test_docs.py` doc-drift guards, `cargo audit`). CI:
  `.github/workflows/rust-terminal.yml`; tag `v*` -> `release.yml` draft release.
- **Eval**: `alfredo-tui/eval/` (issue #176) runs 7 fixed tasks through Alfredo (fixture or
  local Ollama) or Claude Code and emits schema-valid metrics JSON (M1-M16); fixture mode
  is smoked in CI by `tests/eval_smoke.py`. See `alfredo-tui/eval/README.md`. `--probes` (issue #190, `eval/probes.py`) fills M8/M9/M10/M14. `--code-health` (issue #219, `eval/code_health.py`) fills M15 (pedantic, non-test unwrap/expect via brace-matched `#[cfg(test)]`/`all(test..)`/`any(test..)` skipping, largest non-test module, test counts).
- **Headless** (issue #183): `--go GOAL --headless` (`src/headless.rs`) drives autopilot without a TTY: stderr progress lines, one JSON result on stdout, exit 0/1/2; smoked by `tests/headless_smoke.py`. `--resume --headless` (#280) continues a paused run; `--go` over a paused run exits 2 (discard: none, use `--conversation NAME`). Follow-ups: migrate `eval/run_eval.py`, `--doctor --json`, goal from stdin.
- **Compaction** (issue #187, owner decision: summarise, not trim): near 96 KiB (less with `--num-ctx`) the oldest chat turns are summarised by the conversation's model into a `compaction` note stored in place of them (`src/compaction.rs`, child module of `model`); `/compact` and `/clear`; smoked by `tests/compaction_terminal_smoke.py`. Reference: `docs/reference.md#long-conversations-compaction-and-clear`.
- **Chat tools** (issue #233, PRD #231 slice 02): plain chat runs an Ollama tool-calling loop (`src/chat_tools/`: registry with tiers, `read.rs` read_file/list_files/grep confined to the Coding Workspace, `run.rs` loop capped at 8 rounds); tool rounds shown in the transcript, sent as context, compacted and saved (conversation schema v19); smoked by `tests/chat_tools_terminal_smoke.py`. Reference: `docs/reference.md#chat-tools-read-only`.
- **Chat eval** (issue #240, slice 09): `--chat PROMPT --headless [--approve workspace-edits]` (`src/headless.rs`) runs one chat turn; the scripted policy (headless only, edit tools inside the workspace) answers the Approval gate and outcomes go to `chat-approvals.jsonl`. Eval task `T7-chat-tool-edit` (chat mode) proves grep -> read_file -> approved edit_file -> check.sh; trials record `approvals` and `chat`. Tests: `tests/headless_chat.rs`, `test_eval.py` ChatTaskTests, `eval_smoke.py`.
- **Chat approval** (issue #235, slice 04): mutating tools `write_file`/`edit_file` (`src/chat_tools/edit.rs`, Tier::Mutating) pause the loop; `src/chat_tools/approval.rs` builds the card (per-tool preview), waits on a modal y/n decision (0.5 s arm; Esc = deny), refuses if the file changed since preview, logs the outcome after execution to bounded `chat-approvals.jsonl` (not the task store; F4 shows it). Seams for #236-#238: CardKind, Decision, preview lookup. Smoked in `tests/chat_tools_terminal_smoke.py`. Reference: `docs/reference.md#chat-approval-and-file-edits`.
- **Chat undo** (issue #325): owner-typed `/undo` (`src/chat_tools/undo.rs`) restores the last chat turn's approved `write_file`/`edit_file` changes from pre-images in `chat-undo/` of the State Directory (256 KiB per file, 2 MiB per turn, never truncated); per-file refusal if the file changed since, is a symlink/read-only/excluded; logged to `chat-approvals.jsonl` as tool `undo`. No model tool, no `run_command`/Git coverage. Tests in `tests/chat_approval.rs`.
- **Chat git writes** (issue #237, slice 06): `src/chat_tools/git_write.rs` git_commit/git_switch/git_merge (Tier::Mutating, CardKind::Git) and git_push (new Tier::Push, CardKind::Push, red card; `Tier::allowlistable()` false for Push, for #238); host git, hooks off, fingerprint of HEAD/refs/index/status re-checked at approval; merge conflicts listed then aborted. Tests `tests/chat_git_write.rs` (temp repos + bare remote). Reference: `docs/reference.md#chat-git-writes-and-push`.
- **Chat always-allow** (issue #238, slice 07): `src/chat_tools/allow.rs` per-mission rules in `chat-allow.json` (tool, or run_command whole-word prefix; shell operators need an exact-command rule; HOST (escalated) runs are never always-allowable (issue #311); never Push via `Tier::allowlistable`); `a` on the card (`Decision::AlwaysAllow`, same arm delay); `Gate::with_rules` auto-approves before asking, still via `approval::apply`; log `rule` id, F4 shows it; `/allow [clear [ID]]`. Tests `tests/chat_allow_rules.rs`, PTY smoke. Reference: `docs/reference.md#chat-always-allow-rules`.
- **Chat shell** (issue #236, slice 05): `run_command` (`src/chat_tools/shell.rs`, Tier::Mutating) runs sandboxed via the worker bubblewrap argv (`worker::sandbox_argv`, network off) or, with `escalate`, on the host (`execution::run_on_host`, same process-group kill/timeout/output cap); `CardKind::Shell { escalated }` gives a red HOST card; escalated outcomes logged with `escalated`. Reference: `docs/reference.md#chat-shell-commands-run_command`.
- **Chat proposes governed work** (issue #239, slice 08): `propose_plan {goal, mode: plan|go, reason}` (`src/chat_tools/propose.rs`, Tier::Propose, no y/n card) ends the turn; `Session::apply` prefills an empty prompt with `/plan <goal>`/`/go <goal>` (typed text kept); Enter starts it via the normal command path. System prompt says when (ADR 0004). Smoked in `tests/chat_tools_terminal_smoke.py`. Reference: `docs/reference.md#chat-proposes-governed-work`.
- **Chat run_command cancel** (#302, PR #314): Esc, `/stop`, Ctrl+R, switching chats and quit (Ctrl+Q, SIGHUP/SIGTERM via #342/#355) kill a running `run_command`'s process group (`chat_tools::stop_running_commands` = `shell::stop_all` in `src/chat_tools/shell.rs`, called from `src/main.rs`); the killed run keeps a `⚙` row and logs `cancelled` (#333). Host children run in their own session with no controlling terminal (#304, `src/execution.rs` `new_session`). An in-flight `git_push` has no stop path yet.
- **Per-call tool results** (#271, PR #297): the chat tool loop reports each finished call as `Update::ToolResult` (`src/chat_tools/run.rs`, consumed in `src/model.rs` and `src/headless.rs`), so an interrupted turn keeps applied edits visible and in context and a `propose_plan` prefill is built from per-call results.
- **Headless chat stop** (#278, PR #298): a chat stopped by the output or step cap reports `"state": "stopped"` with a `"stopped"` label (`Stop::label`, `src/headless.rs`) and exits 1, with tool error detail; headless chat also runs beside the conversation owner without taking its lock and retries while another run creates the default mission (#279).
- **Unreadable conversation store** (#291, PR #299): a corrupt, oversized or unreadable conversation file is named in the error with a way out (`mv` it aside or `--conversation NAME`) and the original is preserved (`src/conversations.rs` `unreadable`).
- **Explicit `--model`** (#277, PR #295): applies to headless `--go`, headless `--chat` and `--doctor` over a saved model, is validated before the conversation opens, never saved, and is echoed as `"model"` in the headless JSON (`src/headless.rs`, `src/main.rs`, `src/doctor.rs`).
- **Edit refusals** (#289, PR #294; #292, PR #316): `write_file`/`edit_file` refuse read-only targets ("is read-only; nothing was written") and `edit_file` rejects `new_text` identical to `old_text` (`src/chat_tools/edit.rs`). Later edit rules: CRLF kept and shown on the card (#270), atomic temp-file writes (#265), `write_file` creates missing parent directories only after approval (#272).
- **Chat git without a terminal** (#267, PR #296): chat git write children are detached with `setsid` so they cannot prompt on the TTY (`detach_from_terminal` in `src/chat_tools/git_write.rs`).
- **Approval card hardening**: `y`/`n`/`a` are ignored while the draft is non-empty or right after another key (#264); the card keeps header, args and key line on screen (#268) and is sized by display width so wide-character diffs can arm (#410); format characters show as `<U+XXXX>` (#305); `a` shows the whole command or is not offered (#409); the active always-allow rule is named on approved rows and `/allow` lists rules in full (#320; `src/chat_tools/allow.rs`).
- **Chat context and limits**: root `AGENTS.md` is a capped, framed project note in the chat prompt (#322, `src/project_notes.rs`) and in `/go` worker and repair prompts (#363); `list_files`/`grep` skip git-ignored files (#343) and are bounded by scan, time and cancel budgets (#257); tool results are budgeted to the room left (#255, #290, #335, `src/chat_tools/budget.rs`); `--max-turns N` sets the tool-round cap (#321); `@path` attaches working-tree content (#344), also in headless chat (#282); Ctrl+O expands tool results (#258); a reply with no text fails the turn (#397); models without tool support get a notice (#254, #281).
- **Chat/prompt UI**: Markdown-styled replies (#400, `src/transcript_cache.rs`); Ctrl+J/Alt+Enter newlines and readline motions (#351); prompt box grows to six lines with Up/Down between lines (#398); live `/` type-ahead and filterable F1 picker (#364); tabs expand in replies, results and diffs (#404).
- **Autopilot and headless since 2026-10-22**: `/repair` re-enters the loop after a failed or partial `/go` (#332); Ollama unreachable mid-`/go` stops without repairs (#362); an unrecordable-command pause keeps its reason (#376); a passing check on an empty diff fails the run (#350); headless `--go`/`--chat` JSON gains `usage` (#283) and failures name their cause (`last_failure`, #387; the check's key error line, #415). Since 2026-12-20: a rejected plan names the task, acceptance criterion and reason (#795); a repair after a bare `AssertionError` from a `python -c` check shows the check's assert statements (#796, `worker::check_failing_lines`); two repairs in a row with no change stop the task with "the check may be wrong" even with budget left (#797, `autopilot_failure::no_change_stop`); headless `failed[]` keeps `check`, `failing_lines`, `planning_errors` and `planner_usage` (#798).
- **Folded worker code** (2026-11-08): the task detail's `Model output` and the agent view's `Worker` turn fold each FILE/EDIT block and each fenced prose snippet to one `▸ path · N lines` row (`so far` while open) via `worker::folded_output` (`src/worker/answer.rs`, rows shared with `display_output`); Ctrl+O shows the code (`TaskControl::code_expanded` in task detail, `agent_view::View::expanded` in the agent view). A live tail whose start was dropped (`Live::cut`, received bytes over the kept tail) folds its leading lines into `… N earlier lines`. No mouse capture: clicking is not supported. Tests: `tests/worker.rs` `folded_output_*`, `tests/dashboard.rs`, `tests/agent_view.rs`, `tests/agent_pane.rs`, agent PTY smoke.
- **Worker EDIT blocks** (#366): workers may answer a small change to a large approved file with strict `=== EDIT: path ===` SEARCH/REPLACE pairs (`worker::resolve_answer`, `src/worker.rs`); each SEARCH must match exactly once, any failing pair fails the whole answer with a repairable reason, and the edit is converted to the equivalent whole-file edit before `validate_plan`, so FILE policy, path, secret, NUL and size checks apply unchanged (64 KiB lint and `MAX_APPROVED_FILE` unchanged). Tests in `tests/worker.rs` (`edit_*`). Reference: `docs/reference.md#worker-answer-format`.
- **Security (2026-10-22/23)**: chat push remotes are pinned, repo config is allowlisted and push URLs parsed strictly (#308, #309); cargo credentials stay out of the chat sandbox (#310); `read_file` and `AGENTS.md` open without following symlinks and refuse removed files (#360); control and format characters are shown inline on headless stderr and edit paths (#313, #361); tokio 1.54.1 for RUSTSEC-2026-0386 (#401).
- **Chat git pointer verification (#359)**: chat git tools verify the workspace `.git` pointer (gitfile, `commondir`, alternates, links, FIFOs) before any chat git tool call. Since #622 the sandboxed `run_command` hides the workspace's root `.git` (an empty read-only directory, or `/dev/null` for a gitfile; a symlinked `.git` refuses the run) and binds no common git dir, so git history is not readable in the sandbox and git there fails.
- **Secret files (#312)**: `planning_context::secret()` is one case-insensitive list for chat tools, `@path` and planner context (`.npmrc`, `.netrc`, `.pgpass`, `id_*` keys, `.ssh/`/`.aws/`/`.kube/`/`.gnupg/`, `*.env`, `credentials*.json`, `*.jks`/`*.keystore`, `*.tfvars`, `secrets.y*ml`); git copy detection runs with `-l0` and refuses any listing git warns about. Reference: `docs/reference.md` Secret files.
- **Counts (2026-10-24, `8644478`)**: 1279 Rust tests plus 13 ignored live tests, and 136 Python tests. Counted with `cargo test --locked -- --list` (1292 `: test` lines across all targets; `-- --list --ignored` gives the 13 ignored) and `python3 -m unittest discover -s alfredo-tui/tests -p 'test_*.py'` (the gate's Python run; PTY smokes are separate scripts, not counted).
- **Package**: `python3 alfredo-tui/scripts/package_release.py --output NEWDIR` then
  `python3 alfredo-tui/tests/release_smoke.py NEWDIR/*.tar.gz`.
- **Docs map**: [root README](../../README.md) (users) ·
  [CONTRIBUTING](../../CONTRIBUTING.md) (developers) ·
  [alfredo-tui/README.md](../../alfredo-tui/README.md) (daily use, build, layout) ·
  [alfredo-tui/docs/reference.md](../../alfredo-tui/docs/reference.md) (detailed behavior).

## Launch acceptance ([launch-acceptance.md](launch-acceptance.md))

| Item | State |
| --- | --- |
| A1-A3 zero-ceremony start | Done (in-repo auto-open; `--select`; flags kept) |
| B1-B6 autopilot loop | Done; pause key is **F5** (spec said `p`), `/stop` cancels |
| C1-C4 dashboard UI | Shipped: side pane (missions, work tree), agent view, grouped F1 help, receipt IDs kept to F3/F4 ([tui-side-pane.md](tui-side-pane.md)); layout tests in `alfredo-tui/tests/side_pane.rs`, `dashboard.rs` |
| C5 input latency < 50 ms | Not re-measured since the side pane landed |
| D1-D4 connection/speed | Done (health header, preload + keep_alive, retry, restart recovery) |
| E1 fmt/clippy/test | Done 2026-09-28 (439 tests, 11 ignored live); rerun in CI on each push. On 2026-10-20 (`5f7912f`): 804 Rust tests (+13 ignored live) and 89 Python tests; on 2026-10-24 (`8644478`): 1279 Rust (+13 ignored) and 136 Python |
| E2 PTY smokes on release binary | Done 2026-09-28 (5 smokes on installed archive); the agent-view smoke was added since |
| E3 live 2-task goal, real model | Open: not verified |
| F1 README | Done (root README leads with TUI) |
| F2 CHANGELOG/LICENSE/notices/CI | Done locally; `main` is pushed, CI run result not recorded here |
| F3 archive + draft release | Done 2026-09-30: `release.yml` run 36746677600 built the archive, passed the installed smoke, created the draft; owner publishes |

## Open decisions for owner
- Publish the `v0.1.0` draft release after review.
- Rerun `alfredo-tui/recording/record.py` ([SOP](../SOP/recording.md)) and refresh the two screenshots when the UI changes. README recording `docs/assets/tui-recording.{gif,mp4,webm}` + poster: real run 2026-10-21 (25 s, 1280x720, 2 labelled model-wait cuts); replaced the 2026-09-29 `demo.gif`.

## Open follow-ups (2026-09-30)
- UI follow-ups from #99 (Manual tasks grouping, steered output, fences, agent
  drafts, adopt during integration, other-mission counts): resolved. `feat/ui-followups`
  merged as PR #105 (`f626169`, 2026-09-30); the branch no longer exists on the remote.
- Unexplained one-off instant chat failure after warm-up (2026-09-28): left open by
  owner decision (not reproduced).

## Features since 2026-10-18 (state at `5f7912f`, 2026-10-20)

- **Counts**: 804 Rust tests (`cargo test --locked -- --list` minus 13 ignored live tests) and 89 Python unittests
  (this change adds one: 90). Earlier "439 tests" figures are obsolete.
- **Run loop** (#182, `src/wake.rs`): the loop blocks on one wake channel instead of a 33 ms input poll; reply to
  screen about 2 ms (was about 31 ms). Wake passes are capped at a burst of 8 then one per 20 ms.
- **`--num-ctx N`** (#180, env `ALFREDO_NUM_CTX`, 2048-262144): sent as Ollama `num_ctx` on every request; over-window prompts are
  refused before sending; chat shows `ctx used/N`; `--doctor` prints `NOTE context:`.
- **`@path`** (#186, `src/chat_mentions.rs`): chat prompts attach committed HEAD content of mentioned files
  (8 files, 32 KiB per prompt); transcript shows what was typed.
- **`/clean`** (#185, `src/clean.rs`): lists and removes retained worktrees of finished runs only; evidence, candidate refs and
  branches stay. See [project_architecture.md](../System/project_architecture.md).
- **`--on-finish PROGRAM`** (#192, `src/on_finish.rs`, env `ALFREDO_ON_FINISH`): user-chosen hook run once when autopilot
  ends; 10 s limit, no shell, outside the sandbox; failure is a footer notice only.
- **Commit subjects** (#191): candidate commit subject is the task title (72 chars); body has task, run, files and check; the
  `alfredo/go-*` branch ends in a commit whose subject is the goal.
- **`/go` runs a saved plan** (#181): bare `/go` runs the open `/plan` draft or the mission's saved proposed tasks, with no second planner call.
- **Eval probes** (#190): `eval/run_eval.py --probes` (`eval/probes.py`) fills M8/M9/M10/M14; #189 records the binary path and cargo profile, warns on debug builds for M11/M16 and adds per-task M3–M6 secondaries.
- **Planner tokens** (#188): the plan receipt keeps prompt/completion tokens and model time; the `/go` finish notice sums
  tokens over planner, workers and repairs.
- **Other**: headless driver (#183, see above), file-too-large refusal (#184), resume after crash (#175), understanding-lock retry
  with backoff (#210).
- **Doc guard**: `tests/test_docs.py` fails when an `alfredo-tui/src/*.rs` file is not named in the `alfredo-tui/README.md` "Source layout" table.

## Security hardening (2026-10-19)

- Worker sandbox also unshares IPC, UTS and cgroup namespaces (`SANDBOX_ISOLATION_FLAGS`); eval grading runs `check.sh` under bwrap and needs bubblewrap (`--unsafe-unsandboxed-grading` opts out); host git is hardened against repo-local fsmonitor, hooks and filter drivers, and `/go` start reports uncommitted changes as unchecked when local filters or includes are configured.
- 2026-10-20 (#243, #244): host git ignores submodules and refuses gitlinks in the index, HEAD or the baseline commit before any check runs; compaction summaries are cut to fit `SUMMARY_MAX` and refused if they still do not fit; rustls-webpki and webpki-roots bumped for RUSTSEC-2026-0381/0382.
- 2026-10-27 (security round `claude/security-20261027-2154`): fixes #468, #436, #467, #470 and #471 (secret list, card and transcript invisible characters, partial-clone lazy fetch, `/go` start git deadline). #471 widens `planning_context::secret()` and the non-git `list_files` walk to workspace-relative paths.
- 2026-11-01 (#469, security round `claude/security-20261101-2154-2`): a sandboxed `run_command` masks every workspace file and directory the secret list matches (files bound over with `/dev/null`, directories with an empty read-only directory), so a rule-approved `cat README.md .env` no longer reads `.env`; nested `.git` is masked, the root `.git` (config, history) stays readable as a known limit, and `escalate: true` runs are unmasked. See `alfredo-tui/docs/reference.md`.
