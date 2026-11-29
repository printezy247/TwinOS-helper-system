-- Static mapping: which licensed script needs which product entitlement.
-- No foreign keys here, so this is safe to run before any catalog seeding.
insert into commerce.script_requirements (script_id, product_id) values
  ('EzyMap_BulkClose', 'bundle'), ('EzyMap_BulkClose', 'bulkclose'),
  ('EzyMap_DrawdownGuardian', 'bundle'), ('EzyMap_DrawdownGuardian', 'drawdownguardian'),
  ('EzyMap_AutoTPSL', 'bundle'), ('EzyMap_AutoTPSL', 'autotpsl'),
  ('EzyMap_CurrencyStrengthMeter', 'bundle'), ('EzyMap_CurrencyStrengthMeter', 'currencystrength'),
  ('EzyMap_MTFBiasDashboard', 'bundle'), ('EzyMap_MTFBiasDashboard', 'mtfbias'),
  ('EzyMap_Scalper', 'bundle'),
  ('EzyMap_LotSizeCalculator', 'bundle'),
  ('EzyMap_RiskRewardCalculator', 'bundle'),
  ('EzyMap_MarginCalculator', 'bundle'),
  ('EzyMap_CorrelationSizer', 'bundle'),
  ('EzyMap_SessionClock', 'bundle'),
  ('EzyMap_HTFSnapshot', 'bundle'),
  ('EzyMap_SpreadSlippageLogger', 'bundle'),
  ('EzyMap_TradeCopier', 'bundle'),
  ('EzyMap_TradeJournalExporter', 'bundle'),
  ('EzyMap_EquityCurveLogger', 'bundle'),
  ('EzyMap_NewsTimeline', 'bundle');

-- commerce.product_map is seeded in supabase/seed.sql instead of here: it has a
-- foreign key to public.products(sku), and products are only populated by the
-- seed, which runs after migrations on `supabase db reset`. Rows live there so
-- a fresh reset ends up identical to production.
