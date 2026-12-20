### Changed

- Autopilot stops repairing a task after two repairs in a row return the previous attempt
  unchanged, even with repair budget left, instead of spending the rest on identical
  attempts. The task fails with `failed; 2 repairs returned no change; the check may be
  wrong` (TUI summary and headless `failed[].reason`), keeps its `Last failure:` line, and
  `/repair ID <hint>` or `/resume` work as after a spent budget.
