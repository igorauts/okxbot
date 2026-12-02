# OKX Grid Bot v0.7.92 — Terminal observer lifecycle (LIVE maintenance)

Base: published v0.7.91, exact input ZIP SHA256 `d67eb0aca25633d6f1ceb04c76a6aca97d2a2a8ba2579d5cbd7c0c07c7844438`.

- Root cause: old PANIC cleanup enumerated only burst/execution and skipped combined. HARD/RETIRED was not handled by that hook.
- A confirmed terminal proof requires config/state identity, attested engine bytes, matching control/ACK/terminal snapshot. PANIC requires zero; HARD requires equal finite nonnegative remaining position (may be nonzero).
- Existing managed unit template and effective dependency identity must match. Only the exact terminal observer units are stopped/disabled. Unknown/custom units and drop-ins require operator review.
- Persistent systemd drop-in `99-terminal-disabled.conf` blocks start via `ConditionPathExists=!/dev/null`, as in the manually verified terminal cleanup on VPS.
- `ExecStopPost` disables autostart, reloads unit metadata and queues `stop --no-block`; it does not wait on a service ordered After the exiting parent. A log of request acceptance is not proof of stop completion. Stop postflight on isolated synthetic systemd services passed (see LIVE evidence below).
- Observer startup independently skips confirmed terminal instances before opening diagnostic files or a journal follower. Manager on/provision also rejects confirmed terminal instances. Reports and existing active observer diagnostics remain unchanged.
- Existing terminal observer guard is idempotent; no archive, state, database, trading policy, Reader, Funding, Telegram, engine dependency or restart-policy changes. Engine remains v0.7.91; only Manager/package identity advances.
- Rollout preflight selects installed combined rather than incorrectly demanding two separate legacy services; a present broken combined unit cannot fall back to legacy.
- Partial failure is reported as warning; no destructive automatic rollback and no service restart. A failed terminal proof never authorizes observer mutation.
- LIVE shared maintenance was installed after separate preflight and isolated systemd verification. No trading process was deliberately stopped to test terminal cleanup.

Historical v0.7.90 rollout tests explicitly select mocked engine-release mode so their original boot-barrier and Telegram-before-stop assertions still execute under a maintenance package. A separate test checks that the real maintenance identity forbids bot upgrade before mutation. No production guard was weakened.

Published engine history reference now freezes the exact v0.7.91 engine record from the verified input ZIP; all prior reference hashes and all engine manifest records are preserved. This closes the normal engine-to-maintenance history transition.

RC3: VPS systemd 259 preflight confirmed that empty ExecStop and ExecStopPost are omitted even with --all. Normalize only those two omitted properties after a successful query; keep all other requested properties mandatory, exact unit ownership and effective drop-in checks, and reject nonempty stop commands. Add real-parser/ownership regression tests using the observed response shape.

## LIVE evidence — 2026-12-01 UTC

- Installed RC3 SHA256 `2f0792fcc1b420372236743eb2cb40f7fda50c903871b7297f86e732ca78c924`. This release archive differs from RC3 only in README, changelog and these release notes.
- OFFLINE: RC2 1036 unittest regressions; RC3 30 lifecycle and 33 targeted manifest/maintenance/rollout checks. Full suite not rerun on RC3.
- VPS systemd 259.5 preflight: all 9 active instances compatible, 11 existing terminal guards verified. Isolated synthetic natural-exit probe: hook 0.426 s, nonblocking stop, blocked restart, cleanup PASS; no trading service restart.
- LIVE 23:51 UTC: native shared installer 74 files, 8 changed, 0 retired; source/dependency attestation PASS; all 9 engine attestations, heartbeat and fresh R6 checks PASS; 20 protected service identities and restart policies unchanged; 11 terminal guards unchanged. Engine remains 0.7.91 (eight running 0.7.90, one running 0.7.91). No archive writes or OKX API calls by installer.
- Running observers load the new startup check at their next normal launch; new cleanup hook is read at terminal exit. Actual terminal completion of a live trading bot under this release has not been deliberately exercised.
