create or replace view commerce.v_revenue_daily as
select date_trunc('day', coalesce(o.paid_at, o.created_at))::date as day,
       o.source,
       o.currency,
       count(*)::bigint as orders,
       coalesce(sum(o.total_cents), 0)::bigint as revenue_cents
  from commerce.orders o
 where o.status = 'paid'
 group by 1, 2, 3;

create or replace view commerce.v_active_entitlements as
select e.id,
       a.external_id as account,
       c.telegram_id,
       e.product_id,
       e.tier,
       e.source,
       e.starts_at,
       e.expires_at,
       e.updated_at
  from commerce.entitlements e
  join commerce.accounts a on a.id = e.account_id
  left join commerce.customers c on c.id = a.customer_id
 where e.status = 'active'
   and e.expires_at > now();

create or replace view commerce.v_expiring_soon as
select id, account, telegram_id, product_id, tier, source, expires_at
  from commerce.v_active_entitlements
 where expires_at <= now() + interval '7 days';

create or replace view commerce.v_paid_not_fulfilled as
select o.id, o.source, o.external_id, o.total_cents, o.currency, o.paid_at
  from commerce.orders o
 where o.status = 'paid'
   and o.paid_at > now() - interval '90 days'
   and not exists (
     select 1 from commerce.entitlements e
      where e.external_ref = o.source || ':' || o.external_id
   );

create or replace view commerce.v_source_discrepancies as
select 'orders'::text as ledger, source, count(*)::bigint as rows
  from commerce.orders
 group by source
union all
select 'entitlements'::text, source, count(*)::bigint
  from commerce.entitlements
 group by source
union all
select 'payments'::text, provider, count(*)::bigint
  from commerce.payments
 group by provider;
