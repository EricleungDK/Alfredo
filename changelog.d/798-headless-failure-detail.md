### Added

- Headless `--go` keeps what is needed to diagnose a failure after the state directory is
  gone. A stuck task's `failed[]` entry adds `check` (the failed attempt's check argv) and
  `failing_lines` (its failing check lines); the planning-failure entry adds
  `planning_errors` (every planning attempt's error, in order) and `planner_usage` (the
  planner's token usage over those attempts). Existing fields are unchanged and a field
  with no recorded data is left out.
