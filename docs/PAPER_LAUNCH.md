# Paper session launch: Friday 30 October 2026

This is a paper desk, with Rs 200,000 configured capital. Returns and model availability are not guaranteed. No preflight check places orders. Run commands from `C:\Trading\NIFTY_v1` in PowerShell, using the workspace virtualenv.

0. Before the session, pull `main` and in your `config/settings.yaml` (a copy of the example) set `feed.stale_after_s.vix: 30`. India VIX is disseminated in steps of about 15 s, so at 10 the vol analyst sees VOL flip to STALE between updates. Entries no longer depend on it either way.
1. On the morning of the session, obtain a fresh Upstox daily access token through the normal login flow and set `UPSTOX_ACCESS_TOKEN` securely. An existing process environment variable overrides `.env`; do not print the token. Review `config/events.yaml` for relevant scheduled events before trading.
2. Around 08:45 IST, generate the day plan: `.venv\Scripts\python.exe -m scripts.morning_brief`. Confirm today's `data/briefs/2026-10-30.plan.json` exists. The brief uses the configured Claude backend and model; quota must be available. If it fails, investigate rather than assume a plan was generated.
3. Run `.venv\Scripts\python.exe -m scripts.preflight --date 2026-10-30`. This is offline and checks local configuration, dependencies, credentials' presence and persisted positions. It cannot validate a token or model quota. Review warnings, especially the day plan and events calendar. Resolve prior-day open paper positions before starting; do not discard state blindly.
4. Optionally run `.venv\Scripts\python.exe -m scripts.preflight --smoke` on the session day. This makes a read-only Upstox LTP request and a paid analyst model request; failures give a nonzero exit. Add `--trader-smoke` to make a separate paid call to the configured noninteractive head trader. With interactive mode this flag skips the handoff and reports that the session and quota remain unverified; check them in Claude Code. For a market-data rehearsal, `python -m scripts.check_paper` using the same venv tests the feed and writes readiness files.
5. Start `.\scripts\start_paper.ps1` in a dedicated PowerShell window. Add `-Smoke` for the Upstox and analyst checks, and `-TraderSmoke` for the configured noninteractive trader check before startup. The runner stays in the foreground and writes a timestamped log under `data/logs`. The launcher uses the configured trader backend and never changes it.
6. With `DESK_TRADER_BACKEND=interactive`, open Claude Code in this folder and run `/loop 1m /desk-round`. Install the command once with `.venv\Scripts\python.exe -m scripts.install_claude_commands` if needed. Keep the session available and watch for requests and missed deadlines. Opus quota was reported exhausted and a simple headless smoke failed; verify actual availability before relying on this session. Do not silently change models or assume that an offline pass establishes availability.
7. Monitor the runner and `.venv\Scripts\python.exe -m scripts.trader status`. Entries close at the configured cutoff (normally 14:30, 13:30 on expiry day); the configured force-flat time is 15:15 IST. Verify positions are flat and the desk exits; stop the Claude loop afterward. Investigate any feed, model, or flattening failure promptly.

During the session follow `CLAUDE.md`: do not edit code, configuration or secrets, restart the desk, or place live orders. The launcher does not certify that the market is open, data is fresh, quota is available, or positions have actually flattened.

## Readiness evidence, 29 October

- Live websocket rehearsal: 3,589 ticks, all 178 subscriptions received, all 50 constituents present; the bar, feature and regime pipeline produced healthy PX/OC/VOL/BR sections at 15:07 IST. This is evidence from that observation window, not a guarantee for tomorrow.
- Integrated suite: 245 tests passed, including idea invalidation during a decision, frozen fill prices, repriced loss limits, quote outages, failed specialist refreshes and strategist heartbeat.
- Real DeepSeek historical rehearsal is separate from the production board: `data/readiness/mesh-74125392fa`. It exercises specialist reads, strategist proposals and lead discussion on the saved market packet. It does not execute trades or test Opus.
- Current head trader is interactive. Opus access/quota, tomorrow's token and day plan remain morning checks. No automatic launch or unattended supervision has been scheduled.

Risk settings remain Rs 200,000 capital, Rs 10,000 realised profit target, Rs 20,000 daily stop and Rs 10,000 per-trade maximum loss. Profit target stops new entries; it does not compel trades. Paper margin uses a maximum-loss proxy and fills do not simulate depth or partial execution.

If a forced exit lacks usable quotes, it remains unresolved and visible rather than booking an invented fill. The next session refuses unresolved prior-day positions; investigate and reconcile them before resuming.
