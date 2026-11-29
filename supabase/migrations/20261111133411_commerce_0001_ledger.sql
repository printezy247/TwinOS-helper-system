create schema if not exists commerce;

create table commerce.customers (
  id uuid primary key default gen_random_uuid(),
  telegram_id bigint unique,
  email text,
  name text,
  created_at timestamptz not null default now()
);

create table commerce.accounts (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid references commerce.customers(id) on delete cascade,
  kind text not null check (kind in ('mt5', 'telegram', 'web')),
  external_id text not null,
  broker_server text,
  broker_company text,
  created_at timestamptz not null default now(),
  unique (kind, external_id)
);

create table commerce.orders (
  id uuid primary key default gen_random_uuid(),
  source text not null check (source in ('printezy', 'sarah', 'ezymap', 'license', 'macro', 'manual')),
  external_id text not null,
  customer_id uuid references commerce.customers(id) on delete set null,
  status text not null default 'paid' check (status in ('pending', 'paid', 'refunded', 'failed')),
  currency text not null default 'USD',
  total_cents integer not null default 0 check (total_cents >= 0),
  paid_at timestamptz,
  raw jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (source, external_id)
);

create table commerce.order_items (
  id uuid primary key default gen_random_uuid(),
  order_id uuid not null references commerce.orders(id) on delete cascade,
  product_sku text not null references public.products(sku),
  tier text not null check (tier in ('trial', '1m', '6m', '1y')),
  quantity smallint not null default 1 check (quantity > 0),
  unit_price_cents integer not null check (unit_price_cents >= 0)
);

create table commerce.payments (
  id uuid primary key default gen_random_uuid(),
  order_id uuid not null references commerce.orders(id) on delete cascade,
  provider text not null check (provider in ('stripe', 'usdt', 'stars', 'manual')),
  provider_ref text not null,
  amount_cents integer not null check (amount_cents >= 0),
  currency text not null default 'USD',
  status text not null check (status in ('pending', 'succeeded', 'failed', 'refunded')),
  paid_at timestamptz,
  created_at timestamptz not null default now(),
  unique (provider, provider_ref)
);

create table commerce.entitlements (
  id uuid primary key default gen_random_uuid(),
  account_id uuid not null references commerce.accounts(id) on delete cascade,
  product_id text not null check (
    product_id in ('bundle', 'bulkclose', 'drawdownguardian', 'autotpsl', 'currencystrength', 'mtfbias')
  ),
  tier text not null check (tier in ('trial', '1m', '6m', '1y')),
  source text not null,
  status text not null default 'active' check (status in ('active', 'revoked')),
  starts_at timestamptz not null,
  expires_at timestamptz not null,
  trial_used_at timestamptz,
  external_ref text unique,
  note text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (account_id, product_id)
);

create table commerce.entitlement_events (
  id bigserial primary key,
  entitlement_id uuid references commerce.entitlements(id) on delete set null,
  action text not null check (action in ('grant', 'extend', 'revoke', 'check')),
  actor text not null,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create table commerce.script_requirements (
  script_id text not null,
  product_id text not null check (
    product_id in ('bundle', 'bulkclose', 'drawdownguardian', 'autotpsl', 'currencystrength', 'mtfbias')
  ),
  primary key (script_id, product_id)
);

create table commerce.product_map (
  license_product text not null check (
    license_product in ('bundle', 'bulkclose', 'drawdownguardian', 'autotpsl', 'currencystrength', 'mtfbias')
  ),
  tier text not null check (tier in ('1m', '6m', '1y')),
  catalog_sku text not null references public.products(sku),
  primary key (license_product, tier)
);

create table commerce.webhook_events (
  id bigserial primary key,
  provider text not null,
  provider_event_id text not null,
  payload jsonb not null default '{}'::jsonb,
  received_at timestamptz not null default now(),
  processed_at timestamptz,
  unique (provider, provider_event_id)
);

create table commerce.claims (
  id uuid primary key default gen_random_uuid(),
  txid text not null unique,
  account text,
  product_id text,
  tier text check (tier in ('trial', '1m', '6m', '1y')),
  network text not null default 'TRC20',
  amount_cents integer not null check (amount_cents >= 0),
  status text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
  reviewed_by text,
  reviewed_at timestamptz,
  note text,
  created_at timestamptz not null default now()
);

create index entitlements_expires_at_idx on commerce.entitlements (expires_at);
create index entitlements_account_idx on commerce.entitlements (account_id);
create index orders_paid_at_idx on commerce.orders (paid_at);
create index orders_source_idx on commerce.orders (source);
create index payments_provider_ref_idx on commerce.payments (provider, provider_ref);
create index claims_status_idx on commerce.claims (status);
