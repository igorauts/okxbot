# OKX Grid Bot v0.7.91 — Single-character ticker support

Fix a pre-existing minimum-length mismatch: allow one-character base symbols in contract validation, observer provisioning, historical report headers and Telegram compact status. Existing upper bounds and all other market validation, including PRE-MARKET confirmation, remain unchanged.

- Engine main source unchanged; only contract validation and version metadata differ among the engine dependencies. All 40 prior engine records preserved.
- Reader, Funding, strategy, quotas, retries and financial calculations unchanged.
- OFFLINE: 1012 tests passed; independent review passed 112/112 individual test files and mocked first-start audit and startup cases.
- LIVE, 2026-11-28 UTC: Manager/shared and Telegram updated without restarting existing trading engines or Reader. O-USDT-SWAP created on 0.7.91; real BUY/TP execution observed, with 28 closed grids at the final attestation. Mixed fleet: eight 0.7.90 engines and one 0.7.91 engine, all nine source and post-start financial snapshots verified. The latest O HOT_GAP was still pending at that observation; a valid earlier post-start snapshot existed.
- Reader retains the verified external boot barrier. Existing 0.7.90 instances need not be restarted for this fix.
