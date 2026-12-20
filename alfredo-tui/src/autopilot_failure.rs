use super::{clean, Autopilot, Family, Phase, Saved, Settled};
use crate::{
    task_control::TaskControl,
    tasks::{Snapshot, Task, TaskStatus},
};

/// Planner, worker and repair usage of this run's own tasks: the saved plan's
/// receipt plus the model metrics in each task run's evidence. Anything the
/// server did not report adds nothing.
pub(super) fn run_usage(
    tasks: &TaskControl,
    snapshot: &Snapshot,
    saved: &Saved,
) -> crate::metrics::Usage {
    let mut total = crate::metrics::Usage::default();
    let plan = saved.save_request.as_ref().and_then(|request| {
        snapshot
            .receipts
            .iter()
            .find(|receipt| &receipt.request.correlation == request)
    });
    if let Some(crate::tasks::Action::Plan { plan }) = plan.map(|receipt| &receipt.request.action) {
        if let Some(usage) = &plan.usage {
            total.add(usage);
        }
    }
    let Some(first) = saved.first else {
        return total;
    };
    let roots = saved.roots();
    for task in snapshot.tasks.iter().filter(|task| task.id >= first) {
        let in_run = snapshot
            .repair_root(task.id)
            .is_some_and(|root| roots.contains(&root));
        if !in_run || task.run.is_none() {
            continue;
        }
        let usage = tasks
            .store()
            .evidence(task.id)
            .ok()
            .and_then(|text| serde_json::from_str::<crate::worker::Evidence>(&text).ok())
            .and_then(|evidence| evidence.model_metrics)
            .and_then(|metrics| crate::metrics::Usage::from_metrics(&metrics));
        if let Some(usage) = usage {
            total.add(&usage);
        }
    }
    total
}

/// Root cause when the head failed because the sandbox could not start. The
/// run's evidence carries the typed `failure_code`; repairing cannot fix it.
pub fn sandbox_failure(tasks: &TaskControl, head: &Task) -> Option<String> {
    if head.status != TaskStatus::Failed {
        return None;
    }
    let evidence = tasks.store().evidence(head.id).ok()?;
    let evidence = serde_json::from_str::<crate::worker::Evidence>(&evidence).ok()?;
    (evidence.failure_code.as_deref() == Some(crate::execution::SANDBOX_UNAVAILABLE))
        .then(|| clean(&evidence.detail, 300))
}

/// Failure text when the head's approved files exceed the worker's bounds. The
/// run's evidence carries the typed `failure_code`; repairing cannot fix it.
pub fn too_large_failure(tasks: &TaskControl, head: &Task) -> Option<String> {
    if head.status != TaskStatus::Failed {
        return None;
    }
    let evidence = tasks.store().evidence(head.id).ok()?;
    let evidence = serde_json::from_str::<crate::worker::Evidence>(&evidence).ok()?;
    (evidence.failure_code.as_deref() == Some(crate::worker::FILE_TOO_LARGE))
        .then(|| clean(&evidence.detail, 300))
}

/// Failure text when the head's model request never reached the server. The run's
/// evidence carries the typed `failure_code`; repairing the code cannot fix it.
pub fn unreachable_failure(tasks: &TaskControl, head: &Task) -> Option<String> {
    if head.status != TaskStatus::Failed {
        return None;
    }
    let evidence = tasks.store().evidence(head.id).ok()?;
    let evidence = serde_json::from_str::<crate::worker::Evidence>(&evidence).ok()?;
    (evidence.failure_code.as_deref() == Some(crate::worker::MODEL_UNREACHABLE))
        .then(|| clean(&evidence.detail, 300))
}

/// Failure text when the head's worker prompt was larger than `--num-ctx`. The run's
/// evidence carries the typed `failure_code`; repairing only enlarges the prompt.
pub fn context_failure(tasks: &TaskControl, head: &Task) -> Option<String> {
    if head.status != TaskStatus::Failed {
        return None;
    }
    let evidence = tasks.store().evidence(head.id).ok()?;
    let evidence = serde_json::from_str::<crate::worker::Evidence>(&evidence).ok()?;
    (evidence.failure_code.as_deref() == Some(crate::worker::CONTEXT_TOO_SMALL))
        .then(|| clean(&evidence.detail, 300))
}

/// What the owner fixes before retrying re-entrant stop `id` (issues #706, #722): the
/// `--num-ctx` for a context stop, otherwise the model server.
pub fn reentry_fix(tasks: &TaskControl, id: u64) -> &'static str {
    let context = tasks
        .snapshot
        .as_ref()
        .and_then(|snapshot| snapshot.tasks.iter().find(|task| task.id == id))
        .is_some_and(|head| context_failure(tasks, head).is_some());
    if context {
        "raise --num-ctx"
    } else {
        "start the model server"
    }
}

/// The `/resume` refusal for a re-entrant stop of task `id` (#722): the cause's fix, then
/// the `/repair` that retries it.
pub fn reentry_resume_refusal(tasks: &TaskControl, id: u64) -> String {
    format!(
        "Autopilot already finished; {}, then /repair {id} retry, or /go GOAL starts a new loop",
        reentry_fix(tasks, id)
    )
}

pub const INTERRUPTED: &str = "run interrupted";

/// Why an interrupted run cannot be recovered automatically.
pub fn interrupted_reason(tasks: &TaskControl, head: u64) -> String {
    match tasks.run_observations.get(&head) {
        Some(text) if text.contains("another process") => {
            format!("{INTERRUPTED}: its worker is still active in another Alfredo process")
        }
        Some(text) => format!(
            "{INTERRUPTED}: it cannot be recovered safely ({})",
            clean(text, 200)
        ),
        None => format!("{INTERRUPTED}: its worker state is unknown"),
    }
}

pub fn held_or_done(family: &Family, tasks: &TaskControl) -> bool {
    matches!(family.settled, Settled::Success(_)) || tasks.owner.held().contains(&family.root)
}

pub const BUDGET_EXHAUSTED: &str = "repair budget exhausted";

/// One line of a recorded failure for the summary, shortened on a character
/// boundary. A failed check keeps its `Check failed (exit N): stderr:` head and
/// ends with the output's key error line (as `worker::failing_lines` picks it,
/// else the last output line); the head is cut first so the error stays visible.
pub fn last_failure_line(detail: &str) -> String {
    const LIMIT: usize = 160;
    const KEY_LIMIT: usize = 120;
    let first = detail
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .unwrap_or("no detail recorded");
    let first = clean(first, 1780);
    if let Some((head, key)) = check_head_and_key(&first) {
        let key = shorten(&clean(&key, 400), KEY_LIMIT);
        let room = LIMIT.saturating_sub(key.chars().count() + 1);
        return format!("{} {key}", shorten(head.trim_end(), room));
    }
    shorten(&first, LIMIT)
}

/// A failed check's cause for a chat row or the footer (issue #658): its head without the
/// `stderr:`/`stdout:` label, then the output's key error line, within `cells` terminal cells.
/// The head is cut first so the key line stays. `None` when `detail` is not a check failure
/// with output. `detail` should already be one visible line.
#[must_use]
pub fn check_cause(detail: &str, cells: usize) -> Option<String> {
    use unicode_width::UnicodeWidthStr;
    let (head, key) = check_head_and_key(detail)?;
    let head = head.trim_end();
    let head = ["stderr:", "stdout:"]
        .iter()
        .find_map(|label| head.strip_suffix(label))
        .unwrap_or(head);
    let head = head.trim_end().trim_end_matches(['·', ':']).trim_end();
    let key = crate::dashboard::truncate(key.trim(), cells);
    let room = cells.saturating_sub(key.width() + 2);
    let head = if head.width() <= room {
        head.to_owned()
    } else if room >= 8 {
        crate::dashboard::truncate(head, room)
    } else {
        return Some(key);
    };
    Some(format!("{head}: {key}"))
}

/// The summary line of an autopilot repair's title (`Repair #N: autopilot: <failure>`), as
/// `Last failure` shows it, so a title cut for width keeps the check's key error line.
pub fn title_failure_line(title: &str) -> Option<String> {
    let (_, detail) = title.split_once(": autopilot: ")?;
    Some(last_failure_line(detail))
}

/// Split a `Check ...: <label>: a | b | c` summary into its head and the most
/// specific output line.
fn check_head_and_key(summary: &str) -> Option<(&str, String)> {
    let check = summary.find("Check ")?;
    let end = [": stderr: ", ": stdout: ", " · stderr: ", " · stdout: "]
        .iter()
        .filter_map(|label| {
            summary[check..]
                .find(label)
                .map(|at| (at, check + at + label.len()))
        })
        .min()?
        .1;
    let (head, body) = summary.split_at(end);
    let output = body
        .trim_start_matches('…')
        .split(" | ")
        .collect::<Vec<_>>()
        .join("\n");
    let picked = crate::worker::failing_lines(&output);
    let last = |text: &str, skip_note: bool| {
        text.lines()
            .rev()
            .map(str::trim)
            .find(|line| {
                !(line.is_empty() || skip_note && line.ends_with("more failing lines omitted)"))
            })
            .map(str::to_string)
    };
    let key = last(&picked, true).or_else(|| last(&output, false))?;
    Some((head, key))
}

fn shorten(line: &str, limit: usize) -> String {
    if line.chars().count() > limit {
        let cut: String = line.chars().take(limit.saturating_sub(1)).collect();
        format!("{cut}…")
    } else {
        line.to_string()
    }
}

/// Repair reason detail: a failed check's bounded output tail from verified
/// evidence (naming a no-progress attempt), else the recorded run detail. Never empty.
pub fn failure_detail(tasks: &TaskControl, head: &Task) -> String {
    let failure = tasks
        .store()
        .evidence(head.id)
        .ok()
        .and_then(|raw| serde_json::from_str::<crate::worker::Evidence>(&raw).ok())
        .and_then(|evidence| crate::worker::check_failure(&evidence, 1780));
    if let Some(failure) = failure {
        return failure;
    }
    head.run
        .as_ref()
        .map(|run| clean(&run.detail, 1780))
        .filter(|detail| !detail.trim_end_matches(':').trim().is_empty())
        .unwrap_or_else(|| "worker failed; no detail recorded".into())
}

/// Repairs in a row that returned the attempt before them unchanged
/// (`worker::NO_CHANGE`) after which autopilot stops repairing the task (#797): the
/// next attempt would very likely be identical again, whatever budget is left.
pub const NO_CHANGE_LIMIT: usize = 2;

pub const CHECK_MAY_BE_WRONG: &str = "the check may be wrong";

/// The stuck reason of a no-change stop; its count is `NO_CHANGE_LIMIT`.
pub const NO_CHANGE_STOP: &str = "failed; 2 repairs returned no change; the check may be wrong";

/// Whether the failed `head` and the attempts before it, the last `NO_CHANGE_LIMIT` in a
/// row, each ended "No change from previous attempt" (then the family stops with
/// `NO_CHANGE_STOP`). A changed attempt in between resets the count. Reads only the
/// snapshot's run details, never evidence files.
pub(super) fn no_change_stop(snapshot: &Snapshot, head: &Task) -> bool {
    let mut task = Some(head);
    for _ in 0..NO_CHANGE_LIMIT {
        let attempt = task.filter(|task| {
            task.status == TaskStatus::Failed
                && task.repair_of.is_some()
                && task
                    .run
                    .as_ref()
                    .is_some_and(|run| run.detail.starts_with(crate::worker::NO_CHANGE))
        });
        let Some(attempt) = attempt else {
            return false;
        };
        task = attempt
            .repair_of
            .and_then(|parent| snapshot.tasks.iter().find(|t| t.id == parent));
    }
    true
}

/// Whether a stuck family's reason is a repair stop the owner's `/repair` retries: a
/// spent budget, or two no-change repairs (#797), which `--resume` and the report treat
/// the same way.
pub(super) fn repairable_stop(reason: &str) -> bool {
    reason.contains(BUDGET_EXHAUSTED) || reason.contains(CHECK_MAY_BE_WRONG)
}

/// The `Next:` advice of a stuck family's report row: a spent budget suggests a larger
/// model or more repairs; a no-change stop (#797) points at the check first.
pub(super) fn stuck_next(detail: &str, head: u64) -> String {
    if detail.contains(CHECK_MAY_BE_WRONG) {
        format!("Check that the task's check is right, then /repair {head} <hint>, or try a larger model")
    } else {
        format!("Try a larger model, /repair {head} <hint>, or raise --max-repairs")
    }
}

/// Record a rejected planning attempt (#798): its error, and the planner's metrics for
/// it when the server reported any (autopilot clears them before each attempt).
pub(super) fn record_plan_attempt(
    saved: &mut Saved,
    error: &str,
    metrics: Option<&crate::metrics::Metrics>,
) {
    saved.plan_errors.push(error.to_owned());
    saved.plan_metrics.extend(metrics.cloned());
}

/// Longest planning error, check argument or failing line kept for headless `failed[]`.
const DETAIL_LIMIT: usize = 1024;
/// Most check arguments kept for headless `failed[]`.
const CHECK_ARGS_LIMIT: usize = 64;

/// What a run that failed while planning keeps for diagnosis (#798).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PlanningFailure {
    /// Every planning attempt's error, in order, each bounded.
    pub errors: Vec<String>,
    /// The planner's usage summed over the attempts; `None` when the server reported none.
    pub usage: Option<crate::metrics::Usage>,
}

impl Autopilot {
    /// The planning errors and planner usage of a run that failed before any plan was
    /// saved; `None` for any other run, or when no attempt recorded an error.
    #[must_use]
    pub fn planning_failure(&self) -> Option<PlanningFailure> {
        let saved = self
            .saved
            .as_ref()
            .filter(|saved| saved.phase == Phase::Failed && saved.first.is_none())?;
        let errors: Vec<String> = saved
            .plan_error
            .iter()
            .chain(&saved.plan_errors)
            .map(|error| clean(error, DETAIL_LIMIT))
            .collect();
        if errors.is_empty() {
            return None;
        }
        let usage = saved
            .plan_metrics
            .iter()
            .filter_map(crate::metrics::Usage::from_metrics)
            .reduce(|mut total, usage| {
                total.add(&usage);
                total
            });
        Some(PlanningFailure { errors, usage })
    }
}

/// The failed head attempt `head`'s check argv and its failing check lines (as
/// `worker::failing_lines` picks them from the check's output), each bounded, for a
/// stuck task's headless `failed[]` entry (#798). Both are `None` unless `head` failed.
/// The argv is then `None` only without a policy (it is the configured check, so it is
/// kept even when the check never ran); the lines are `None` with no check run, a
/// passing check, or no line picked.
#[must_use]
pub fn head_check_detail(
    tasks: &TaskControl,
    head: u64,
) -> (Option<Vec<String>>, Option<Vec<String>>) {
    let Some(task) = tasks
        .snapshot
        .as_ref()
        .and_then(|snapshot| snapshot.tasks.iter().find(|task| task.id == head))
        .filter(|task| task.status == TaskStatus::Failed)
    else {
        return (None, None);
    };
    let check = task.policy.as_ref().map(|policy| {
        policy
            .check
            .iter()
            .take(CHECK_ARGS_LIMIT)
            .map(|arg| clean(arg, DETAIL_LIMIT))
            .collect()
    });
    let lines = tasks
        .store()
        .evidence(head)
        .ok()
        .and_then(|raw| serde_json::from_str::<crate::worker::Evidence>(&raw).ok())
        .and_then(|evidence| evidence.check)
        .filter(|receipt| !crate::worker::check_passed(receipt))
        .and_then(|receipt| crate::worker::output_tail(&receipt))
        .map(|(_, tail)| crate::worker::failing_lines(&tail))
        .map(|picked| {
            picked
                .lines()
                .filter(|line| !line.trim().is_empty())
                .map(|line| clean(line, DETAIL_LIMIT))
                .collect::<Vec<_>>()
        })
        .filter(|lines| !lines.is_empty());
    (check, lines)
}
