-- 20261129120000_signal_outcome_unique.sql — one outcome per (signal, status),
-- and an external_id unique index PostgREST's ON CONFLICT can actually infer.
--
-- The bridge copied a status push into a fresh signal_outcomes row each time an
-- alert was redelivered (TradingView retries, the bot re-sends on a path that
-- fails partway). _shared/signals.ts now sets external_id =
-- '<external_id>:<status>', so the same closing alert maps onto the same row.
--
-- The old unique index on external_id was partial (`where external_id is not
-- null`). PostgREST's `onConflict: "external_id"` emits a bare
-- `ON CONFLICT (external_id)`, which Postgres cannot infer from a partial
-- index (it needs the WHERE predicate too), so the insert would fail to plan.
-- A plain unique index permits any number of NULL external_id rows in Postgres,
-- so replacing the partial one loses nothing and makes the upsert work.

alter table public.signal_outcomes drop constraint if exists signal_outcomes_external_id_key;
drop index if exists public.idx_signal_outcomes_external;
create unique index if not exists signal_outcomes_external_uniq
  on public.signal_outcomes (external_id);

-- The outcome vocabulary is fixed by the status check; only the closing
-- statuses are terminal, so only they get a per-signal uniqueness guarantee.
-- Open/rolling statuses (pending, running, tp) may legitimately repeat.
create unique index if not exists signal_outcomes_signal_status_uniq
  on public.signal_outcomes (signal_id, status)
  where status in ('tp1', 'tp2', 'be', 'sl', 'cancelled');
