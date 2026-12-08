# agent-status-tui

One compact, read-only terminal dashboard for the coding agents installed on
this machine. It replaces the separate per-agent status panes with a single
table: automatic detection, one row per agent, ordered by recent activity.

![agent-status-tui dashboard](docs/agent-status-tui.png)

Standard library only. The only network calls are the Z.ai adapter's
bounded, throttled monitoring requests (see Providers). `~/.codex/auth.json`
and `~/.claude/.credentials.json` are never opened (the Codex adapter only tests
whether `auth.json` exists, see below); the Z.ai API key is read
from the GNOME keyring only at request time and is never logged, cached,
written to disk, or displayed.

## Usage

```
./agent-status-tui            # interactive, refreshes every 60s
./agent-status-tui --once     # render once and exit (scripting / embedding)
./agent-status-tui --interval 30
```

`Ctrl-C` quits interactive mode.

## What each column means

- **agent** — detected provider. Only agents with real local usage evidence
  are shown, newest activity first. Never ordered by token totals (they are not
  comparable across providers).
- **5h / week** — percent used, a compact bar, and a required `│` marker at the
  elapsed-time position inside the window, so usage-vs-time is visible at a
  glance. The bar colours by remaining capacity; the reset text colours by
  whether usage is ahead of elapsed time. A provider that does not expose a
  window shows an honest `--`, never a fabricated `0%`.
- **reset** — compact time until that window resets (`29m`, `3h12m`, `1d10h`,
  `now`). `ready` means the window is at exactly 0% with no reset yet;
  `unknown` means usage is known but no reset time is. A window at exactly 0%
  whose reset is still a full nominal duration away has not started — some
  providers publish a rolling placeholder reset for an untouched allowance —
  so it shows the nominal duration (`5h00m`) with no elapsed marker until the
  first use, after which the real countdown and marker take over.
- **data** — per-agent freshness. `LIVE` after a genuine live read (Codex
  rate limits, or a Z.ai quota request less than a minute old). Otherwise
  the age of that agent's cached source snapshot (`16s`, `3m`, `2h 5m`).
  An orange age means the provider is currently failing and the last good
  values are shown (stale); `ERR` means there are no values at all. There is
  no global snapshot age.

Every agent is exactly one row in the same shape (5h, reset, week, reset,
data); there is no extra line under a row.

The footer is one line — the local system date/time (minute precision) then
`· (<interval>) refresh in <countdown>s` — so a screenshot of the pane is
self-dating. In the full-width table its left edge is fixed at the 5h-meter
column, so a shorter countdown only trims the right-hand end. On narrow
terminals it is centred and degrades — date/time dropped first, then the
parenthesised interval; the line never wraps and the table geometry is never
disturbed.

## Providers

| provider | capacity source | live? | activity signal |
|---|---|---|---|
| **Codex** | `codex app-server --stdio` rate limits, else the newest local session rollout's last `token_count` | yes | session rollout mtimes + `~/.codex/history.jsonl` + `state_5.sqlite` `threads.updated_at` |
| **Claude** | Omarchy `agent-usage/claude-limits.json`, else `~/.claude.json` `cachedUsageUtilization` | no | newest `~/.claude/projects/**` transcript mtime + `~/.claude/history.jsonl` |
| **Z.ai** | `GET https://api.z.ai/api/monitor/usage/quota/limit` (5h + weekly windows), key from the GNOME keyring | yes, at most every 5 min | none (no local evidence; the row sorts after the others) |
| **Ergo** | `~/.local/state/ergo-gebruik.jsonl` (one line per poortwachter review and per `opencode-ergo` call): spend against a budget | yes, every refresh | the newest line's time |

Claude's snapshot can be older than a reset: a window whose reset has passed
since then counts as reset, 0 % used. The 5-hour one is then `ready` (it
starts again at the next use); the weekly one moves on by whole weeks. Before
2026-12-08 such a window was dropped, and the poortwachter read "cijfers
onbekend" right after every 5-hour reset and skipped its assessor.

### Ergo (Amazon Ergo on Bedrock)

Ergo is pay per token and has no quota surface, so its row is a spending
meter. Each usage line carries `invoer` (input tokens, cached included),
`cache` (cached input), `uitvoer` (output, reasoning included) and `tijd`.
Cost: $1 per million uncached input, $0.03 per million cached input, $1.25
per million input written to the cache (`cache_schrijf`), $3 per million
output. The budgets are fixed and indicative (`[budget]` of the
poortwachter's `config.toml`): `ergo_vijf_uur_usd` ($0.35) per 5-hour window
and `ergo_week_usd` ($4.60) per week. The windows work like the other
agents': the **5h** window starts at the first use after the previous one
ended and lasts 5 hours (0% while none runs); the **week** is the calendar
week from Monday 00:00. So the white elapsed marker shows the elapsed share
of each window. The reset column shows the money instead of the countdown:
5h in whole cents spent/budget (`4/35`), the week in cents (`33/460`) or,
when that does not fit the column, in dollars with one decimal (`0,3/4,6`).
Nothing is cut: the reset column widens for a label that does not fit (the
meters give way); a share above 100% is shown as it is. The data column is
`LIVE` (the file is read on
every refresh). No network access.

### Reviewer order

A superscript in the last cell of the agent column (`¹` … `⁵`) shows the
poortwachter's reviewer order: Ergo ¹ → Claude API ² → Codex ³ → Z.ai ⁴ →
Claude ⁵ (Max, through `claude -p`, the last reserve). It is read from
`~/.config/poortwachter/config.toml` (`[ergo] aan`, default off;
`[claude_api] aan`, default off; `[zai] aan`, default off, and Z.ai has no
number while off; `[claude] reserve`, default on).

Claude API (the Messages API on the Max plan's monthly API credit) has no row
of its own (rank ² is not shown); its spend is on the title line (below). Its budget is
watched from `~/.local/state/claude-api-gebruik.jsonl` (written by the
poortwachter, one line per review with its `kosten_usd`): `--keuze` gives its
dollars of the current credit cycle (from the 30th, 00:00 local time) and of
the day as `cyclus_usd` and `dag_usd`.
Since 2026-12-03 the poortwachter takes, per review, the
first reviewer that is switched on, available and within budget, so the marks
follow that rule exactly: the reviewer that would review now is bold yellow; a
skipped one is dim — switched off, not available (no row or `ERR`), or out of
budget; reviewers after the active one are muted.

The budget rule lives in `agentstatus/budget.py` (thresholds in `[budget]` of
the poortwachter's config): figures known and at most 15 minutes old; 5-hour
use below 85%; weekly use at most the elapsed share of the week plus 10
points; Z.ai also at most 70% of its week (the rest is for Hermes). Ergo is
judged only by its own dollars from `ergo-gebruik.jsonl`: its 5h window below
100% of its 5h budget (`ergo_vijf_uur_usd`, `ergo_vijf_uur_max`: its own budget, not a provider's
hard limit, so not the 85% of the others), below $2 in the calendar day and
below $20 in the calendar month (`ergo_dag_usd`, `ergo_maand_usd`); its week
bar is information only. Claude API likewise only by its own dollars: below
$90 in the credit cycle and below $5 in the calendar day
(`claude_api_maand_usd`, `claude_api_dag_usd`). `agent-status-tui --keuze` prints the same as
JSON for the poortwachter, which calls it at the start of every review.

The order has two modes, `[keuze] volgorde_modus` in the poortwachter's
config: `"vast"` (default, the order above) or `"rotatie"`: Ergo first, then
Claude API, Codex and Z.ai by who has gone longest without a review (from the
`keuze.door` of each line of `uitslagen.jsonl`; never counts as longest, a tie
keeps the fixed order), Claude last. `rotatie_tot = "YYYY-MM-DD"` ends the
rotation after that local date. `--keuze` adds `modus`, `rotatie_tot`,
`volgorde`, `volgende` (who would review now) and `laatste_review`; the
superscripts follow the order in force.

Who reviewed last and why (`15:12 Codex – Ergo 5u-budget op`) is shown muted
after the title, from the last line of the poortwachter's
`~/.local/state/poortwachter/codex-claude/uitslagen.jsonl`; the 62x7 pane has
no spare line, so the text is cut at the width.

The same line ends, right-aligned, with the Claude API spend of the current
credit cycle against its budget in whole dollars, `API $12/90`: green, orange
from 80 % of the cycle budget, red when the day budget is spent today or the
cycle budget is spent. Budgets: `claude_api_maand_usd` and `claude_api_dag_usd`
in the `[budget]` section of the poortwachter's `config.toml` (defaults 90 and
5). Without a readable log it shows a grey `API ?`. The API part is never cut:
the title and the review text give way, cut with `…`, keeping at least two
free columns before it.

### Codex on a device where it was never used

The 5h and week limits belong to the account, not the machine. A device where
Codex is signed in (`~/.codex/auth.json` exists; the file is never opened) but
has no sessions yet still shows the Codex row, read live from `codex
app-server` (laptop2).

### Z.ai (GLM Coding Plan)

The endpoint is the one Z.ai's own coding-plan usage plugin calls. It is not
part of Z.ai's documented API and may change without notice.

- **Key.** `secret-tool lookup service z-ai key api`, run at the moment of
  each fetch (the key travels on that process's stdout, never in any argv),
  put only in the `Authorization` header (the raw key; `Bearer` is rejected),
  and dropped immediately. Redirects are never followed, so the header can
  never travel to another host. Error texts are fixed strings plus at most an
  HTTP status or a short sanitised server message. Z.ai has no read-only or
  scoped keys, so this is the normal API key.
- **No key on this device** (laptop2: the key is only on laptop1) is not a
  failure: the row shows a dim `geen sleutel` in the 5h column and `--` as
  data (availability `no-key`), instead of `ERR`; as a reviewer it counts as
  skipped ("geen sleutel"). Other errors still show `ERR`.
- **Windows.** The quota entry with `number` 5 (unit hours) is the 5h
  window, the other one (one week) the weekly window, each with its own
  `percentage` and `nextResetTime`. Responses have used both `TOKENS_LIMIT`
  and `CREDIT_LIMIT` as the entry type; both are read. When `percentage` is
  missing it is derived from `currentValue`/`usage`; when neither exists the
  window stays `--`. Other entries (`TIME_LIMIT`/`MCP_LIMIT`, the monthly MCP
  quota) are ignored. There is no balance, cost or invoice endpoint.
- **No usage totals.** Z.ai's `model-usage` endpoint (requests and tokens for
  a time range) is not read: no other agent has a comparable figure, and the
  quota is already in the row. That also saves two requests per fetch.
- **Polling.** At most one fetch (one `GET`) per 5 minutes,
  independent of the 60s dashboard refresh; after HTTP 429 the next try waits
  10 minutes. Z.ai documents no rate limit for these endpoints. They are
  monitoring calls, not model calls; Z.ai does not state whether they count
  against the coding quota (they are not expected to).
- **Errors.** No key in the keyring, HTTP errors, an unreachable API, or a
  `success: false` envelope (e.g. code 1001: authentication failed or no
  active plan) are shown like for the other agents, in the data cell: the
  last good values stay visible, marked stale (orange age); a window whose
  reset has passed meanwhile turns `--`. With no good values at all the row
  shows `--` and `ERR`. The error text itself (a fixed, key-free string) is
  kept in the row's `detail` and not drawn.
- `AGENT_STATUS_ZAI=0` switches the row and its network calls off.

## Keepalive

A standalone, self-contained component (`agentstatus/keepalive/`, no
dependency on the rest of this project) that pings Claude, Codex and Z.ai
just often enough that a long-idle session doesn't lapse — and no more than
that.

**Fixed wall-clock cycles, not a floating timer.** Every cycle runs at
`:00` and `:30`, visiting agents in a fixed order (`claude`, `codex`, `zai`),
each agent's slot a minimum of 5 seconds after the previous one
(never more than one provider process at a time; readable, human-scannable
history). Sequential execution means a slot that legitimately takes longer
than 5 seconds — a real ping, or a slower provider-observation call —
pushes the next agent's slot later too; the offset is a floor, not a
millisecond guarantee. A cycle that runs long never drifts the next one —
every cycle's boundary is recomputed fresh from the wall clock, never added
to the previous one. (An earlier design
used a floating ~3001-second-since-last-activity interval per agent instead;
it is documented only as a historical constant now — see STATUS.md.)

**Activity-aware: a slot is not automatically a ping.** At its own slot,
each agent independently checks its own real activity (never another
agent's): if it was active in the last 30 minutes (1800 seconds, inclusive),
that slot
**skips** the ping entirely — no model turn, no cost. Otherwise it pings.
This is the whole point: minimise token spend while still guaranteeing a
ping within about 30 minutes of genuine idleness, per agent, independently.

**Z.ai.** Z.ai has no CLI session files, so its slot asks Z.ai's quota
endpoint instead: while a 5-hour window is running (whoever started it), the
slot skips; when none is, it pings — at most one ping per 5-hour window. The
ping is one direct request to the plan's coding endpoint
(`/api/coding/paas/v4/chat/completions`, so it draws on the plan's quota,
not the account balance), as small as the API allows: `glm-5.3-flash` (the
plan's cheapest model), the prompt `OK`, `max_tokens` 1, `reasoning_effort`
low (thinking cannot be switched off for this model), no system prompt, no
tools, no streaming; the reply is not read. Z.ai documents the 5-hour credits
as "dynamically refreshed; credit quota resets 5 hours after consumption",
and its quota endpoint shows a reset time 5 hours after the first use in a
window. The key handling is the dashboard's (keyring at request time, only
in the `Authorization` header). `--model` and `--prompt` apply to Claude and
Codex only; `AGENT_STATUS_ZAI=0` leaves Z.ai out.

```
./agent-status-tui keepalive              # interactive live table
./agent-status-tui keepalive --once       # one immediate, forced ping per agent (bypasses SKIP), no wait
./agent-status-tui keepalive --service    # quiet mode for systemd --user
./agent-status-tui keepalive --cycle-now  # one normal cycle right now (manual production diagnostic)
```

`--cycle-now` is not a fourth kind of ping: it is exactly one real cycle
(fixed order, the real 0/5/10s stagger, the real activity-aware PING/SKIP
decision, the real history/observation callback), just with this moment as
its boundary instead of waiting for the next `:00`/`:30` — then it exits.
It never touches or reschedules the normal `:00`/`:30` production cadence.

**A ping succeeding is not the same as the provider counting it as usage.**
Every real cycle slot (PING or SKIP alike, in any of the four modes above)
records one chronological history event per agent: whether it pinged or
skipped, the real activity timestamp that decision was based on, the ping's
technical outcome when it did ping (`OK`/`FAILED`, from its exit code
alone), plus whatever the provider's own native quota/reset surface reports
right afterward — a passive, bounded read (Codex's `account/rateLimits/read`
over `app-server --stdio`; Claude's local usage caches) that never starts a second model turn. A technically
successful ping with no corroborating provider signal is shown as `OK` with
honest `--` quota columns — never labelled "delivered", and an unchanged
percentage is never read as proof of failure either (small pings can fall
below a provider's reporting resolution).

```
./agent-status-tui keepalive history               # every retained event, all agents, chronological
./agent-status-tui keepalive history --agent codex  # one agent only (drops the AGENT column)
./agent-status-tui keepalive monitor                # the same view, live-refreshing
```

`history`/`monitor` only ever read existing per-agent history files; neither
can cause a ping. History is capped at 16 days per agent and pruned
automatically as a side effect of normal keepalive operation (no separate
cron job): every recorded event atomically rewrites that agent's file with
anything older than 16 days already dropped. A corrupt/malformed history
file never disables keepalive — unreadable lines are skipped on read and
dropped for good the next time that agent successfully records an event.

See `COMMANDS.md` for the full command reference (systemd/journal
inspection, `doctor`, test commands) and `docs/calibrator-research.md` for
why an earlier, more elaborate probe-calibration subsystem was retired in
favour of this simpler, directly operational verification.

## Refresh model

Two clocks: a ~1 second display heartbeat (re-render only; the countdowns
tick) and a ~60 second real provider refresh. A heartbeat redraw never
re-polls a provider. Each provider's displayed source age is frozen between
real refreshes.

Provider polling is sequential and each poll is isolated: one provider failing
or timing out leaves its previous row in place (marked as an error after) and
never blanks the others.

## Narrow terminals

The normal-width layout above is authoritative. Every rendered row has exactly
one blank terminal column on each side. The table consumes the remaining width:
at 62 terminal columns that is 60 content columns, of which 27 are fixed fields
and spacing; the remaining 33 columns become 16- and 17-cell bars. Wider panes
grow both bars continuously instead of retaining fixed right padding.

Below 37 terminal columns (35 content columns), the display drops to a bar-less
`NAME 34%/46% AGE` text form. Very short panes retain a bounded subset ending
with the footer, and dimensions too small even for the two side margins produce
an empty frame. Rows are clipped rather than wrapped.

Interactive repainting never scrolls the pane, also when the frame fills the
last row (five agents in a 62×7 pane): autowrap is off and the cursor hidden
while the dashboard runs (both restored on exit); every line is written at
its own row from 1,1, overwriting and erased to the end of the line; nothing
follows the last line (no line feed); the screen below it is erased; and a
frame taller than the pane is cut beforehand (rows dropped, footer kept).
The screen is cleared once at start, not on every redraw, so tmux
(`scroll-on-clear`) does not push a copy of each frame into its history.

## Environment overrides (testing / debugging)

`AGENT_STATUS_CODEX_HOME`, `AGENT_STATUS_CLAUDE_HOME`, `AGENT_STATUS_CLAUDE_JSON`,
`AGENT_STATUS_CLAUDE_PROJECTS`, `AGENT_STATUS_OMARCHY_CACHE`,
`AGENT_STATUS_ZAI` (`0` switches Z.ai off), `AGENT_STATUS_ERGO_USAGE` (the Ergo
usage log), `AGENT_STATUS_POORTWACHTER_CONFIG` (the reviewer order and the
budget thresholds), `AGENT_STATUS_POORTWACHTER_UITSLAGEN` (the poortwachter's
verdicts, for who reviewed last).

`AGENT_STATUS_CLAUDE_JSON` and `AGENT_STATUS_OMARCHY_CACHE` are also honoured
by keepalive's own post-ping Claude observation
(`agentstatus/keepalive/observe.py`), which reads the same two local caches
independently (the keepalive package imports nothing from the dashboard).

## Tests

```
python3 -m unittest discover -s tests
```

Tests build throwaway temp home directories; no real files or credentials are
read. The Z.ai tests stub `secret-tool` and the HTTP layer with a fake key.
