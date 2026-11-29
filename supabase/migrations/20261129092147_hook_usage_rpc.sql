-- 20261129120100_hook_usage_rpc.sql — atomic hook/CTA usage counters.
--
-- _shared/hooks.ts rotated least-recently-used by reading `times_used`, adding
-- one in the Edge Function and writing it back. Two drafts that picked the same
-- line between the read and the write produced one increment instead of two.
-- These two functions move the increment into a single UPDATE, so the counter
-- is concurrency-safe.
--
-- Ids are bigint (`generated always as identity` in 0011 and the CTA library),
-- not uuid; the parameter matches that. SECURITY DEFINER with a pinned
-- search_path so the service-role client can call them without extra grants.

create or replace function public.bump_hook_usage(p_id bigint)
returns void
language sql
security definer
set search_path = public
as $$
  update public.hooks
     set times_used = times_used + 1,
         last_used_at = now()
   where id = p_id;
$$;

create or replace function public.bump_cta_usage(p_id bigint)
returns void
language sql
security definer
set search_path = public
as $$
  update public.ctas
     set times_used = times_used + 1,
         last_used_at = now()
   where id = p_id;
$$;
