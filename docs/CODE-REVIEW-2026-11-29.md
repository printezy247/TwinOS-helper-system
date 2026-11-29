# TwinOS Code Review & Upgrade Plan

**Date:** 2026-11-29 · **Base:** HEAD `883d3a2` (`main`) · **Scope:** full repo (Supabase Edge Functions, Python worker + MCP, `mirror-hub` dashboard)

This is a read-only review: three deep-review passes plus a 2026 tech radar, consolidated into phased,
copy-pasteable tasks. **No files were changed.** It supersedes the "what's done" sections of the earlier
plans (`UPGRADE-PHASES.md`, `docs/WAVE8-UI-UX-PLAN.md`, `docs/UPGRADE-CODE-PLAN.md`) — those mark 24-Oct work
as shipped; this document lists only what is **still open or regressed at HEAD**, plus new research,
prioritized by severity.

---

## Method

- **Graphify** rebuilt to current HEAD: **3,774 nodes / 7,798 edges / 230 communities** (was 2,622 / 5,373 / 139
  at `ef9b27bc`). Coverage gap: 77 `.sql` files contribute nothing because `tree_sitter_sql` isn't installed.
- **Edge Functions** (18 fns + ~70 `_shared` modules) reviewed for cross-module contracts, races, and auth gaps.
  `tests/check_consistency.py` was 108/108 green *before* the review — everything below is outside its coverage.
- **Python worker + MCP + shell scripts** reviewed for ffmpeg/subprocess correctness, temp cleanup, timecode
  math, and injection. All unittest suites green before review.
- **mirror-hub** dashboard: `tsc --noEmit` clean, lint 0 errors, 320 tests green before review.
- **Trend research**: GitHub API star counts verified Nov 2026. Sources in the body.

## Findings at a glance

| Area | P0 | P1 | P2 | P3 | Total |
|---|---|---|---|---|---|
| Supabase Edge Functions | 0 | 1 | 7 | 7 | 15 |
| Python worker + MCP | 0 | 2 | 8 | 3 | 13 |
| mirror-hub dashboard | 0 | 3 | ~15 | ~5 | 23 |
| **Totals** | **0** | **6** | **30** | **15** | **51** |

No P0 (data loss / exploitable RCE). The two "verified by hand" items below are marked **✓**.

---

# Phase 0 — Security & cost (ship first, no new features)

Every item here either leaks money, exposes secrets, or silently corrupts the one number you're
building the whole product around.

### 0.1 ✓ `POST /ai/generate` spends OpenRouter credits with no role gate
- **File:** `supabase/functions/ai/index.ts:50–99`
- **What's wrong:** The generate handler calls `authenticate(req)` (who you are) but never `requireRole(...)`
  (what you may do). It passes `body.model`, `body.temperature`, `body.max_tokens` straight into
  `completeOpenRouterWithUsage` — paid, unbounded, on every call. By contrast the memory route in the *same
  file* correctly does `requireRole(caller.role, "content.approve")` at line 117. `roles.ts` has no
  `ai.generate` action at all.
- **Why it matters:** `dashboard` (any verified project login), `viewer`, and `partner` keys can all reach a
  paid generation endpoint. A leaked read-only key or a compromised dashboard session drains credits silently.
- **Fix:** add `"ai.generate": ["jack", "abdul"]` to `PERMISSIONS` in `roles.ts`, and call
  `requireRole(caller.role, "ai.generate")` at the top of the generate branch.

### 0.2 Signal outcome integrity: race + missing idempotency + dual direction vocabulary
Three related defects in the signal pipeline that corrupt win-rate math and fan-out replies:
- **`_shared/signals.ts:84–118`** — `upsertSignal` does read → `upsert` → derive-status. Two TradingView pushes
  arriving together (a `running` then a fast `tp`) both read the same `existing.status`, both upsert, both emit
  a `signal_outcomes` row → **duplicate outcomes per signal**. `closed_at` is also computed from the stale
  read. Fix: make the update conditional/atomic (`UPDATE … WHERE status = <expected-from>` + check affected
  rows) and add a `(signal_id, status)` partial-unique index.
- **`_shared/signals.ts:113–117` + `migrations/20261001200103_contract.sql:693`** — the outcome insert omits
  `external_id`, so the schema's `external_id` idempotency guard is bypassed by the TV/manual path. A redelivered
  TradingView alert (it retries on its own) duplicates the outcome. Fix: set `external_id` on the outcome row
  (e.g. `${external_id}:${status}`) so the existing partial-unique index dedups.
- **`signals.direction` mixes `buy/sell` and `long/short`** — `_shared/signals.ts:10` rejects `long/short`,
  but EzyAi's own ingest RPC writes `long/short` directly and `trg_signal_bridge` doesn't copy/translate
  `direction`. Any consumer filtering `direction = 'buy'` silently misses the other spelling. Fix: normalize to
  one vocabulary in every ingest path (and/or in the bridge).

### 0.3 Backup leaks the database password + briefly world-readable dump
Both in `workers/pc/twinos_worker.py`:
- **`twinos_worker.py:260–262`** — the `supabase db dump --db-url <url>` fallback (reached whenever
  `pg_dump` is absent but the Supabase CLI is installed, i.e. a fresh machine) puts the full connection string —
  password included — on argv, world-readable in `/proc/<pid>/cmdline` for the 30-minute dump. The primary
  `pg_dump` path carefully splits the URL into `PG*` env vars to avoid exactly this. Fix: hard-require `pg_dump`,
  or set `umask 077` and prefer an env-based mode.
- **`twinos_worker.py:269–275`** — `gzip` writes `twinos-….sql.gz` with the process umask (typically `0644`) and
  `chmod(0o600)` only runs *after* it completes. A full DB dump sits readable by any user on the box in that
  window (and if gzip is interrupted). Fix: run under `umask 077`, or gzip to a temp file then `chmod`+`rename`.

---

# Phase 1 — Silent data corruption fixes

These return wrong data (mostly "null" or "empty") with no error, so they look like "no activity" rather
than "bug". Highest impact per line of code.

### 1.1 `mcp/search_feed` uses a SQL `%` wildcard in PostgREST — matches nothing
- **File:** `supabase/functions/mcp/index.ts:138`
- `.or(\`title.ilike.%${needle}%,summary.ilike.%${needle}%\`)` — PostgREST's wildcard is `*`, not `%` (the `%` is
  what the supabase-js `.ilike()` *helper* translates; the raw `.or()` string doesn't). Every search returns `[]`
  and the agent just concludes nothing matched.
- **Fix:** `.or(\`title.ilike.*${needle}*,summary.ilike.*${needle}*\`)` (or chain two `.ilike()` helpers, or `.textSearch`).

### 1.2 Facebook reactions are always null
- **File:** `supabase/functions/_shared/socialmetrics.ts:101,264`
- `post_reactions_by_type_total` is an object `{like: N, love: N, …}`, not a scalar. `Number({...})` → `NaN`,
  so FB/Reels `likes` silently serialize to null despite the comment claiming they land in `likes`.
- **Fix:** sum `Object.values(value)` for reaction-type totals (or a dedicated extractor).

### 1.3 `post_metrics` re-poll grows unbounded, never dedupes
- **File:** `supabase/functions/metrics/index.ts:107` + `migrations/20261001195703_cross_platform.sql:24`
- Pollers refetch the same posts every 4h and `insert` all of them. `captured_at` defaults to `now()` (fresh each
  run) and is part of the unique key, so the constraint never collapses rows — ~6 rows/day/post forever, with no
  prune (contrast `request_stats`). `sum(views)` across captures inflates with row count.
- **Fix:** dedupe before insert (one row per `(platform_post_id, interval)`), or `upsert` on a date-truncated
  bucket, or add a retention job.

### 1.4 Misc tiny correctness bugs in `_shared`
- **`tme.ts:15`** — `parseCount` does `.replace(",", ".")` (first comma only); `1,234,567` → `1.234`. Use
  `replace(/[,\s]/g, "")`.
- **`csv.ts:14,19`** — formula-injection guard `^[=+@\t\r]` misses a leading space (` =HYPERLINK(...)`). Test
  against `s.trimStart()` / `/^\s*[=+@\t\r]/`.
- **`feed.ts:32–33`** — `decodeEntities` calls `String.fromCodePoint` on numeric refs without range-checking;
  one malformed entity (`&#0;`) throws and blanks the whole feed parse. Validate `0..0x10FFFF` and non-surrogate,
  fall back to literal on invalid.
- **`content.ts:284–289`** — `createDraft` discards the `compliance_checks` insert result. If it fails, the draft
  is committed + pushed to the Desk but the audit row is silently missing. Check the returned `{ error }`.
- **`auth.ts:101`** — `verifyServiceJwt` decodes the JWT header with `atob` but skips base64url padding (contrast
  `decodeJwtPayload` at `:190` which pads). Works today only because the current header is 27 bytes (aligned);
  a header change by Supabase breaks it. Reuse the padding expression.
- **`auth.ts:247`** — `callerFromKey` re-registers the key limiter on every request. Register once per key.

### 1.5 Worker MIME + timecode
- **`twinos_worker.py:178–183`** — `content_type_for` returns `video/mp4` for `.mov` and `.webm` too. Map
  `.mp4→video/mp4`, `.mov→video/quicktime`, `.webm→video/webm`.
- **`studio/clipper.py:163–168`** — `srt()` formats milliseconds via float truncation, so `0.29s` → `,289` not
  `,290`. Reuse the total-centisecond approach from `ass_time` (or `round`).

---

# Phase 2 — Worker & process robustness (sync / inter-feature flow)

The worker is single-threaded: any one of these turns a hung/silent job into a stalled desk.

### 2.1 ✓ `hyperframes_render` jobs always fail under the shipped systemd unit
- **Files:** `workers/pc/twinos-worker.service:39–41` + `workers/pc/studio/hyperframes.py:38,198–201`
- The unit mounts `/home` read-only and re-allows only `%h/EzyMap`. `render_job` writes to
  `~/TwinOS-data/hyperframes` — outside `EzyMap` — so `mkdir`/`write` raise `PermissionError` and every
  `hyperframes_render` job fails on first use. Same trap waits for `VOICE_DIR = ~/TwinOS-data/voice/jack`.
- **Fix:** add `ReadWritePaths=%h/TwinOS-data` to the unit, or move those dirs under `%h/EzyMap`. Add a CI check
  that cross-references the unit's `ReadWritePaths` against every `.expanduser()` write target in the worker.

### 2.2 Candidate-cut subprocess has no timeout → loop hangs forever
- **File:** `workers/pc/twinos_worker.py:351`
- `subprocess.run(moments.window_cut_command(...))` has no `timeout=` — every other ffmpeg call in the tree has
  one. A hung ffmpeg on a Desk-approved cut blocks the single-threaded loop for every other job kind.
- **Fix:** add `timeout=CUT_TIMEOUT_S`, mirroring `clipper.run`.

### 2.3 Worker retries non-idempotent writes without an `Idempotency-Key`
- **File:** `workers/pc/twinos_worker.py:92–125` (with `jobs/telechurn` at `:241` etc.)
- The MCP bridge sets an `Idempotency-Key` on every write; the worker only sets one for `jobs/asset`. `telechurn`,
  `result`, `claim`, `upload-url` all retry on 5xx/timeout with no key → a lost response re-POSTs a committed
  CSV import up to 3× (duplicate rows).
- **Fix:** generate a per-call key (job id + kind) in `call()`/`result()`/`job_telechurn_import`.

### 2.4 No heartbeat during long jobs → false "stale beat"
- **File:** `workers/pc/twinos_worker.py:650–661`
- The beat check runs once per loop iteration, *before* `run_one`. `backup`/`clip` can run up to 30 min
  (`timeout=1800`) with no beat, so `health`'s stale-beat detector flags a healthy busy worker as down.
- **Fix:** send a beat (or "busy" beat) from a daemon thread, or record job start/end and teach `health` to
  ignore a worker inside a known job window.

### 2.5 Dead-but-tested studio features (either wire them or delete them)
- **`studio/clipper.py:87–90,123–160`** — `transcribe` requests `word_timestamps=True` then drops the `words`
  field, so `ass_words()`'s word-level caption branch is always dead, and `ass_words` is never called anywhere in
  production (`clipper.run` writes only `.srt`). The "burned-in word-by-word captions" feature silently doesn't
  exist. Fix: return `words` and write `clip_N.ass` from `run`, **or** delete `ass_words`/the claim.
- **`studio/moments.py:81,108`** — `reframe_filter` (face-following vertical reframe) and `cover_command`
  (best-frame cover + hook line) are built and unit-tested but never called. `find_moments` produces
  `hook_text: None` and no cover is ever rendered. Fix: wire them in, or delete them and update
  `check_consistency.py` accordingly.

### 2.6 `twinos_schedule` advertises `platforms` then silently drops it
- **Files:** `apps/mcp/twinos_mcp.py:142–143,446–454` + `apps/abdul/twinos_verbs.py:163–187`
- The tool schema, the `on telegram, threads` grammar, and the reply all claim platform targeting, but the handler
  never forwards `platforms`. A user asking to schedule "on threads" gets the default platform while being told
  it went to threads.
- **Fix:** pass `platforms` through, or remove it from the schema/grammar/reply so the contract matches reality.

### 2.7 Cross-module concurrency in `_shared` (lower probability, real lost updates)
- **`content.ts:519–535`** — `enqueuePublish` upserts then runs a per-variant `update` fix-up loop as separate
  statements; a `publish` worker can claim a job at a stale `run_at` in the window between. Collapse into one
  conditional update.
- **`hooks.ts:59–63`** — `times_used` increment is a read-modify-write from the pre-read value; two concurrent
  drafts picking the same line both compute the same `+1`. Use a server-side `times_used = times_used + 1`.

### 2.8 Minor worker waste
- **`twinos_worker.py:156–163`** — `signed_upload` reads the whole file into memory and checks size via `stat()`
  before the read (TOCTOU with a still-growing export). Stream the PUT, or re-check `size == len(data)` after read.
- **`twinos_worker.py:44,672`** — `POLL_S` (20 s "poll faster when busy") is dead: the `if job:` branch always
  `continue`s, so the loop always sleeps `IDLE_POLL_S`. Remove the dead branch/constant or make it reachable.

---

# Phase 3 — Dashboard UI/UX + EzyMap design system

The three P1s here are the ones that actually bite users (or silently drift from the design system).

### 3.1 `platform_accounts` reload consumer has no realtime subscription (sync gap)
- **Files:** `src/lib/queries.ts:88–103` + `src/routes/_shell/channels.tsx:76`
- `TABLE_KEYS` lists every subscribed table except `platform_accounts`, but `channels.tsx` registers
  `useLiveReload(["publish_jobs","alerts","platform_accounts"], …)`. The `twinos:changed` for it never fires, so
  a platform toggling `active`, a scope change, or a token-expiry update won't appear until a manual refresh.
- **Fix:** subscribe `platform_accounts` in the shell, or drop it from the consumer list.

### 3.2 "Compact" density shrinks tap targets to ~36 px — and it's the default on phones
- **File:** `src/styles.css:164–172`
- `html[data-density="compact"]` sets `font-size: 15px` and shrinks `.min-h-11`/`.h-11`/`.w-11` to `2.4rem`
  (36 px). `src/lib/density.ts` selects compact on small screens, so the *mobile* experience violates the repo's
  own 44 px touch-target gate — which passes CI because `test/wave8-gates.test.ts:45` checks `min-h-9` absence and
  `.chip`, never the compact override.
- **Fix:** keep compact for text/padding but exempt interactive controls, or bump the compact floor to 44 px.

### 3.3 `templates` / `template_variants` / `settings` read outside the shared query cache
- **Files:** `src/routes/_shell/templates.tsx:81–86` + `src/routes/_shell/compose.tsx:153–155`
- Both fetch these raw via `supabase.from`, bypassing the "one key per resource" TanStack Query cache. A template
  edit in `templates` does not invalidate compose's copy, and the rows are fetched twice per session.
- **Fix:** route these through the shared `queries.ts` keys so edits propagate and reads dedupe.

### 3.4 A11y / token drift quick wins
- **`src/components/AppNav.tsx:200`** — `red: "bg-destructive text-black"` — use `text-destructive-foreground`
  (the token exists; `text-black` loses contrast if `--destructive` ever darkens under AMOLED).
- **`src/components/AppNav.tsx:212,513`** — `text-[11px]` badge / BottomNav labels fall under legibility
  baselines; use a token-driven size.

### 3.5 Design-system drift (single-source-of-truth for color)
- **`src/routes/__root.tsx:84`** — `theme-color` meta hard-codes `#0B0F14` (duplicates `--background`); will
  desync the URL-bar tint under theme/AMOLED changes.
- **`src/styles.css:182–186`** — print stylesheet hard-codes `#fff`/`#000`/`#ccc`/`#444`.
- **`src/lib/error-page.ts:9–16`** — inline error palette (`#fafafa`, `#111`, `#4b5563`, `#d1d5db`); acceptable
  as a pre-CSS fallback but it's a third color source.
- **`src/components/ui/chart.tsx`** (331 lines) + **`recharts`** dep — zero consumers. Ship a chart or remove
  both (saves ~100 kB).

### 3.6 Performance fixes
- **`src/routes/_shell/compose.tsx:220–253`** — non-memoized `tpl` defeats the `fieldNames` `useMemo` (the
  `FIELD_RE` scan runs every render); memoize `tpl`.
- **`src/lib/queries.ts:492–543`** — `useSignalBoard` awaits three reads serially; `signal_posts` +
  `v_signal_ledger` (both depend on `ids`) and `results_stats` (depends on nothing) can run under `Promise.all`.

### 3.7 Correctness nit
- **`src/routes/_shell/calendar.tsx:43–64`** — `?view=week` is documented and in the `CalendarView` type but
  `validateSearch` rejects `"week"`, so it can never round-trip; the `as` cast hides the dropped member. Make the
  validator and type agree (drop the cast).
- **`src/routes/_shell/activity.tsx:58–70`** — `TARGET_PAGE` lists `alerts: "/health"` but `TABLES` has no
  `alerts` entry; unreachable dead config.
- Unchecked `as` casts on Supabase payloads (`channels.tsx:64`, `templates.tsx:91`) silently trust column-list
  `select()`s that can drift from the TS type — prefer a runtime/typed decode or a `satisfies`-style guard.

---

# Phase 4 — Strategic upgrades (research-driven, 2026)

From the tech radar (sources inline). These are net-new capabilities, not bug fixes — do them after Phase 0–3.

### 4.1 Prompt versioning + compliance-as-CI-tests *(theme 3 — highest ROI single change)*
- Move prompts out of hardcoded strings into **Langfuse** (~38k ⭐) or **promptfoo** (~27.8k ⭐), fetched by
  `prompt_id`. Then "tweak the tone of gold signals" is a config change + replay, not a redeploy.
- Write **promptfoo eval suites that encode compliance as tests**: "contains risk disclaimer ✓", "no
  price-target promises ✗", "SEC/FCA phrasing ✗", "≤ 280 chars for X ✓". Run in CI on every prompt change. This
  turns the current post-hoc compliance lint into a regression gate.

### 4.2 Structured outputs everywhere *(theme 3)*
- Use `vercel/ai` `generateObject` / `generateText` with a Zod schema for `Signal`, `PostDraft`,
  `ComplianceVerdict` so downstream code never parses free text. Kills the classic "LLM returned slightly-wrong
  JSON" bug in the publish path.

### 4.3 Telegram `sendMessageDraft` streaming *(theme 2 — highest perceived-quality win)*
- Stream AI-drafted posts token-by-token into the bot chat instead of a 5–10 s spinner. Verified in the 2026 Bot
  API changelog; almost nobody has it yet.

### 4.4 `PublishingProvider` interface + capability matrix *(theme 4)*
- Copy Postiz's (~42.6k ⭐) provider-adapter shape: `authenticate() / uploadMedia() / createPost() / deletePost()`
  plus per-provider capabilities (char limit, media types, aspect ratios, link-card support, hashtags), returned
  as data so both the LLM draft prompt and the dashboard consume it. Adding IG/FB/Threads/YT/TikTok later is then
  isolated to one adapter. Store every publish as a normalized `publication` row with `provider_post_id` + status
  webhook + retry queue.

### 4.5 Split orchestration *(themes 1, 4, 8)*
- Keep `Deno.cron`/`pg_cron` for trivial SQL maintenance; promote stateful pipelines
  ("clip → transcribe → draft → compliance → publish") to **Trigger.dev** (~16.8k ⭐) or **Inngest** (~6.1k ⭐) for
  per-run logs, retries, and step functions. `pg_cron` is invisible/unobservable — a failed schedule gives no trace.

### 4.6 TradingView ingestion: HMAC → queue → canonical `Signal` *(theme 8)*
- HMAC-SHA256-verify + fast-ACK (200 in <100 ms), enqueue to a durable queue, then render. Normalize every
  payload to a canonical `Signal` schema (symbol, action, entry/stop/target, tf, source, raw) at the edge; let the
  LLM draft *only the commentary* (numbers stay structured, so compliance inspection is deterministic). Add a
  `flat`/`supercedes` semantic that **edits/supersedes** the prior card via `editMessageText` rather than posting a
  fresh one — gold channels post both entries and exits, and followers need them linked.

### 4.7 Worker pipeline upgrades *(theme 5)*
- Switch timestamp handling to **WhisperX** (~26.2k ⭐) for word-level alignment + diarization (keep faster-whisper
  as the engine), render captions with FFmpeg `subtitles` in one pass.
- Batch-clip with stream-copy (`-ss -to -c copy`) and re-encode only for the final captioned/branded render.
- Model renders as Remotion compositions driven by a `ClipSpec` JSON/Supabase row so one spec re-renders 9:16 vs
  16:9.

### 4.8 Dashboard data-layer upgrades *(themes 6, 7)*
- Use **TanStack Virtual** (~7.2k ⭐) for the feeds/signal lists; **TanStack Table** (headless) with keyset
  pagination + `useInfiniteQuery` for signals/posts.
- Model server mutations as TanStack Start server functions (end-to-end type safety).
- Realtime cache invalidation via `postgres_changes()` inside `useQuery` (keyed + filtered), plus `useOptimistic`
  for publish confirms.

### 4.9 Standardize Edge Functions on Hono *(theme 1)*
- **Hono** (~33.2k ⭐) middleware for layered auth: Supabase JWT ∥ TradingView HMAC-SHA256 ∥ Python-worker API key
  as one imported `createSupabaseAuth()`, plus zod validation. Cuts per-function boilerplate and makes functions
  testable outside the runtime. (Fixes #4.1 of the old `UPGRADE-IDEAS.md` in a single sweep.)

### 4.10 Mini App on the official SDK *(theme 2)*
- Rebuild the Mini App on `@telegram-apps/sdk` (component-scoped, ~1.2k ⭐) instead of the deprecated
  `twa-dev/SDK`; validate `initData` HMAC server-side before trusting any Mini App request.

---

# Reconciliation with existing docs

These documents describe work mostly shipped by 24-Oct / 23-Oct and are now historical. This review **does not
re-list** their completed deliverables:

- `UPGRADE-PHASES.md` — Phases 1–9 marked done. The signal-outcome integrity work in **Phase 0.2 / 0.3** and the
  `_shared` concurrency fixes in **Phase 1.4 / 2.7** are the *regressions/oversights* in what shipped.
- `docs/WAVE8-UI-UX-PLAN.md` — P0/P1/P2 UI/UX largely delivered. **Phase 3.1–3.3** here are the gaps left by that
  delivery (realtime subscription miss, compact-density a11y regression, cache bypass).
- `docs/UPGRADE-CODE-PLAN.md` / `UPGRADE-IDEAS.md` — Phases 1–7 of the *code* upgrade. **Phase 4** here is the new,
  2026-current research layered on top; items 4.1/4.3/4.4/4.6/4.8 are genuinely absent from the old plans.

**One architectural note that every new doc should reflect:** since the plans were written, the backend moved to a
single-process Railway host (commit `883d3a2`, PR #146 — `router.ts` + `TWINOS_NO_SERVE=1`), and `mirror-hub` now
deploys to Railway too (`feat(deploy): host TwinOS dashboard on Railway`). The docs still describe the
pure-Supabase/Lovable world. Any new phase plan should state its target runtime (Deno Edge vs Railway process)
upfront.

---

# Suggested execution order

| Order | Phase | Why first |
|---|---|---|
| 1 | **0** | Money leak (0.1), secrets (0.3), and the metric you sell (0.2) |
| 2 | **1** | Silent nulls/empties look like "no data" and mislead every downstream read |
| 3 | **2** | Hung/silent worker stalls the whole single-threaded desk |
| 4 | **3** | User-visible + design-system integrity; P1s are cheap |
| 5 | **4** | Net-new capability, longest horizon |

Nothing here has been applied. Each task above is sized so it can be a standalone branch + squash-merged PR
(per the repo's git flow), with one of the review agents able to turn any P1 into a concrete patch on request.
---

# Implementation status (2026-11-29)

Phases **0–3 implemented and verified**; Phase 4 left as the decision-gated backlog above.

## What shipped (Phases 0–3)

| Area | Delivered |
|---|---|
| Backend (Deno) | `ai.generate` role gate; signal-outcome idempotency (`external_id:<status>` upsert) + direction normalisation + `closed_at` fix; `mcp/search_feed` `*` wildcard; Facebook reaction sums; `post_metrics` hourly-bucket upsert; `tme`/`csv`/`feed`/`auth` correctness; `compliance_checks` error surfaced; `enqueuePublish` single conditional update; `hooks` atomic usage via rpc |
| Worker/MCP | backup `umask 077` + argv-password fallback gated; video MIME map; SRT ms rounding; systemd `ReadWritePaths=%h/TwinOS-data`; candidate-cut ffmpeg timeout; idempotency keys on non-idempotent writes; busy heartbeat thread; word-level `.ass` captions wired; cover generation wired; `platforms` contract trimmed to reality |
| Dashboard | `platform_accounts`/`templates`/`template_variants` in the shared cache + realtime; compact density keeps 44px targets; `text-xs` labels; dead `chart.tsx` + `recharts` removed; compose `tpl` memo + `useSignalBoard` parallel reads; calendar `?view=week`; activity dead config removed |

## New files

- `supabase/migrations/20261129092144_signal_outcome_unique.sql`
- `supabase/migrations/20261129092147_hook_usage_rpc.sql`

## ⚠️ Deploy prerequisite

The code now depends on both new migrations. **Apply them before deploying the functions**
(`supabase db push`, or `supabase migration up` against the project). Without them:
`bump_hook_usage`/`bump_cta_usage` rpc calls fail, and the `signal_outcomes` `onConflict: "external_id"`
upsert cannot infer the plain unique index (the old partial index cannot be inferred by PostgREST).

**Status: applied to the live project** (`cdnyybrfoclexjlroqcf`) on 2026-11-29 and verified — both
unique indexes and both `SECURITY DEFINER` functions exist.

## Migration-history drift repaired (pre-existing)

The live project had **5 migrations applied but absent from this repo** (a revenue/commerce feature
pushed straight to production). That drift made `supabase db push` abort with
`DbPushMissingLocalError`, i.e. the deploy pipeline was already blocked before this work.

Those 5 files were restored verbatim from the remote history table, so repo and production now agree:

- `20261110052132_stripe_webhook_events.sql`
- `20261111133411_commerce_0001_ledger.sql`
- `20261111133510_commerce_0002_rls.sql`
- `20261111133621_commerce_0003_seed_requirements.sql`
- `20261111133643_commerce_0004_views.sql`

One intentional deviation: `commerce_0003` no longer inserts `commerce.product_map`, because those rows
foreign-key to `public.products(sku)` and products are only created by `supabase/seed.sql`, which runs
*after* migrations on `supabase db reset` (so the verbatim insert would fail a fresh reset). Those 18 rows
now live in `supabase/seed.sql`. Verified with a full local `supabase db reset` (78 migrations + seed,
exit 0) and `supabase migration list --linked` showing local and remote identical.

## Deliberate deviations from the review

- **3.4a `text-black` kept** — the review suggested `text-destructive-foreground`, but the repo's own
  `a11y-gates` test forbids it: `destructive-foreground` is near-white (3.9:1 on the red), below WCAG AA.
  `text-black` is the higher-contrast choice; the review suggestion was a false positive.
- **3.5 theme-color / print hex kept** — a `<meta>` needs a static literal before CSS loads; print ignores
  the theme. Both intentionally left.
- **3.1 diagnosis corrected** — the shell *did* already subscribe `platform_accounts`; the real gap was the
  missing shared cache key. Fixed by adding `qk.platformAccounts` + `TABLE_KEYS` + `usePlatformAccounts`.
- **`reframe_filter` left unwired** — candidate cuts are exact windows and the scan has no face box; wiring
  it would change cut geometry for the Desk path. `cover_command` was wired instead.
- **`jobs/claim` / `jobs/upload-url` get no idempotency key** — replaying `claim` would return the same job
  forever, and a cached upload URL expires; both are correct as-is.

## Phase 4 (not started — needs decisions/accounts)

Prompt versioning + compliance-as-CI (Langfuse/promptfoo), structured outputs (Zod), `sendMessageDraft`
streaming, `PublishingProvider` capability matrix, Trigger.dev/Inngest for stateful pipelines, TradingView
HMAC→queue→canonical-Signal with `supercedes`, WhisperX word-alignment, TanStack Virtual/Table, Hono
middleware, official Mini App SDK. Each is an architectural or vendor change that should be scoped and
agreed before implementation.
