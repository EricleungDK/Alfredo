### Fixed

- A rejected plan now says which task and acceptance criterion failed and why (too many
  criteria, blank, over 1024 bytes with its length, or a duplicate of an earlier one)
  instead of one generic message, so a planner retry can fix the line at fault.
