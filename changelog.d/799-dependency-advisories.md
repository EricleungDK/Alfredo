### Security

- `serde_json` 1.0.157 (RUSTSEC-2026-0649, RUSTSEC-2026-0650, RUSTSEC-2026-0659) and `url`
  2.5.9 (RUSTSEC-2026-0592); yanked `serde` 1.0.229 and `pin-project-lite` 0.2.17 replaced
  with 1.0.230 and 0.2.19. Lockfile only, so `cargo audit --deny warnings` passes again.
