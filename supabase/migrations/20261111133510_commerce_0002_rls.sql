grant usage on schema commerce to authenticated, service_role;

alter table commerce.customers enable row level security;
alter table commerce.accounts enable row level security;
alter table commerce.orders enable row level security;
alter table commerce.order_items enable row level security;
alter table commerce.payments enable row level security;
alter table commerce.entitlements enable row level security;
alter table commerce.entitlement_events enable row level security;
alter table commerce.script_requirements enable row level security;
alter table commerce.product_map enable row level security;
alter table commerce.webhook_events enable row level security;
alter table commerce.claims enable row level security;

create policy jack_all on commerce.customers
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.accounts
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.orders
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.order_items
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.payments
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.entitlements
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.entitlement_events
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.script_requirements
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.product_map
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.webhook_events
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');
create policy jack_all on commerce.claims
  for all to authenticated using (twinos_role() = 'jack') with check (twinos_role() = 'jack');

revoke all on schema commerce from anon;
