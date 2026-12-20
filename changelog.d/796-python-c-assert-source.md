### Fixed

- A repair after a `python3 -c` check failed with a bare `AssertionError` now shows the
  check's assert statements from the failing line in "What is still failing", instead of
  only `AssertionError`, on Python versions that print no source line for `-c` code.
