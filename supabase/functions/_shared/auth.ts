/**
 * Caller identity → twinos_role.
 *
 * Two ways in:
 *
 *  1. A Supabase Auth JWT (dashboard, Lovable) on `Authorization: Bearer …`.
 *     The role comes from the login
 *     claim `app_metadata.twinos_role` (plan §9.B.9 "roles from login claims").
 *     Jack sets his own user to `jack` once (docs/SETUP.md, Phase 0). Any other
 *     verified login is `dashboard`.
 *
 *  2. A scoped API key (ABDUL, PC worker) on `X-TwinOS-Key: …`, with the
 *     project's public anon key on `Authorization: Bearer …`. The platform
 *     gateway only lets JWTs through, so the anon JWT gets the request to this
 *     code and the header says who is calling. Format `twk_<role>_<40 hex>`.
 *     A key sent as the bearer is still read (local runs without the gateway).
 *     Only the SHA-256 of the key is stored, in the `api_keys` table:
 *
 *       api_keys(id uuid pk, name text, role text, key_prefix text,
 *                key_hash text unique, scopes text[] null,
 *                created_at timestamptz, last_used_at timestamptz,
 *                revoked_at timestamptz null)
 *
 *     Decision: a table, not Vault. Vault would hold the plain key (we never
 *     need it back), listing/rotating keys from the dashboard is one UPDATE,
 *     and `last_used_at` doubles as a health beat for each caller. Plain keys
 *     exist only at creation (printed once by `mint_api_key()` RPC, see
 *     docs/SETUP.md) and in Jack's keyring.
 *
 * Internal callers (pg_cron → `net.http_post` with the service-role key) pass
 * `x-twinos-actor: cron`; the service-role JWT is recognised by its `role`
 * claim and the header picks the actor. Nothing else may claim `cron`.
 */
import { admin, anonWithJwt, setting, SETTING_KEYS } from "./supabase.ts";
import { HttpError } from "./http.ts";
import { registerLimiter } from "./backoff.ts";
import { verifySession } from "./miniapp.ts";
import type { Role } from "./roles.ts";

export interface Caller {
  role: Role;
  /** auth.users id for logins, api_keys.id for keys, "service" for cron. */
  subject: string;
  /** For action_log.actor: jack | abdul | ops_bot | dashboard | cron | pc_worker. */
  actor: string;
  keyName?: string;
  /** The key's scopes (Phase 7); null for logins, cron and unscoped keys. */
  scopes?: string[] | null;
}

const KEY_RE = /^twk_([a-z_]+)_([0-9a-f]{40})$/;

export function bearer(req: Request): string {
  const h = req.headers.get("authorization") ?? "";
  return normalise(h.startsWith("Bearer ") ? h.slice(7) : "");
}

/** The scoped API key: `X-TwinOS-Key`, else a `twk_` bearer. Empty when the caller sent none. */
export function apiKeyFrom(req: Request): string {
  const header = normalise(req.headers.get("x-twinos-key"));
  if (header) return header;
  const token = bearer(req);
  return token.startsWith("twk_") ? token : "";
}

/** Trim and drop one matched pair of quotes (ported from printezy). */
export function normalise(raw: string | undefined | null): string {
  const v = (raw ?? "").trim();
  const quoted =
    v.length >= 2 &&
    ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'")));
  return quoted ? v.slice(1, -1).trim() : v;
}

/** Constant-time compare (ported from printezy). */
export function safeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function base64UrlEncode(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/**
 * Verify an HS256 JWT's signature against the project secret and require the
 * `role` claim to be `service_role` (and the token unexpired). This is the
 * only self-contained way to tell the service role from any other signed JWT
 * of the project: PostgREST answers 200 (with `[]`) for every valid JWT once
 * RLS hides the rows, so a bare `res.ok` probe proves nothing.
 */
async function verifyServiceJwt(jwt: string, secret: string): Promise<boolean> {
  const parts = jwt.split(".");
  if (parts.length !== 3) return false;
  const [h, p, s] = parts;
  try {
    const b64 = h.replace(/-/g, "+").replace(/_/g, "/");
    // base64url drops the padding; atob needs it back (same as decodeJwtPayload).
    const headerJson = atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4));
    const header = JSON.parse(headerJson) as { alg?: string };
    if (header.alg !== "HS256") return false;
    const key = await crypto.subtle.importKey(
      "raw",
      new TextEncoder().encode(secret),
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign"],
    );
    const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${h}.${p}`));
    if (!safeEqual(base64UrlEncode(new Uint8Array(sig)), s)) return false;
    const payload = decodeJwtPayload(jwt);
    if (!payload || payload.role !== "service_role") return false;
    if (typeof payload.exp === "number" && payload.exp * 1000 < Date.now()) return false;
    return true;
  } catch {
    return false;
  }
}

/**
 * True when `jwt` is this project's service-role key. The key Supabase injects
 * into the function is compared first (constant time).
 */
export async function isServiceKey(jwt: string): Promise<boolean> {
  const injected = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
  if (injected && safeEqual(jwt, injected)) return true;

  const jwtSecret = Deno.env.get("SUPABASE_JWT_SECRET") ?? "";
  if (jwtSecret && await verifyServiceJwt(jwt, jwtSecret)) return true;

  return await verifyServiceKeyRemote(jwt);
}

const REMOTE_OK_TTL_MS = 10 * 60_000;
const REMOTE_NO_TTL_MS = 60_000;
const remoteVerdicts = new Map<string, { ok: boolean; until: number }>();

/**
 * Last resort when the injected key is not the legacy JWT pg_cron holds (new
 * API keys, a rotated JWT secret): let Supabase Auth judge it. Only the admin
 * API answers 200 to a genuine service-role key, so a forged payload cannot
 * pass. The verdict is cached so cron's one-a-minute calls cost one request
 * every ten minutes, and a refusal is cached briefly so junk cannot make us
 * hammer Auth.
 */
async function verifyServiceKeyRemote(jwt: string): Promise<boolean> {
  const payload = decodeJwtPayload(jwt);
  if (!payload || payload.role !== "service_role") return false;
  if (typeof payload.exp === "number" && payload.exp * 1000 < Date.now()) return false;
  const base = (Deno.env.get("SUPABASE_URL") ?? "").replace(/\/+$/, "");
  if (!base) return false;

  const id = await sha256Hex(jwt);
  const hit = remoteVerdicts.get(id);
  if (hit && hit.until > Date.now()) return hit.ok;

  let ok = false;
  try {
    const res = await fetch(`${base}/auth/v1/admin/users?per_page=1`, {
      headers: { apikey: jwt, authorization: `Bearer ${jwt}` },
      signal: AbortSignal.timeout(5000),
    });
    await res.body?.cancel();
    ok = res.status === 200;
  } catch {
    ok = false;
  }
  remoteVerdicts.set(id, { ok, until: Date.now() + (ok ? REMOTE_OK_TTL_MS : REMOTE_NO_TTL_MS) });
  return ok;
}

export async function sha256Hex(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** First 4 bytes of SHA-256: enough for "not the same secret" in a bug report. */
export async function fingerprint(value: string): Promise<string> {
  if (!value) return "none";
  return (await sha256Hex(value)).slice(0, 8);
}

function decodeJwtPayload(jwt: string): Record<string, unknown> | null {
  const parts = jwt.split(".");
  if (parts.length !== 3) return null;
  try {
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const pad = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    return JSON.parse(atob(pad)) as Record<string, unknown>;
  } catch {
    return null;
  }
}

/* ------------------------------------------------------------------------ */
/* Per-key rate limits (Phase 7)                                               */
/*                                                                             */
/* Only keys with rate_limit_per_min set get a bucket — partner keys minted   */
/* from the dashboard; internal keys keep their NULL and their old            */
/* behaviour. Buckets are isolate-local, like every other limiter here, and   */
/* the live ones are registered under key:<name> for GET /health/ratelimit.   */
/* ------------------------------------------------------------------------ */

const keyBuckets = new Map<string, KeyBucket>();

/** One key's refill state: `limit` tokens per 60 s, refilled by elapsed time. */
export type KeyBucket = { tokens: number; at: number; limit: number };

/** Consume one token (refilling first). Pure; `now` is injectable for tests. */
export function takeKeyToken(bucket: KeyBucket, now = Date.now()): boolean {
  const elapsed = Math.max(0, now - bucket.at);
  bucket.tokens = Math.min(bucket.limit, bucket.tokens + (elapsed * bucket.limit) / 60_000);
  bucket.at = now;
  if (bucket.tokens < 1) return false;
  bucket.tokens -= 1;
  return true;
}

async function callerFromKey(token: string): Promise<Caller> {
  const m = KEY_RE.exec(token);
  if (!m) throw new HttpError(401, "unauthorized", "malformed api key");
  const hash = await sha256Hex(token);
  const { data, error } = await admin()
    .from("api_keys")
    .select("id, name, role, scopes, rate_limit_per_min, revoked_at")
    .eq("key_hash", hash)
    .maybeSingle();
  if (error) throw new HttpError(503, "upstream_failed", "api_keys lookup failed");
  if (!data || data.revoked_at) {
    throw new HttpError(401, "unauthorized", "unknown or revoked api key", {
      presented_fingerprint: await fingerprint(token),
    });
  }
  if (data.role !== m[1]) {
    // The prefix is cosmetic; the table decides. Refuse if they disagree.
    throw new HttpError(401, "unauthorized", "key prefix does not match its role");
  }
  // Phase 7: per-key rate limit. A throttled request consumes nothing else —
  // no beat, no work — and answers with the standard rate_limited code so the
  // caller can back off (retry_after_s is a conservative whole window).
  const limit = typeof data.rate_limit_per_min === "number" ? data.rate_limit_per_min : 0;
  if (limit > 0) {
    let bucket = keyBuckets.get(data.id);
    if (!bucket) {
      // Register the live gauge only when the bucket is first created: doing it
      // on every request keeps re-registering the same key.
      bucket = { tokens: limit, at: Date.now(), limit };
      keyBuckets.set(data.id, bucket);
      registerLimiter(`key:${data.name}`, () => Math.floor(bucket!.tokens));
    }
    if (!takeKeyToken(bucket)) {
      throw new HttpError(429, "rate_limited", `rate limit reached for key ${data.name}`, {
        limit_per_min: limit,
        retry_after_s: 60,
      });
    }
  }
  // Fire-and-forget beat; a failed update must not fail the request.
  admin()
    .from("api_keys")
    .update({ last_used_at: new Date().toISOString() })
    .eq("id", data.id)
    .then(() => {}, () => {});
  return {
    role: data.role as Role,
    subject: data.id,
    actor: data.role,
    keyName: data.name,
    scopes: (data.scopes as string[] | null) ?? null,
  };
}

async function callerFromJwt(req: Request, jwt: string): Promise<Caller> {
  const payload = decodeJwtPayload(jwt);
  if (!payload) throw new HttpError(401, "unauthorized", "malformed token");

  // Service-role JWT: internal callers only (pg_cron, migrations' smoke tests).
  if (payload.role === "service_role") {
    if (!(await isServiceKey(jwt))) throw new HttpError(401, "unauthorized", "bad service token");
    const actor = req.headers.get("x-twinos-actor") ?? "cron";
    if (actor !== "cron") throw new HttpError(403, "forbidden", "service token may only act as cron");
    return { role: "cron", subject: "service", actor: "cron" };
  }

  // A user JWT: let Supabase Auth verify signature + expiry.
  const { data, error } = await anonWithJwt(jwt).auth.getUser(jwt);
  if (error || !data.user) throw new HttpError(401, "unauthorized", "invalid or expired session");
  const meta = (data.user.app_metadata ?? {}) as Record<string, unknown>;
  const claimed = typeof meta.twinos_role === "string" ? meta.twinos_role : "dashboard";
  const role: Role = claimed === "jack" ? "jack" : "dashboard";
  return { role, subject: data.user.id, actor: role };
}

/** A Mini App session acts as Jack: initData proved the Telegram id at mint. */
/**
 * The Mini App's `tma.` session. The gateway only admits JWTs, so the app
 * sends the anon JWT on Authorization and the session in x-twinos-session;
 * a `tma.` bearer is still read for routes deployed without the gateway check.
 */
export function miniAppSession(req: Request): string {
  const header = normalise(req.headers.get("x-twinos-session"));
  if (header.startsWith("tma.")) return header;
  const token = bearer(req);
  return token.startsWith("tma.") ? token : "";
}

async function callerFromMiniApp(token: string): Promise<Caller> {
  const { user_id } = await verifySession(token, Deno.env.get("TWINOS_OPS_BOT_TOKEN") ?? "");
  const jack = await setting(SETTING_KEYS.jackTelegramId);
  if (!jack || String(user_id) !== jack) throw new HttpError(403, "forbidden", "not Jack's session");
  return { role: "jack", subject: `tg:${user_id}`, actor: "jack" };
}

/** Resolve the caller or throw 401. */
export async function authenticate(req: Request): Promise<Caller> {
  // `await` on every branch, so a rejected callerFromKey/callerFromJwt surfaces
  // here rather than as an unhandled rejection, and so the stack points at the
  // caller that asked.
  const key = apiKeyFrom(req);
  if (key) return await callerFromKey(key);
  const session = miniAppSession(req);
  if (session) return await callerFromMiniApp(session);
  const token = bearer(req);
  if (!token) throw new HttpError(401, "unauthorized", "no bearer token");
  return await callerFromJwt(req, token);
}

/**
 * Shared-secret guard for webhooks that cannot carry a key (TradingView,
 * Telegram). `expected` is derived or read from env; never logged.
 */
export function requireSecret(presented: string, expected: string, who: string): void {
  if (!expected) throw new HttpError(503, "not_configured", `${who} secret is not configured`);
  if (!presented || !safeEqual(normalise(presented), expected)) {
    throw new HttpError(401, "unauthorized", `${who} secret mismatch`);
  }
}
