# Lorcana Collection Manager — Admin & User Guide

Disney Lorcana TCG card database, collection manager, deck builder, and tournament
match log, running on the ODIN k3s cluster with Claude integration via odin-mcp.

*Last updated 2026-08-19. Source of truth is always the repo at
`~/Projects/ODIN/lorcana` (this app) and `~/Projects/ODIN/odin-mcp` (Claude tools).*

---

## Contents

1. [System overview](#1-system-overview)
2. [Quick reference](#2-quick-reference)
3. [Setup & first-time install](#3-setup--first-time-install)
4. [Configuration reference](#4-configuration-reference)
5. [Redeployment options](#5-redeployment-options)
6. [Scheduled jobs & data refresh](#6-scheduled-jobs--data-refresh)
7. [Database administration](#7-database-administration)
8. [Troubleshooting](#8-troubleshooting)
9. [Web UI user guide](#9-web-ui-user-guide)
10. [Claude / MCP tools](#10-claude--mcp-tools)
11. [API endpoint reference](#11-api-endpoint-reference)

---

## 1. System overview

```mermaid
flowchart LR
    subgraph clients [Clients]
        B[Browser]
        C[Claude via odin-mcp<br/>:30720]
        P[ntfy phone app]
    end
    subgraph k3s [k3s cluster]
        subgraph ns [namespace: lorcana]
            W[lorcana-web<br/>nginx + React SPA<br/>NodePort 30710]
            A[lorcana-api<br/>FastAPI :8000<br/>ClusterIP only]
            CJ1[CronJob: price-refresh<br/>nightly 05:00 PT]
            CJ2[CronJob: daily-brief<br/>08:00 PT]
            CJ3[CronJobs: backup 02:00 · asks 05:30 · snapshot 06:00 · news 07:30]
            J1[Job: migrate<br/>run by apply.sh]
            J2[Jobs: seed · rules-seed<br/>manual]
        end
        subgraph op [namespace: odin-prime]
            PG[(PostgreSQL<br/>db: lorcana)]
        end
    end
    L[Lorcast API<br/>api.lorcast.com]
    N[ntfy.sh topic]

    B -->|http :30710| W
    C -->|http :30710 /api| W
    W -->|/api/ proxy| A
    A --> PG
    J1 --> PG
    J2 -->|seed catalog| L
    J2 --> PG
    CJ1 -->|prices| L
    CJ1 --> PG
    CJ2 --> PG
    CJ2 -->|push| N
    N --> P
```

**Key design points:**

- **Single entry point.** Only the web pod exposes a NodePort (**30710**). The
  browser, odin-mcp, and anything else all reach the API through nginx's
  same-origin `/api/` proxy. The API service is ClusterIP-only — never exposed
  directly. There is **no authentication** on the API; the security boundary is
  the LAN + cluster.
- **Shared PostgreSQL.** Database `lorcana` (owner role `lorcana`) lives on the
  shared odin-prime PostgreSQL (`postgresql.odin-prime.svc.cluster.local:5432`),
  browsable via pgAdmin at `:30880`.
- **Catalog from Lorcast.** The card catalog is seeded/refreshed from the
  [Lorcast API](https://lorcast.com/docs/api). Collection counts come from
  Dreamborn.ink scanner exports. **Core Constructed legality does NOT come from
  Lorcast** — Lorcast's `legalities` was verified stale (2026-08-05, and again
  2026-11-05: it read `"core": "legal"` two days after My Adventure Book was
  banned); we own the truth in `sets.core_legal` + `banned_cards`
  (see [§7.3](#73-core-legality-rotation--bans)).
- **Free-copy allocation.** Decks marked *in use* ("built") allocate their
  physical copies. Everything that answers "can I build this?" uses
  `free = owned − allocated_to_other_built_decks`, computed inline in SQL — so
  two built decks can never silently claim the same copies.

### Repo layout

```
lorcana/
├── api/            FastAPI app (Dockerfile, app/{main,config,db}.py)
│   └── app/
│       ├── routers/    cards, collection, imports, decks, matchlog (+ duels), stats, sim, brief, market, rules
│       ├── services/   importer, matching, deck_import, snapshots, brief
│       ├── jobs/       seed_catalog, refresh_prices, fetch_asks, snapshot_collection, fetch_news, daily_brief, seed_rules, lorcast (client)
│       └── tests/      in-image parser tests (runnable in-pod)
├── web/            React 18 + Vite + TypeScript SPA, nginx serving + /api proxy
├── db/migrations/  000–036 idempotent SQL migrations
├── deploy/         k8s manifests + apply.sh (namespace, secrets, jobs, cronjobs)
└── docs/           this guide · SIM_ENGINE_HANDOFF.md (cross-session contract)
                    · CLAUDE_DESKTOP_MCP_GUIDE.md (paste into Desktop projects)
```

---

## 2. Quick reference

| Thing | Value |
|---|---|
| Web UI / API entry | `http://jason-holt-blade-18-rz09-0484.local:30710` (API under `/api`) |
| Health check | `GET http://jason-holt-blade-18-rz09-0484.local:30710/api/health` |
| pgAdmin | `http://jason-holt-blade-18-rz09-0484.local:30880` |
| MCP server (Claude) | `http://jason-holt-blade-18-rz09-0484.local:30720/mcp` (odin-mcp, HTTP transport) |
| Namespace | `lorcana` (Postgres in `odin-prime`) |
| Database | `lorcana` @ `postgresql.odin-prime.svc.cluster.local:5432`, role `lorcana` |
| Container registry | `localhost:30500` |
| API image | `localhost:30500/lorcana/api:fastapi-YYYYMMDD` |
| Web image | `localhost:30500/lorcana/web:nginx-YYYYMMDD` |
| Secrets | `lorcana-db` (DATABASE_URL, PGPASSWORD), `lorcana-ntfy` (LORCANA_NTFY_URL, optional) |
| CronJobs (all PT, explicit `timeZone`) | `lorcana-db-backup` (02:00), `lorcana-price-refresh` (05:00), `lorcana-collection-snapshot` (06:00), `lorcana-news-fetch` (07:30), `lorcana-daily-brief` (08:00) |
| Manual jobs | `lorcana-seed` (catalog refresh), `lorcana-migrate` (run by apply.sh) |
| Deploy script | `./deploy/apply.sh` |
| ntfy topic URL backup | `~/Projects/secrets/lorcana.ntfy.url.s` (never committed) |
| Grafana dashboard | `http://jason-holt-blade-18-rz09-0484.local:31495/d/lorcana-collection/` (grafana-gitops; datasource `postgres-lorcana` via READ-ONLY role `lorcana_grafana`, password in monitoring Secret `grafana-postgres-lorcana-credentials`). Branded v23: logo header panel loads `/brand/lorcana-logo-sm.png` from the web pod, gold/parchment styling, official per-ink colors on the pivoted copies-by-ink panel, gold foils line on the size chart (from `total_foil`, mig 031), stacked per-set value timeseries (sliced from each snapshot's stored per-set breakdown since v22 — always sums to the total panel; the old today's-quantities × `price_history` form over-valued the past) with series labels rank-prefixed `01 ·`… so the most valuable set stacks at the bottom (v23 — Grafana's long→wide conversion ALPHABETIZES series by label and ignores SQL row order; the label prefix is the only stacking control — and that panel is COMPOSITION only: each band rides on the bands below, so per-set trends are not readable from it, which is what prompted the market-trends row), market-trends row (v25–27, directly under the stack): three indexed line panels + a bar gauge — set market index (sum of every card's price per set, holdings-independent, indexed to 100 at range start; baseline coverage-guarded to the set's first day with ≥0.8× its max priced-card count so a thin presale listing can't corrupt it; dollar-weighted, so it's largely a chase-market index; set 14's 46-index release-week crash is real, 242/242 cards priced from day one), my-cards market index (today's quantities as a FIXED basket back-priced through `price_history` — buys/openings never move it, unlike the stack; baskets under $10 hidden because a $0.05 tick on a $0.40 basket reads as a 12% swing), typical-card index (interquartile mean of each set's middle 50% — the raw median is degenerate here: the median card is a penny-quantized bulk common, set 9's median took 3 distinct values in 69 days; the IQ mean averages ~120 cards and moves continuously), and average-value-per-card bar gauge (LEVEL not trend: set value ÷ printing count at current prices; an indexed per-card average is pixel-identical to the market index because the ÷N cancels out of the index — don't add one; priceless sets hidden until Lorcast lists them), market signals as a SPLIT pair (mig 032 tables, §6.3): a CI-only timeseries (per-set median, trigger lines at 0.90 dip / 1.10 momentum) beside a sealed-premium bar gauge (latest price ÷ MSRP per SKU; green ≈ MSRP, yellow ≥1.15, red ≥2) — one merged chart failed twice because daily CI lines in 0.85–1.15 and sparse 1.4–6× sealed levels can't share an axis, Top 20 cards by value with colored per-finish `Δ N` / `Δ ✦` columns (each holding's value change between the two latest daily price snapshots, split normal vs foil — a combined Δ let opposite moves cancel invisibly) plus `✦×` foil-premium ratio (purple 2+ = collector-priced), unit-percent `Δ %` columns (scale-free comparisons), and `Mv N`/`Mv ✦` liquidity proxies (nights of the last ~30 the finish's price moved; TCGplayer market price only ticks on sales, so red single digits = illiquid/stale pricing — true sales counts aren't in Lorcast), "how to read" text headers above the data-quality/movers/Top-20 tables (column meanings + the single-glance takeaway, v18), price data-quality panel (ticks the §6.1 outlier guard flagged, raw vs kept), 7d Core-sets movers table (finish split + CI — normal outrunning foil = play demand), "TCG market context" row (indexed sealed benchmarks per game + collection value line; indexed publisher equities — v20), Fan Content credit footer panel (keep it). JSON in grafana-gitops-live repo; deploy via that repo's `./deploy-lorcana.sh`, which updates BOTH layers: the `grafana-dashboards-shared` ConfigMap (boot-time source of truth — an init-dashboards initContainer copies it over the PVC on every pod start) AND the live PVC file via `kubectl cp -c grafana` (immediate, ~30s rescan). `kubectl cp` alone reverts on the next pod restart — that's how the 2026-09-11 reboot rolled the dashboard back to v1. |

**Most common operations, one-liners:**

```bash
# Full deploy (idempotent: secret if missing, bootstrap if missing, migrations, rollout)
./deploy/apply.sh

# Refresh card catalog after a new set release
kubectl -n lorcana delete job lorcana-seed --ignore-not-found
kubectl apply -f deploy/jobs/seed-job.yaml
kubectl -n lorcana logs -f job/lorcana-seed

# Run the price refresh right now (don't wait for tonight)
kubectl -n lorcana create job --from=cronjob/lorcana-price-refresh price-refresh-manual

# Send today's brief right now
kubectl -n lorcana create job --from=cronjob/lorcana-daily-brief brief-manual

# Tail API logs
kubectl -n lorcana logs -f deploy/lorcana-api
```

---

## 3. Setup & first-time install

### 3.1 Prerequisites

- k3s cluster with the local registry at `localhost:30500` and the odin-prime
  PostgreSQL deployment running (`kubectl -n odin-prime get deploy postgresql`).
- `buildah` on the build host; `kubectl` with cluster admin.
- Nothing else — the app has no external dependencies beyond Lorcast (catalog
  seeding) and optionally ntfy.sh (push).

### 3.2 Build & push images

```bash
cd ~/Projects/ODIN/lorcana

buildah bud --format docker -t localhost:30500/lorcana/api:fastapi-YYYYMMDD api/
buildah push --tls-verify=false localhost:30500/lorcana/api:fastapi-YYYYMMDD

buildah bud --format docker -t localhost:30500/lorcana/web:nginx-YYYYMMDD web/
buildah push --tls-verify=false localhost:30500/lorcana/web:nginx-YYYYMMDD
```

Then set the new tags in the manifests. **The API tag appears in EIGHT
files** (the deployment plus every job that runs `python -m app.jobs.*`;
count grew 2026-09-04/08). `deploy/release.sh` DERIVES this set
(`grep -rl 'lorcana/api:' api jobs`) since 2026-09-08, after its hardcoded
list went stale twice in five days — manual sed bumps must still cover all
eight:

- `deploy/api/deployment.yaml`
- `deploy/jobs/seed-job.yaml`
- `deploy/jobs/rules-seed-job.yaml`
- `deploy/jobs/price-refresh-cronjob.yaml`
- `deploy/jobs/ask-fetch-cronjob.yaml`
- `deploy/jobs/daily-brief-cronjob.yaml`
- `deploy/jobs/news-fetch-cronjob.yaml`
- `deploy/jobs/collection-snapshot-cronjob.yaml`

(`db-backup-cronjob.yaml` uses the odin-prime postgres image, not the API
image.) The web tag appears only in `deploy/web/deployment.yaml`. **Never
reuse a tag** — `imagePullPolicy: IfNotPresent` means a reused tag silently
runs the node's cached image; use date + session-distinct suffixes.

### 3.3 Run apply.sh

```bash
./deploy/apply.sh
```

What it does, in order (all idempotent — safe to re-run any time):

1. **Namespace** — applies `deploy/namespace.yaml` (namespace `lorcana`).
2. **Secret `lorcana-db`** — created **only if missing**. Password comes from
   `$LORCANA_DB_PASSWORD` if set, else `openssl rand -hex 24`. Writes two keys:
   `DATABASE_URL` (full psycopg URL) and `PGPASSWORD` (for the migrate job's
   psql). An existing secret is never touched — the password is stable across
   redeployments.
3. **One-time DB bootstrap** — if database `lorcana` doesn't exist on the
   odin-prime Postgres, pipes `db/migrations/000_role_db.sql` into `psql` via
   `kubectl exec` (creates role + database; also re-syncs the role password to
   the secret's value when re-run).
4. **`kubectl apply -k .`** — deployments, services, and both CronJobs via
   kustomize.
5. **Migrations ConfigMap** — recreates `lorcana-migrations` from
   `db/migrations/0*.sql`, **excluding** `000_role_db.sql` (that one is
   admin-only and already handled in step 3).
6. **Migrate Job** — deletes any old `lorcana-migrate` job, applies
   `jobs/migrate-job.yaml`, waits up to 120 s for completion. All migrations
   001+ are `IF NOT EXISTS`-idempotent and re-applied on every deploy. On
   failure the script prints the last 50 log lines and exits nonzero.
7. **Rollouts** — waits for `lorcana-api` then `lorcana-web`.

### 3.4 Seed the catalog

The migrate job creates empty tables; the catalog comes from Lorcast:

```bash
kubectl -n lorcana delete job lorcana-seed --ignore-not-found
kubectl apply -f deploy/jobs/seed-job.yaml
kubectl -n lorcana logs -f job/lorcana-seed
```

The seed upserts all sets and every card print (name, version, cost, ink(s),
inkwell, type, classifications, keywords, body/flavor text, strength, willpower,
lore, **move_cost** for locations, rarity, images, prices, legalities, raw
JSON). It also auto-creates three `set_aliases` per set (lowercased code,
numeric form, lowercased name) for the Dreamborn importer. Idempotent — rerun
freely, and rerun **after every new set release** (see §6.3).

### 3.5 Import your collection

Export from the Dreamborn.ink scanner app and upload on the **Upload** page
(see §9.4). First upload: use **Replace** mode with **Preview (dry run)** first.

### 3.6 Optional: daily brief push (ntfy)

Without the `lorcana-ntfy` secret, the 8am brief is log-only (visible in Loki
and pod logs). To get it on your phone:

```bash
URL="https://ntfy.sh/odin-lorcana-$(openssl rand -hex 8)"
echo "$URL" > ~/Projects/secrets/lorcana.ntfy.url.s
kubectl -n lorcana create secret generic lorcana-ntfy --from-literal=LORCANA_NTFY_URL="$URL"
```

Then subscribe to the topic in the ntfy phone app. The topic name **is** the
password (public ntfy.sh), so it must be unguessable and never committed. The
CronJob references the secret with `optional: true`, so its absence is fine.
Rotation = same three commands with a fresh random suffix, then delete the old
secret first (`kubectl -n lorcana delete secret lorcana-ntfy`) and re-subscribe
on the phone.

---

## 4. Configuration reference

### 4.1 API environment variables (`api/app/config.py`)

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql://lorcana:lorcana@localhost:5432/lorcana` | psycopg3 pool (min 1 / max 5 connections). In-cluster value comes from the `lorcana-db` secret. |
| `LORCAST_BASE` | `https://api.lorcast.com/v0` | Lorcast API base for seed/price jobs. |
| `LORCAST_DELAY_S` | `0.25` | Politeness sleep before every Lorcast request. |
| `LORCANA_NTFY_URL` | *(unset)* | Read by `daily_brief` only. Unset ⇒ log-only brief. |
| `LORCANA_HOME_LAT` / `LORCANA_HOME_LON` | *(unset)* | Home coords for nearest-first venue sorting. Env-only by design (privacy — set in the `lorcana-db` secret, never in the repo). Unset ⇒ venues sort A-Z. |
| `LORCANA_NEXT_ROTATION` | *(unset)* | Next Core rotation date (ISO). Set when announced; the brief shows a countdown (⚠ inside 90 days). |
| `LORCANA_CR_URL` | *(unset)* | Pin a specific Comprehensive Rules PDF for the rules-seed job. Unset ⇒ the job discovers the current link from the official resources page. |
| `LORCANA_CR_RESOURCES_URL` | disneylorcana.com resources page | Where the rules-seed job discovers the current CR PDF link. |
| `LORCANA_WEEKLY_BUDGET_USD` | `0.60` | Market signals: what a playable single is worth per remaining week of its set's Core life. Ceiling = budget × weeks left. |
| `LORCANA_ROTATION_HORIZON_YEARS` | `2` | Market signals FALLBACK only (since mig 035): `sets.rotation_est` drives the ceiling and $/legal-week when set; this release+horizon estimate covers core-legal sets without one. |

### 4.2 Kubernetes secrets

| Secret | Keys | Created by | Notes |
|---|---|---|---|
| `lorcana-db` | `DATABASE_URL`, `PGPASSWORD` | `apply.sh` (once) | Password only lives here; `secret.example.yaml` is a template, never the real thing. API + all jobs use `envFrom`. |
| `lorcana-ntfy` | `LORCANA_NTFY_URL` | manual (§3.6) | Optional. Topic URL also backed up at `~/Projects/secrets/lorcana.ntfy.url.s`. |

### 4.3 Resources & probes

| Workload | Requests | Limits | Probes |
|---|---|---|---|
| lorcana-api | 50m / 128Mi | 500m / 256Mi | readiness+liveness `GET /api/health:8000` (runs `SELECT 1`) |
| lorcana-web | 25m / 32Mi | 250m / 128Mi | readiness+liveness `GET /:80` |
| migrate / brief jobs | 25m / 32–64Mi | 250m / 128Mi | — |
| seed / price jobs | 50m / 128Mi | 500m / 256Mi | — |

### 4.4 nginx proxy (`web/nginx.conf`)

- `location /api/` → `http://lorcana-api.lorcana.svc.cluster.local:8000`, using
  a **variable proxy_pass with `resolver 10.43.0.10`** so nginx starts even if
  the API is down (you get a 502 instead of a crashloop).
- `client_max_body_size 10m` — matches the API's 10 MiB import cap; raise both
  together or not at all.
- `proxy_read_timeout 120s` (imports can be slow), SPA fallback to
  `/index.html`, 30-day immutable caching on `/assets/`.

### 4.5 MCP side (odin-mcp)

- `ODIN_LORCANA_URL` (default `http://$ODIN_NODE:30710`, node default
  `jason-holt-blade-18-rz09-0484.local`) — the MCP talks to the same NodePort/nginx proxy as the
  browser. No separate credentials.
- Lorcana tools live in one file:
  `odin-mcp/odin_mcp/tools/lorcana.py`. Deploying a change = rebuild odin-mcp
  image (`localhost:30500/odin/odin-mcp:http-YYYYMMDD`), bump the tag in
  `odin-mcp/deploy/manifests.yaml`, `kubectl apply` (see odin-mcp README).

---

## 5. Redeployment options

Pick the smallest hammer:

| Change | What to do |
|---|---|
| **API code** (`api/app/**`) | Build+push new api image → bump tag in **all six** files (§3.2) → `kubectl apply -f deploy/api/deployment.yaml` (or full `apply.sh`). CronJobs pick the new tag up on their next run. |
| **Web UI** (`web/src/**`) | Build+push new web image → bump tag in `deploy/web/deployment.yaml` → `kubectl apply -f deploy/web/deployment.yaml`. Hard-refresh the browser (assets are content-hashed, `index.html` is not cached). |
| **New migration** (`db/migrations/NNN_*.sql`) | Write it idempotent (`IF NOT EXISTS` / guarded `UPDATE`) → `./deploy/apply.sh` (steps 5–6 rebuild the ConfigMap and rerun the migrate job). No image rebuild needed. |
| **Schedule / job spec** | Edit the yaml → `kubectl apply -k deploy/` (or `apply.sh`). |
| **MCP tool change** | See §4.5 — separate repo, separate image, separate deploy. |
| **Everything / not sure** | `./deploy/apply.sh` — it is fully idempotent. |
| **Roll back** | Set the previous image tag back in the yaml and `kubectl apply` it. Old tags stay in the registry. Migrations are forward-only — write a new compensating migration rather than editing an applied one. |

**Restart without redeploy** (e.g. to clear a wedged DB pool):
`kubectl -n lorcana rollout restart deploy/lorcana-api`.

**Local web development:** `cd web && npm install && npm run dev` — the Vite dev
server proxies `/api` to the deployed NodePort, so you develop the UI against
real data without running the API locally.

---

## 6. Scheduled jobs & data refresh

### 6.1 CronJob: `lorcana-price-refresh` — nightly 05:00 PT

Runs `python -m app.jobs.refresh_prices`. Updates `price_usd`,
`price_usd_foil`, `legalities`, `raw` on existing cards **and appends one
`price_history` row per card**. It updates only — a brand-new card is skipped
until the seed job has inserted it.

**Outlier guard** (2026-09-08): each finish's tick is checked against its
trailing 7-day median (suspects excluded) and 30-day liquidity. Suspect =
ratio >10× or <0.1× always, or >2.5× / <0.4× while the card moved <15 of 30
nights (a LIQUID card moving 2.5× is a real event and passes — e.g. the
Mickey-foil rally). Suspect ticks are still written to `price_history` (raw,
append-only truth) with `suspect_normal`/`suspect_foil` flags (mig 034) but
do NOT update `cards.price_usd*`; movers/CI/deltas skip them; the Grafana
data-quality panel lists them. Self-healing: after ~a week of a consistent
new value the clean 7-day window empties (<3 obs) and the new level is
accepted — a genuine crash is quarantined ~7 days, never lost. First catch:
P1/4 Cruella foil $1250→$0.25 (5000× product-mapping glitch, flagged
2026-09-05..08 in mig 034; catalog price restored to the last clean tick).
Round 2 (same day): a third tier holds >±20% single-night moves on
big-ticket cards (7d median > $100) for ONE night — a second
consecutive night within 15% confirms the move and it's accepted
(the hold night stays flagged in history); the hard >10×/<0.1× tier
is never confirmable. Rules live in `_suspect()` in refresh_prices.py.

The brief's *price movers* section needs **at least two** history snapshots per
card, so it stays empty until the second nightly run after setup. (The first
snapshot was seeded manually 2026-08-06.)

Price history also powers **Stats-page trends**: `GET /stats/value-history`
(today's collection valued at each daily snapshot) and
`GET /stats/movers?days=30|90` (top owned-card gainers/losers; falls back to
the oldest snapshot while history is shorter than the window), plus per-card
sparklines on card detail (`price_history` in the card payload).

### 6.2 CronJob: `lorcana-news-fetch` — daily 07:30 PT

Runs `python -m app.jobs.fetch_news`, half an hour before the brief so fresh
items land in the morning push. Four sources (regex-parsed, no headless
browser): the official
[disneylorcana.com news page](https://www.disneylorcana.com/en-US/news)
(Ravensburger; server-rendered Nuxt markup) plus three RSS feeds through one
generic `make_rss_parser(source, category, guard)` — ComicBook.com's
[Disney Lorcana tag feed](https://comicbook.com/tag/disney-lorcana/feed/)
(added 2026-08-30, guard ON), lorcanaplayer.com (added 2026-09-16, guard
OFF — single-topic site whose headlines omit "Lorcana"), and lorcana.gg
(added 2026-09-16, guard ON and LOAD-BEARING: their feed carries off-topic
sponsored spam — casino posts were observed — and only items whose
title/categories mention Lorcana pass). The hobby feeds were added after a
quiet fortnight showed official+ComicBook alone miss spoiler-season
coverage: the first fetch landed 11 items including Sep 9 championship
news. Canonical URL with query strings stripped is the dedup key; category
shows as the outlet name on the brief. Upserts into `news_items`: title, category
(News / Gameplay / … or the outlet name), summary, image, published date.
The URL is the identity; refetches update text in place, `first_seen_at` is
set once. Parser tests (fixture-based, no network):
`kubectl -n lorcana exec deploy/lorcana-api -- python -m app.tests.test_fetch_news`.

- The brief JSON carries the latest 8 items with an `is_new` flag
  (`first_seen_at` within 36 h); the **text push and MCP brief list only new
  items**, so unchanged news doesn't repeat every morning. The web Brief page
  shows all 8 with NEW badges.
- The job **fails loudly if a 200 page parses to zero items** — that means a
  site redesign broke the selectors; fix the regexes in
  `api/app/jobs/fetch_news.py` (`CARD_RE` / `FIELD_RES`).
- To add another official channel, append a `(name, url, parser)` tuple to
  `SOURCES` in the same file.
- Manual run: `kubectl -n lorcana create job --from=cronjob/lorcana-news-fetch news-manual`.

**Enrichment (mig 014):** items whose title/summary matches rotation, banlist,
errata, or release-notes keywords get `signal='rules'` and their article body
fetched once (capped 12k chars, stored in `news_items.body`). The job also
diffs Lorcast's set list against ours — an unknown set becomes a synthetic
`signal='new-set'` item saying "run the seed job" (keyword-free, so a new-set
announcement is never missed). Signal items lead the news list for 7 days,
carry ⚠ RULES / ⚠ NEW SET badges on the web brief, and get a ⚠ prefix in the
ntfy push.

### 6.3 CronJob: `lorcana-daily-brief` — daily 08:00 PT

Runs `python -m app.jobs.daily_brief`: builds the brief (tonight's league from
the venue registry, week schedule, last-event recap + "one change" reminder,
local meta from last 5 events, dead-card watch, price movers ≥ $0.50 on owned
cards, market signals, collection totals), prints it to logs (→ Loki), and
pushes to ntfy if the secret exists. Same content as `GET /api/brief`, the
**Brief** web page, and the `lorcana_brief` MCP tool.

**Market signals** (added 2026-09-03) distinguish "sealed is scalped" from
"the card is actually in demand" by reading two ratios against each other:

- **SP (sealed premium)** = hand-logged sealed price ÷ MSRP — speculation and
  supply. Logged via `lorcana_sealed_price` or `POST /api/market/sealed/{id}/obs`.
- **CI (competitive index)** = a want-list single's price ÷ its own 30-day
  `price_history` average (needs ≥5 snapshots) — play demand. "Want-list" =
  manual want-list entries ∪ the deck-derived shopping list (wanted decks'
  shortfall, minus skips). Chase printings (Enchanted/Epic/Iconic/Illustrious)
  on a want list get per-card triggers, ask fetching, and movers coverage
  but are EXCLUDED from the set-CI MEDIAN (2026-09-16) — the median is the
  play-demand leg of the quadrant, and chase cards ride the collector
  clock; watching them must not drift it. A want list can be pure market instrumentation
  with no purchase intent — list #4 "Emerald/Steel missing (market watch)"
  (E/S singles across Core sets 9–13 plus set-9 SR+ backfill targets, ~200
  cards as of 2026-09-16; chase-print watching lives on list #5 "Chase
  targets" — its cards get per-card signals but, per the median guard, never
  the set-CI leg; chase
  prints excluded as collector-driven; created 2026-09-03 for sets 11+13,
  extended 2026-09-05 to the whole rotation) gives every Core set a CI
  median — the per-set lines on the Grafana market panel and the quadrants'
  CI legs are data-driven off this membership, so widening the watch is just
  adding cards to any list or flagging a deck wanted (no dashboard edit).
  Momentum triggers in sets with no tracked sealed SKU treat sealed as
  "unknown/flat" — log a sealed price for that set to sharpen them.

Per sealed SKU the brief emits a 2×2 quadrant (set CI = median of that set's
tracked singles): SP≥1.15 with CI flat = **scalped** (buy singles, ignore
sealed); both rising = **hot** (buy your singles today); SP near MSRP with CI
rising = **sealed value** (the rare good sealed buy); both flat = quiet. Per
single it fires 🛒 **buy** (price crossed under its ceiling = weekly budget ×
weeks of Core left — from `sets.rotation_est` (mig 035) when set, else
release + horizon), ↗ **momentum** (CI ≥ 1.10 while the set's sealed premium
is flat week-over-week — players, not bots), ▼ **dip** (CI ≤ 0.90 — typical
in the 3–6 weeks after a new set drops), or 🔥 **hot-set** (CI and SP both
moving — demand real but priced in). CI triggers need a 30-day average ≥ $1 —
a $0.04→$0.05 tick is a 25% "move" on a bulk common, not demand (floor added
same day after penny commons flooded the first live run). Thresholds are
constants at the top of `api/app/services/brief.py`; budget/horizon knobs are
env vars (§4.1).

All CronJobs carry an explicit `timeZone: America/Los_Angeles` (added
2026-08-18 after discovering the controller was interpreting bare schedules
in host-local time, which had the brief firing at 15:00 instead of 08:00) —
schedules are written in PT and are DST-stable. Both CronJobs use
`concurrencyPolicy: Forbid`.

### 6.4 CronJob: `lorcana-collection-snapshot` — daily 06:00 PT

Runs `python -m app.jobs.snapshot_collection`: appends one
`collection_snapshots` row — total copies, unique cards, foil copies
(`total_foil`, mig 031), value, and
rarity/ink/set/type/cost breakdowns (JSONB) — an hour after the price
refresh, so each day's snapshot values the collection at that morning's
prices. Idempotent per day. A second snapshot (`source='import'`) is written
by every real (non-dry-run) upload at its exact timestamp, so upload jumps
chart where they actually happened. Feeds the Stats page's "Collection over
time" panel (`GET /stats/snapshots`). Historical totals were backfilled from
the `imports` audit trail (mig 020) — those rows have no value/breakdown and
the charts skip them for the metrics they lack.

### 6.5 CronJob: `lorcana-db-backup` — nightly 02:00 PT

`pg_dump -Fc` with verify-before-prune, local 30-day + Synology NAS 60-day
retention, and ntfy alert on failure — full detail and restore procedures in
§7.1.

### 6.1b CronJob: `lorcana-ask-fetch` — nightly 05:30 PT

Runs `python -m app.jobs.fetch_asks` (mig 036, 2026-09-08): fetches
TCGplayer's **median listed ask** + market price per finish from their public
`mpapi` pricepoints endpoint for owned + want-list cards carrying a
`tcgplayer_id` (~724 cards, 0.3s spacing) into `ask_history`. This is the
second price source: ask sitting **<0.7× market** = the sales-weighted
market price is stale-high, surfaced as ⚠ask-gap flags on card detail,
holdings, and movers (the flag ANNOTATES — CI is never silently altered).
The endpoint is UNDOCUMENTED: per the news-source rule, if it 403s or
changes shape the job exits loudly with instructions to REMOVE it — never
add auth/browser tricks. First run caught two real gaps (Zeus 10/193 foil
ask 0.43× market). Since 2026-09-12 the job also fetches each sealed SKU
with a `tcgplayer_id` (mig 040 — ids live IN the migration; add new SKUs'
ids there when TCGplayer lists them) into `sealed_price_obs` as
`tcgplayer-auto`, so sealed premiums move nightly. `lorcana_sealed_price`
hand-logging remains for unlisted SKUs (Hyperia pre-orders) and
spotted-in-store prices. The job's third pass (mig 041) captures the
cross-TCG **market benchmarks**: one sealed product per game via mpapi
(MTG Foundations in-print, Pokemon 151 ETB + OP-01 out-of-print,
Lorcana AotV box) and TCG publisher equities via Yahoo's keyless chart
JSON (HAS, NTDOY, 7832.T, 9766.T, and DIS labeled licensor-only — tiny Lorcana exposure, added 2026-09-16; stooq was JS-walled, and Ravensburger
is private — Lorcana has no ticker). Feeds the dashboard's "TCG market
context" row: everything indexed to 100 at range start, collection
value as the comparison line. Add/retire benchmarks in mig 041.

### 6.5b Job: `lorcana-rules-seed` — on demand

Runs `python -m app.jobs.seed_rules` (mig 033, 2026-09-04): downloads the
official **Comprehensive Rules PDF**, parses it into paragraph-numbered rules
(`1.3.4.1` …), section headings, and glossary terms, and replaces
`cr_paragraphs`/`cr_meta` in one transaction. Powers the **Rules** web page,
`GET /api/rules/*`, and the `lorcana_rules` MCP tool — every rules dispute
resolves to a paragraph citation, not an opinion.

```bash
kubectl -n lorcana delete job lorcana-rules-seed --ignore-not-found \
  && kubectl apply -f deploy/jobs/rules-seed-job.yaml
kubectl -n lorcana logs job/lorcana-rules-seed --tail=3   # expect "rules index loaded"
```

Details that matter:

- **The PDF URL is versioned per release** (`Comprehensive-Rules_2.2.0-EN.pdf`),
  so the job discovers the current link from the official resources page at run
  time; `LORCANA_CR_URL` pins one explicitly (§4.1).
- **When to rerun:** whenever a CR update ships — one comes with every main
  set (the news watcher's rules signal is the cue, and it's a step in the §6.6
  new-set runbook). Every rules response carries the loaded version plus a
  staleness verdict: `possibly_stale` fires when the newest *numbered* set
  released more than 30 days after the CR's effective date (grace window
  because a set's CR goes effective ~a week before the set; promo/format sets
  never carry CR updates and are excluded).
- **Copyright:** the CR text is ©Disney/Ravensburger. It lives ONLY in the
  database, indexed for personal reference through our own tools. Never commit
  extracted CR text to this public repo — the parser is code, the data is not.
- **Loud failure:** the parser sanity-checks the load (cover version parses,
  ≥400 rules, ≥80 glossary terms, no empty bodies) and refuses to replace the
  index with a suspect parse — a CR layout change fails the job rather than
  quietly serving garbage. pypdf's fontTools warnings in the job logs are
  cosmetic. The parser uses pypdf's default extraction mode deliberately:
  layout mode pads columns with spaces that land mid-word and corrupt the
  verbatim text.

### 6.6 Runbook: new set release

(last run: set 14 — Hyperia City, 2026-10-14, two days pre-release; next
up: set 15. Lessons that became permanent fixes that day: Lorcast ADDED
their own P4 — the seed crashed on sets_code_key until mig 044 retired our
odin_p4 rows and mig 038's inserts were gated; Ravensburger RENAMED the CR
PDF (CRUpdate_EN_Oct-2026.pdf) — discovery now anchors on the resources
page's "Comprehensive Rules" accordion + English label, filename-agnostic;
CR 2.3.0 moved the glossary to inline 'term: definition' lines and split
discard/ink/ready/stack into noun/verb dual entries — parser handles both
formats and suffixes colliding keys. Lorcast also gained a Q3
"Illumineer's Quest" set — data-driven surfaces picked it up with zero
changes.)

1. `kubectl -n lorcana delete job lorcana-seed --ignore-not-found && kubectl apply -f deploy/jobs/seed-job.yaml` — pulls the new set + cards
   (schema-free: classifications, keywords, images, and the numeric set alias
   all flow in). Safe to run during spoiler season for a partial catalog and
   re-run at release — the job is idempotent. Watch for the set to appear on
   Lorcast first: `curl -s https://api.lorcast.com/v0/sets`.
2. **Update the Core-legal window — the step that bites if forgotten.**
   `sets.core_legal` is hardcoded as `set_num BETWEEN 9 AND 14` in
   `db/migrations/009_core_legal_sets.sql`; until edited, every new-set card
   shows "⟳ Not Core legal" and deck validation flags it. Edit the range *in
   the migration itself* (migrations re-run on every `apply.sh`, so a manual
   `UPDATE` gets reverted), apply any announced rotation to the lower bound,
   then run `apply.sh` (§7.3).
3. If Dreamborn labels the new set unusually and imports report
   `unknown set '...'`, add an alias (§7.4).
4. Prices for the new cards appear after the next nightly price refresh (or run
   it manually, §2).
4a. **Promo waves Lorcast lacks** (the P4 case, 2026-09-11): follow mig
   038's pattern — ODIN-authored set + cards mirrored from their base
   printings with `base_card_id` links, `set_aliases` rows for the
   Dreamborn label, holdings seeded ON CONFLICT DO NOTHING so the next
   replace-scan owns the counts. Prices stay NULL until Lorcast adds the
   set (the nightly price job iterates Lorcast sets, so pickup is automatic
   only if their set code matches — otherwise migrate ids per the mig 038
   header). A promo whose BASE card is unreleased seeds from the card face
   with `base_card_id` NULL (mig 039, PD1/17 The Beanstalk): mig 038's
   backfill re-runs every apply.sh, so the link attaches automatically once
   the base set seeds. **Set-14 day for PD1/17 specifically**: after the
   seed, confirm the auto-link took, and correct the face-unknowns in mig
   039 against the published base card (lore, inkwell, body-text glyphs).
4b. **Rerun the rules-seed job** (§6.5b) once the set's CR update ships —
   Ravensburger publishes it about a week before release, and the news
   watcher's rules signal usually flags the announcement. The Rules
   page/API/MCP warn `possibly_stale` on their own 30 days after a new
   numbered set if this step is missed.
5. **Nothing else needs touching**: webui (set dropdown, four-bar completion
   panels, tag filter, deck building), Grafana (completion table sorts
   `set_num DESC`; per-set value timeseries), and all MCP tools are
   data-driven and pick the set up from the seed.
6. Optional polish: pull the new set's Article Header / Background art from
   the Ravensburger media guide (Set Assets section — Hyperia City is
   "coming soon" until near release) into `web/public/brand/` for a
   hero-banner refresh; record it in `ATTRIBUTION.md`.
7. **Sim engine (the sim session's side, the long pole)**: every playable new
   card needs an engine spec — the sim refuses decks holding unspecced cards.
   Any NEW keyword/mechanic needs engine support before its specs can be
   authored, so flag mechanics to the sim session as soon as spoilers reveal
   them. `lorcana_coverage_priority` ranks which cards to spec first from
   real deck/opponent usage. duels.ink log parsing keeps working immediately
   (name-based); replay validation and calibration wait on specs. Note early
   seeding cannot distort anyone's coverage numbers: the engine reads its own
   checked-in card snapshots (never this DB; new sets enter it only via a
   deliberate `snapshot_decks.py --sets N`), and the webui's per-card sim ✓/✗
   is a join against the engine-published `engine_coverage` manifest — newly
   seeded unspecced cards just show sim ✗, accurately.

---

## 7. Database administration

### 7.1 Access

```bash
# psql into the lorcana DB (password prompt: it's in the lorcana-db secret)
kubectl -n odin-prime exec -it deploy/postgresql -- psql -U lorcana -d lorcana

# read the app password
kubectl -n lorcana get secret lorcana-db -o jsonpath='{.data.PGPASSWORD}' | base64 -d
```

Or browse via pgAdmin at `:30880` (server: `postgresql.odin-prime.svc`, db
`lorcana`, role `lorcana`).

**Backups (automated):** the `lorcana-db-backup` CronJob
(`deploy/jobs/db-backup-cronjob.yaml`) runs nightly at 02:00 PT and writes a
compressed `pg_dump -Fc` to **`/mnt/lvm_k3s/backups/lorcana/`** on the host —
a hostPath outside every PVC/namespace lifecycle, so deleting k8s objects
cannot take the dumps with it. Each run verifies the dump (size + `pg_restore
--list` table count) *before* pruning anything, keeps 30 days, and pushes an
ntfy alert on failure (via the optional `lorcana-ntfy` secret). Run one now:

```bash
kubectl -n lorcana create job bk-now --from=cronjob/lorcana-db-backup
kubectl -n lorcana logs -f job/bk-now
```

**Restore** (verified 2026-08-17 — restores to identical row counts). To
inspect a dump or recover data without touching the live DB, restore into a
scratch database first:

```bash
DUMP=/mnt/lvm_k3s/backups/lorcana/lorcana-YYYYMMDD-HHMMSS.dump
kubectl -n odin-prime exec deploy/postgresql -- \
  psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE lorcana_restore_test"
kubectl -n odin-prime exec -i deploy/postgresql -- \
  pg_restore -U "$POSTGRES_USER" -d lorcana_restore_test --no-owner < "$DUMP"
# ...inspect / copy rows across, then:
kubectl -n odin-prime exec deploy/postgresql -- \
  psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE lorcana_restore_test"
```

Full disaster restore (replaces the live DB — scale the API down first):

```bash
kubectl -n lorcana scale deploy/lorcana-api --replicas=0
kubectl -n odin-prime exec -i deploy/postgresql -- \
  pg_restore -U "$POSTGRES_USER" -d lorcana --clean --if-exists --no-owner < "$DUMP"
kubectl -n lorcana scale deploy/lorcana-api --replicas=1
```

**Off-host copies (automatic):** after the local dump verifies, the same job
copies any new dumps to the Synology NAS (freya-syn1618, 192.168.1.26) at
**`/mnt/nas/odin-storage/k3s-backups/lorcana/`** via the NFS share already
mounted on the node — atomic tmp+rename copies, 60-day retention there (vs
30 local). The job checks `/proc/mounts` first: if the NAS export isn't
actually mounted it alerts and fails *visibly* instead of silently writing
to the local mountpoint directory — the local dump has already landed by
then, so a NAS outage never costs a backup. Disk-loss protection therefore
covers everything except simultaneous loss of both machines.

The catalog is always recoverable from Lorcast via the seed job; the
irreplaceable data is `collection`, `decks`/`deck_cards`, the match log
(`events`, `matches`, `games`, `observations`), `venues`, `imports`, and
`price_history`.

### 7.2 Schema at a glance

| Table | Purpose / key columns |
|---|---|
| `banned_cards` | Per-card bans (mig 046). PK `(card_id, format)`; `format` is core \| infinity \| coconut, only `core` is enforced. Folded into effective Core legality by `app/legality.py: core_legal_sql()` — see [§7.3](#73-core-legality-rotation--bans). |
| `sets` | Lorcast sets. `code` unique ('1'…'13', 'P1', 'P2', …), `set_num` (Dreamborn match key), **`core_legal`** (our rotation truth, mig 009), `rotation_est` (mig 035 — per-set rotation ESTIMATE driving cost/legal-week and the market ceiling; sets 9–12 → 2027-07-01, 13 → 2028-07-01; edit IN the migration). |
| `set_aliases` | Normalized Dreamborn set-label → set mapping. Auto-rows from seed + hand rows from mig 002. |
| `cards.base_card_id` | Promo→base link (mig 038): ODIN-authored promo rows (ids `odin_*` — Lorcast has no P4) mirror their base printing and link to it; backfilled across every promo set where exactly one STANDARD main-set name-match exists — chase printings are excluded from the match pool since 2026-09-15 (a Common + an Epic of the same name no longer count as ambiguous); still-ambiguous names stay NULL. **Buildability counts by printing GROUP** (`group_avail_sql()` in cards.py): deck own/free/allocated/slabbed and both want-list shortfall paths sum base + linked promos — a P4 Morph is a Morph for the 4-copy rule. Display counts (grid, card detail, stats) stay per-printing for collection fidelity. Deck matching and `find_card_printings` prefer base printings. If Lorcast later adds P4, migrate counts from the `odin_*` rows to the Lorcast `crd_*` rows and retire ours (mig 038 header). |
| `cards` | One row per print. `full_name` is GENERATED (`name - version`). Stats: `cost`, `inkwell`, `strength`, `willpower`, `lore`, `move_cost` (locations). `ink` = primary ink; `inks text[]` (mig 003) is what filters use (dual-ink, set 13+). Prices + `price_usd_foil`, `legalities` (Lorcast's — informational only), `raw` jsonb. Unique `(set_id, collector_number)`. |
| `collection` | `card_id` PK, `qty_normal`, `qty_foil`. Absolute counts. |
| `imports` | Audit of every upload incl. dry runs: sha256, mode, matched/unmatched rows (jsonb), summary — plus `note` (annotate uploads, e.g. "sealed winnings") and `diff` (per-card before→after, mig 019). |
| `decks` / `deck_cards` | `decks.name` unique; `in_use` (mig 008) drives copy allocation; `format` ∈ constructed/sealed (mig 011); `wanted` want-list flag (mig 013); `sim_only` opponent decks (mig 016); `strategy` archetype label (mig 022); provenance `created_source`/`updated_source` ∈ api/webui/mcp/scout (mig 004). `deck_cards.qty > 0`; the 4-copy rule is a UI/export warning, not a DB constraint. |
| `deck_events` | Deck lifecycle audit (mig 015): created/cloned/built/unbuilt/pool/scouted with reasons — answers "where did my copies go". Cascade-deletes with the deck — deletions survive in `deck_tombstones` instead. |
| `deck_tombstones` | One row per deleted deck (mig 029): name, metadata, and the FULL card list (jsonb) — a recoverable archive; the Decks page lists them under "deleted decks". |
| `graded_copies` | Collector grading lifecycle (mig 030): one row per PHYSICAL copy — status raw→submitted→graded, grader/cert/grade, declared value. Submitted/graded copies are excluded from every deck-building availability computation — free counts, buildable, want lists, AND the donor-pull math in mark-built (one shared `slabbed_count_sql()` fragment enforces it). Re-scans are safe: slabs aren't in the binder, so availability floors at 0 instead of going negative. |
| `deck_pool` | Sealed decks only (mig 011): the cards opened from packs, grows weekly in a league. Sealed decks validate/build against their pool, never the collection, and are excluded from `in_use` allocation. |
| `events` | One tournament night: date, venue (`venue_id` FK preferred; `store` text fallback), deck + version, rounds/players/entry, **`event_type`** ∈ sanctioned/practice/casual (mig 027 — keeps practice bot games out of filtered stats), post-event fields (`final_record`, `packs_won`, `promo`, `biggest_problem`, `one_change`). |
| `matches` / `games` | Per round: opponent, result CHECK ('2-0','2-1','1-2','0-2','1-0','0-1','DRAW','BYE' — single-game results for duels.ink, mig 024), opp inks + shape; per game: play/draw, won, `loss_mode` ('race','board','flood','screw','time','na'). Unique `(event_id, round)`. |
| `observations` | Attached to a match **xor** an event (CHECK). Kinds: `threat_card`, `tag`, `my_dead_card`, `my_mvp`, `never_drew`, `always_dead`. Feeds the cut list and brief. |
| `venues` | Stable `slug` (never delete — set `active=false`), display_name, coords (nearest-first sort from home), `event_night`/`event_time` (drives the brief's "tonight"). Seeded with 12 Bay Area stores (mig 006). |
| `price_history` | Append-only nightly snapshots per card (~3.2k rows/night) (mig 007). Feeds price movers, card-detail sparklines, and the market-signal CI. `suspect_normal`/`suspect_foil` (mig 034) mark outlier-guard flags — see §6.1. **Known schema gap** (noted 2026-09-08): no per-snapshot observation/sales count — verified Lorcast's payload carries only the price values, so a count column would be permanently NULL; the `mv` nights-moved proxy is the stand-in. Upgrade path if a TCGplayer API key is ever obtained: `cards.tcgplayer_id` (already stored in `raw`) joins to their volume/listing data — add columns to this table then, not before. |
| `cr_paragraphs` / `cr_meta` | Comprehensive Rules index (mig 033): paragraph-numbered rules + section titles + glossary terms with a generated tsvector (GIN) for full-text search; `cr_meta` stamps the loaded CR version/effective date for staleness detection. Loaded/replaced only by the rules-seed job (§6.5b); text is ©Disney — DB-only, never in the repo. |
| `collection_log` | Per-card count audit trail (mig 037): every change with source (import w/ import_id, or manual webui/mcp/api edit) + before/after per finish. Backfilled from stored import diffs (horizon 2026-08-04; diffs cap at 500 cards/import; pre-2026-09-10 manual edits unrecoverable). Written by the importer and the collection PUT. |
| `ask_history` | Nightly TCGplayer market + median-ask per finish for owned/want-list cards (mig 036, §6.1b). |
| `card_nicknames` | Agent-writable shorthand registry (mig 036): nick (uppercase) → printing; managed via `lorcana_nickname`, resolved in `lorcana_price_check`. |
| `market_benchmarks` / `market_benchmark_obs` | Cross-TCG context (mig 041): benchmark sealed products (tcgplayer_id) + publisher tickers, one nightly observation each from the ask-fetch job. Basket is migration-owned. |
| `sealed_products` / `sealed_price_obs` | Market signals (mig 032): sealed SKUs with MSRP + hand-logged price observations (no scrapeable sealed source exists; Lorcast prices singles only). Feeds the brief's Sealed Premium. Two SKU sources: the migration seeds three starters (their MSRPs live IN the migration — `ON CONFLICT` re-applies the file's value every apply.sh, so edit them there), while SKUs added at runtime (`lorcana_sealed_price` with `msrp` — the intended flow) are DB-authoritative and survive re-runs untouched. As of 2026-09-05 every Core set 9–13 has a tracked trove (13 also its booster box). |
| `news_items` | Official news scraped daily from disneylorcana.com (mig 010). `url` unique; `first_seen_at` drives the brief's NEW flag. |
| `collection_snapshots` | Daily + per-import collection state (migs 019/020/031): totals, value, `total_foil` (mig 031 — NULL before 2026-08-22, history not reconstructable), rarity/ink/set/type/cost breakdowns (JSONB). Backfilled rows (from `imports`) carry totals only. Feeds the Stats history charts, Grafana foils line, and (since dashboard v22) the by-set value stack — the `set` breakdown sums to `value_usd` exactly, which is what makes the two value panels agree. |
| `sim_results` / `sim_deck_runs` | Sim engine (migs 012/013/017/021, Lorcana-Sim repo): nightly matchup aggregates / per-deck runs with status, win rates, analysis JSONB. |
| `engine_coverage` | Which printings the sim engine plays faithfully (mig 018); published by the engine's export tool. |
| `duels_games` | The COMPLETE duels.ink ledger (mig 042, per docs/ODIN_duels_ledger_replay_handoff.md): one row per account game from the match-history CSV, keyed on duels `game_id`; PT play-date, result/end-reason/conceded_by, MMR, `opp_kind` (bot\|pvp_ranked\|pvp_casual), mono-ink as `opp_ink_2 NULL`, `is_trivial` (≤2 duels turns, excluded from rates), `match_row_id` link to logged rounds. Fixes the paste-per-game survivorship bias (wins captured 56%, losses 23% at discovery). `your_user_id` never stored; `opp_display_name` stays off shared surfaces. `duels_turns` is duels' own scale (≈ceil(T/2)) — never mix with ODIN T-numbers. |
| `deck_versions` | List snapshots (mig 042): sha1 of sorted (name,count); written by ledger import AND every deck save — overwrite-in-place no longer loses which list a historical match played. |
| `duels_deck_map` | duels deck-id → ODIN deck; seeded with the four verified mappings, importer reports unmapped ids. |
| `duels_replays` | duels-replay-v1 files (mig 043): raw gz in bytea (tiny, backed up nightly — deliberate deviation from the handoff's PVC idea) + parsed metrics jsonb (toss/mulligans/ink drops/quest:challenge/undos/per-card drawn-played-inked-stuck). Parser (`services/duels_replay.py`) honors the format's own `undone` flags, caps decompressed size, warns-not-fails on unknown types; bump `parse_version` + re-run to recompute from raw. Backfill worker `jobs/fetch_replays.py` runs BY HAND (`deploy/jobs/replay-fetch-job.yaml`) at 1 req/s with an identifying UA — /r/ is robots-allowed for ordinary clients, 403/429 aborts loudly, no CronJob until the first backfill proves out. Replays contain the opening hand + deck order: never on shared surfaces. Upload path: `POST /duels/import-replay` (raw gz). Cut-list gains the objective dead-card signal (stuck-in-hand by result) once replays exist. LIVE since 2026-09-20: full 77-replay backfill (0 failures), §4.5 acceptance replay matched every expected value exactly; two format facts learned live — undo frames come as `UNDO:<seq>` as well as `FREE_UNDO:<seq>`, and duels.ink 429s below 1 req/s (worker paces 10s, honors Retry-After, backs off; 403 still stops dead). ~8 rare log types remain warn-only (choice-only undos deliberately NOT counted as action undos). |
| `duels_game_logs` | Full duels.ink game logs (mig 025): raw text + parsed plays/quests/lore/impact/undo_counts per seat, plus **quarantine** (`corpus_excluded`/`exclude_reason`, mig 027) — logs whose own lore bookkeeping is inconsistent (duels.ink tracking bugs) stay stored but are skipped by the replay corpus. FKs SET NULL — deleting events/matches never destroys game data. |
| `replay_validations` | Engine replay verdicts per game per build (mig 026): ok/divergences — real games as regression tests. |

Allocation ("free copies") is **not** a view — it's inline SQL in
`api/app/routers/cards.py` and `decks.py`:
`allocated = Σ deck_cards.qty across in_use decks`, `free = max(0, owned − allocated_elsewhere)`.

### 7.3 Core legality: rotation + bans

A card is Core Constructed legal iff **its set is in rotation AND the card is
not banned**. One definition owns that sentence —
`app/legality.py: core_legal_sql()` — and every legality question in the app reads it:
the deck validator, the `?core=` filters, the deck-builder search, export, the
want list, stats, and the replay deck-filler. It is folded into the existing
`core_legal` flag on purpose: a caller that has never heard of bans still gets
the safe answer (illegal), where a separate `banned` flag would let any site
that forgot to check it treat a banned card as playable.

**Rotation** is `sets.core_legal`, set in migration `009_core_legal_sets.sql`
(currently `set_num BETWEEN 9 AND 14`). **At each annual rotation (next ~July
2027): edit the range in 009 and run `./deploy/apply.sh`.**

**Bans** are rows in `banned_cards` (migration `046_banned_cards.sql`), keyed
`(card_id, format)` with `banned_on`, `source_url` and `note`. Only
`format='core'` is enforced; `infinity` and `coconut` rows are recorded so the
list in the system matches the published one. **To record a new ban: add an
`INSERT … SELECT … FROM cards WHERE full_name = '…'` to 046 and run
`./deploy/apply.sh`.** Seeds match on `full_name`, not card id, because a ban
applies to the CARD — every printing of that name, including reprints seeded
later (migrations re-run on each apply, so a new printing picks up its ban
row). Lorcast will not tell you: it reported the 2026-11-03 ban as `legal`.

A ban is a **hard block**, not a flag: it lands in a deck's `validation`
warnings, so strict-mode writes (`POST /decks/import?strict=true`) refuse the
list outright, and the card drops out of the Core-legal card search before it
can be added.

Deck exports show both our verdict and Lorcast's (`lorcast_says`) for
contrast; trust ours. Each illegal card's `status` says which it is — a ban (with
date) or a rotated set.

**The brief calls out bans that touch your cards** (`services/brief.py`, key
`bans`). Two cases, deliberately different:

- **Sleeved** — the card sits in a built (`in_use`) *constructed* deck. Always
  reported, forever, because that deck is illegal until you pull the card.
  Sealed decks are exempt: they play whatever the packs held.
- **Loose copies only** — you own it but no built deck holds it. That is dead
  stock, not a task, so it is reported for `BAN_NEW_DAYS` (30) after
  `banned_on` and then drops off. Without that fade the line would become
  permanent furniture, since a ban never expires.

A ban you neither own nor have sleeved is never mentioned — the news item
already covers it.

When Ravensburger announces the rotation date, set `LORCANA_NEXT_ROTATION`
(e.g. patch it into the `lorcana-db` secret) — the brief counts down and turns
⚠ inside 90 days. Legality is surfaced everywhere: ⟳ (rotated) and ⊘ (banned)
badges in the card browser (+ a "Core-legal only" filter), a legality line on
card detail, a banner and a per-row ⊘ BANNED badge on deck pages, the export
sheet, and `[NOT CORE-LEGAL]` markers in MCP card lines.

Current Core ban list: **My Adventure Book** (13 · 106), banned 2026-11-03.

### 7.4 Set aliases (import says `unknown set`)

The importer resolves a file's set label via `set_aliases` first, then numeric
`set_num`. Compound card numbers like `22/P3` (Dreamborn files promos under
the BASE set) resolve via the suffix: promo set from aliases, collector from
the prefix (2026-09-15). When Dreamborn invents a new label, add a row to
`db/migrations/002_set_aliases_seed.sql` following the existing pattern
(`'promo'→P1`, `'promo 2'→P2`), then run `apply.sh`. Aliases are normalized
`lower(trim())`.

---

## 8. Troubleshooting

| Symptom | Check / fix |
|---|---|
| Web UI up but every page errors | `curl http://jason-holt-blade-18-rz09-0484.local:30710/api/health` — if not `{"status":"ok"}`, the API can't reach Postgres. `kubectl -n lorcana logs deploy/lorcana-api`; check odin-prime Postgres is up. |
| 502 from `/api/` | API pod down/not-ready (nginx is designed to 502 rather than crash). `kubectl -n lorcana get pods`, check readiness probe (it needs a working DB). |
| Upload rejected 413 | File over 10 MiB (nginx and API both cap). Split the export. |
| Upload 409 "already merged" | Duplicate-file guard on **merge** mode (same sha256 as a previous non-dry-run import). Use the "Merge anyway" button (force) or Replace mode, which is idempotent and never blocked. |
| Rows unmatched: `unknown set '…'` | Add a set alias (§7.4). |
| Import rejects a promo as `ambiguous name … in set 'NNN'` with a number like `22/P3` | Dreamborn files promos under the BASE set with a compound number (`010` + `22/P3` = promo set P3, collector 22). The matcher parses this since 2026-09-15 (4x Elsa 22/P3 was the find); if a NEW promo-set suffix appears, it just needs a `set_aliases` row. The reject list catching it is the system working — never hand-edit counts around it; fix the cause and re-import. |
| Claude Desktop (or any LAN client) can't reach the MCP / webui by the `.local` name, but the pod is healthy and localhost works | mDNS is serving dead IPv6 addresses. avahi's `use-ipv6=no` only disables the IPv6 TRANSPORT — it still publishes AAAA records over IPv4 mDNS (`publish-aaaa-on-ipv4` defaults to yes), so clients resolve the ULA/privacy addresses that k3s NodePorts (IPv4-only) never answer, churning daily with address rotation. Fix (applied 2026-09-14): `publish-aaaa-on-ipv4=no` under `[publish]` in `/etc/avahi/avahi-daemon.conf`, restart avahi — the journal should then register ONLY the two IPv4 records. Diagnose with `journalctl -u avahi-daemon \| grep Registering`. |
| Grafana dashboard reverted to an old version after a reboot/pod restart | The `init-dashboards` initContainer replays the `grafana-dashboards-shared` ConfigMap over the PVC's `shared/` folder on every pod start — a `kubectl cp`-only deploy lives on the PVC and gets clobbered. Recover: the current JSON is in the grafana-gitops-live repo (git is the real source of truth); run `./deploy-lorcana.sh` there, which patches the ConfigMap AND cp's the live file. The earlier belief "folder configmaps are NOT mounted" was wrong in the way that matters: not mounted in the main container, but fed to the initContainer. |
| New-set seed crashes on `sets_code_key` | Lorcast added a set whose code collides with an ODIN-authored one (P4, 2026-10-14). Fix pattern: mig 044 — free the code (rename), seed, then the migration's phase B migrates counts/log to the crd_* rows and deletes the odin rows; gate the authoring migration's inserts so re-runs can't resurrect them. |
| Practice losses read 0 in match stats | Fixed 2026-09-18: the loss filter was a stale inline `('1-2','0-2')` missing duels' single-game `'0-1'` (LOSS_RESULTS had it; line 344 predated the constant). Same day: mono-ink opponents rendered `Steel/Steel` — ink-pair expressions now collapse to the single ink. Both patterns also lived in brief.py's meta section. |
| A card's count looks wrong ("I can't find 3 of my 4 Kangas") | `lorcana_card_audit('13/23')` (or ⏱ count history on the card page): shows every count change with its source. Replace-mode import rows MIRROR the scan file — a jump there means the SCAN claimed that count (Dreamborn scanner miscounts are the usual culprit); manual edits show as webui/mcp. If the log doesn't explain it, the count predates 2026-08-04 or an untracked pre-2026-09-10 manual edit. Fix counts via a corrected re-scan (replace mode) so the fix itself is audited. |
| Grafana stacked-timeseries series stack in the wrong order | SQL `ORDER BY` cannot control it: the long→wide conversion ALPHABETIZES series by label and discards row order (proven with a synthetic query, 2026-09-16). Encode the desired order in the label — the by-set value panel uses a zero-padded `dense_rank()` prefix (`01 ·` = largest set, bottom of stack). Don't "clean up" such prefixes. |
| Grafana table sorts wrong after adding a column | Positional `ORDER BY n` in panel SQL: inserting a column shifts the ordinals and the sort silently follows the wrong column (bit 2026-09-08 — adding `✦×` turned the Top 20 into sort-by-foil-ratio, v15→v16). Use a named `ORDER BY "Value"` in panel queries. |
| A mover/price shows an absurd swing (±100%, $1250→$0.25) | Lorcast data artifact, usually on promo printings with near-zero market depth. This is what the movers `min_price` floor, the `Mv` liquidity columns, and the as-of stamp exist for: cross-check `lorcana_card` (moves/30 nights) before believing or quoting it; don't "fix" the history row. |
| Grafana market panel "not updating" | It probably is (diagnosed 2026-09-05): the sealed-premium series only gets a point when a price is hand-logged (event-driven by design — no scrapeable sealed source), and the CI medians move ±0.03/day near 1.0, which reads as flat. Verify the pipeline in order: `price_history` has today's ~3.2k rows (nightly cron), then POST the panel SQL to Grafana's `/api/ds/query` with the glsa token — that exercises the exact rendering path. New CI series appear from want-list membership alone; new sealed series from logging a SKU price. |
| News job fails: `<source>: 0 items parsed` or an HTTP error | Deliberate loud failure — a 200 page with zero parsed items means a site redesign broke that source's regexes (or a feed got blocked). Sources run in order (`disneylorcana`, `comicbook`, `lorcanaplayer`, `lorcanagg`), each committing as it goes, so items from sources *before* the failed one still landed — but signal enrichment and new-set detection are skipped for that run. One caveat on `lorcanagg`: its feed is spam-polluted by design, so "0 items parsed" there can simply mean no Lorcana items passed the guard that day — check the raw feed before declaring the parser broken. Fix the parser (fixture tests: `python -m app.tests.test_fetch_news` in the api pod) or, if a feed starts 403-ing non-browser agents, remove it from `SOURCES` rather than adding a headless browser. |
| A value total looks far too low (set value, brief total, a Grafana tile) | The NULL-price row-drop trap: in SQL `qty * NULL` nulls the whole row's product, so `sum(qty_normal*price_usd + qty_foil*price_usd_foil)` silently skips any card missing either price — foil-only Enchanteds (no normal price) are the big casualties. Fix: `COALESCE` **each price inside the product**, never just the outer sum. Bit three times (Grafana value tile 2026-08-21; `/stats/sets` set values and the Daily Brief total, both 2026-08-28). Grep for new offenders: `qty_normal \* c.price_usd` without COALESCE. |
| Match filed under the wrong event (wrong deck's banner, deck-scoped stats poisoned both ways) | Re-parent in the DB, don't re-import (no duplicates, stored duels logs keep their FKs). In one transaction: INSERT the correct event(s) (clone date/store/format/event_type/venue_id, right `deck_id`); UPDATE the `matches` rows' `event_id` + renumber `round`; UPDATE `duels_game_logs.event_id` to follow `match_id`. Worked example in git: events #23–25, 2026-08-26 (six Hunny games mis-filed under Elinor event #17). The importer now keys same-day duels event reuse on (date, venue, deck), so recurrence needs an explicit wrong `event_id`. |
| Rows unmatched: `ambiguous name` | The set-scoped name fallback found duplicates; fix the row's card number in the CSV (matching never guesses). |
| Migrate job failed on apply.sh | Script prints the last 50 psql lines. Fix the SQL (must be idempotent), re-run `apply.sh`. |
| New set missing from UI | Seed job hasn't run — §3.4. |
| New cards have no prices | Price refresh only updates cards it already knows and runs nightly at 05:00 PT; run it manually (§2) after seeding. |
| Brief has no price movers | Needs ≥2 daily `price_history` snapshots per card, and only shows owned-card moves ≥ $0.50. |
| No ntfy push | Secret `lorcana-ntfy` missing (job logs say "log-only"), or phone unsubscribed after a rotation. `kubectl -n lorcana logs job/<latest brief job>`. |
| Brief "tonight" always empty | Venues need `event_night`/`event_time` set — `PUT /api/venues/{slug}` or via psql. |
| Deck says not buildable but I own the cards | Copies are allocated to *other* built decks. Check the card detail page ("N allocated to built decks · M free"), or un-mark the other deck. Force-building is available but means physically sharing copies. |
| MCP tools failing | odin-mcp is a separate deployment: `kubectl -n odin-mcp get pods`, and it reaches this app via `:30710` like everyone else. |

Logs land in Loki with `ai.odin.loki.app_category: lorcana`.

---

## 9. Web UI user guide

Base URL `http://jason-holt-blade-18-rz09-0484.local:30710`. Nav bar: **Cards · Stats · Decks ·
Matches · Sim · Brief · Rules · Watch · Upload**. Every top-level page opens with a hero
banner from official set key art (see Branding below).

**Install on your phone**: open the site in Safari/Chrome and *Add to Home
Screen* — it installs as a standalone app (compass-star icon, dark theme). The
UI is touch-optimized: the match-log toggles get bigger tap targets on touch
screens and tables scroll horizontally.

**Branding (2026-08)**: the UI and the Grafana dashboard use official Disney
Lorcana media from the Ravensburger media guide — logo in the topbar, evergreen
ink-swirl page backdrop, per-tab hero banners from set key art
(`components/Hero.tsx` + `public/brand/hero-*.jpg`: Cards=Moana/TFC,
Decks=Azurite Sea, Matches=Rise of the Floodborn, Sim=Into the Inklands
airships, Brief=Shimmering Skies, Upload=Into the Inklands Minnie,
Wantlist=Whispers in the Well, Stats=generic article header),
ink emblem icons instead of colored dots, PWA icons
cut from the logo's compass star, and the official swatchbook palette
(Illuminary Gold `#C8B772` accent; inks Amber `#F6AC05`, Amethyst `#641ECB`,
Emerald `#2EC000`, Ruby `#E10037`, Sapphire `#00CBE5`, Steel `#90B4BE`).
Assets live in `web/public/brand/` (served at `/brand/…`; the Grafana logo
panel loads `lorcana-logo-sm.png` from the web pod). Usage falls under
Ravensburger's Fan Content policy: the required credit line renders in the
site footer and as a dashboard footer panel — keep both if you restyle.
Sources, policy link, and full palette: `web/public/brand/ATTRIBUTION.md`.

**Off-network access** runs through a Cloudflare Tunnel (the existing swrpg
`cloudflared` reaches `lorcana-web.lorcana.svc:80` cross-namespace — nothing
lorcana-side to deploy) with a **Cloudflare Access** self-hosted app in front
(email OTP allow-list) plus JWT enforcement on the tunnel route. The public
hostname deliberately lives only in the `lorcana-db` secret as
`LORCANA_WEB_URL` (never in this public repo); the brief's ntfy tap-through
links use it. LAN NodePort 30710 stays as-is — no auth friction at home, and
odin-mcp/CronJobs never leave the cluster. Reinstall the PWA from the public
URL to use it at venues.

### 9.1 Cards (`/`)

Browse the full catalog joined with your collection.

- **Filters:** free-text search (card name *or* rules text), set, ink, rarity,
  **tags** (classification multi-select — Storyborn, Toy, Hunny, … from
  `/cards/tags`; picking several means the card must carry ALL of them),
  printed lore, Owned + missing / Owned only / Missing only, and a
  **Core-legal only** checkbox. Search is debounced; 60 cards per page with a
  pager. Card detail pages show the card's tags as clickable chips that jump
  back to the grid pre-filtered.
- Rotated (non-Core) cards carry a ⟳ marker on their tile and a red legality
  line on the detail page.
- **Tiles:** card image, count badges (normal, `✦N` foil, `◈N` allocated to
  built decks), official ink emblems, set·number, rarity. Unowned cards are
  dimmed. Tiles tilt toward the pointer on hover; foil-owned tiles add a
  prismatic sheen that follows it. **Ctrl+scroll** (or trackpad pinch) over
  the grid resizes the tiles (120–420 px min column width, persisted per
  browser in localStorage `cards.tilemin`).
- Click any card for the detail page (foil-owned and Enchanted cards get the
  full tilt + sheen foil effect there).

### 9.2 Card detail (`/cards/{set}/{number}`)

Full stats (cost + inkable `◉`, strength, willpower, lore — and move cost for
locations), rules and flavor text, prices (normal + foil), an **In decks**
panel (which decks use it, `◈ built` markers, allocated vs free copy counts),
and an **In collection** panel with −/+ steppers for normal and foil counts —
this is the manual way to adjust quantities without a re-import.

When you own a foil copy (or the printing is an Enchanted, which only exist
foil), the card art gets a **foil effect**: pointer-driven 3D tilt with a
prismatic sheen and glare (`components/FoilCard.tsx`). The flat digital
renders can't capture the physical foil treatment — Enchanteds especially
read washed-out — so this simulates it, same idea as Dreamborn's card view.
On the Cards grid every tile tilts toward the pointer on hover (gentler
angle), and foil-owned tiles add the pointer-tracked sheen — the glare layer
stays detail-page-only.

A **Collector grading** panel appears whenever the card has copies in the
grading pipeline (mig 030): per-copy status (RAW/SUBMITTED/GRADED), grader +
grade + cert, and declared value. Submitted/graded copies are collector
assets, not player assets — they're excluded from `qty_free` here and from
every deck-building availability count, so slabbing a copy visibly shrinks
what decks can claim. `raw` means earmarked but still playable until
submitted. Manage the lifecycle via Claude (`lorcana_grade_card`) or the
`/graded` API; creation is capped at the owned count per finish.

Below it, a **Want it** panel adds the card straight to a named want list: a
dropdown of existing lists plus **➕ New list…** to create one inline; each
Add stacks another copy (current qty is read first, so repeat clicks go
1x → 2x → 3x). Named lists are managed on the Want List page (§9.5); the
deck-derived aggregate list is computed from wanted-deck shortfalls and is
not directly addable here.

### 9.3 Stats (`/stats`)

Collection totals (unique owned / catalog size, normal + foil copies,
estimated value), then the **Collection over time** panel driven by
`collection_snapshots`:

- **Metric toggles are multi-select** — Value ($), Total copies, Unique cards
  each render their own stacked chart.
- **Breakdown toggles** (Total / rarity / ink / set / card type / ink cost)
  apply to every visible chart. A breakdown with fewer than two snapshot
  points renders as a **current-composition bar chart** until trend history
  accrues (pre-feature backfill only recorded totals).
- **Timescale toggles**: Week / Month (default) / 3 months / 6 months / Year
  / All. Import snapshots appear as dotted markers — hover for the upload
  note.

Below it: **price movers** tables (owned-card gainers/losers, 30/90-day
toggle), a hero banner (official article-header art), and a panel per set
with four bars: **base-set completion**
(standard rarities — the printed N/204–N/207 range on the cards, the number
that matches Dreamborn's headline), **master-set completion** (dimmer bar:
base plus the Enchanted/Epic/Iconic chase printings numbered above the
printed range), **playset progress** (4+ copies, base set), and **foil
completion** (iridescent bar: own the foil of each base-set card;
`base_foil_owned` from `/stats/sets`). Foils are not a separate catalog
entry — a card and its foil share one row, and owning either finish counts
as owned for base/master; the foil bar tracks the foil finish specifically. Card detail pages get nightly price
sparklines (normal + foil) once a card has two snapshots — plus one line per
price series of every other **same-set printing** of the card
(`sibling_printings` on the detail endpoint): a standard print shows its
Enchanted/Epic variants, a chase print shows the standard one, each row
linking to that printing's own page. Under the sparklines a **price
confidence** line (2026-09-08) shows per-finish nights-moved/30 and the
snapshot's age — the market price only re-computes on sales, so under ~5
moves the level is stale and one sale can jump it.

### 9.4 Upload (`/upload`)

Import Dreamborn.ink scanner exports (CSV or .xlsx, both header shapes are
auto-detected: variant rows `Set Number, Card Number, Variant, Count, Name`, or
legacy `Name, Normal, Foil, Set, Card Number`).

- **Replace collection** (default) — full snapshot: zeroes everything, then
  sets the file's counts. Idempotent; the normal workflow for full-collection
  exports. If the file would *lower or drop* cards you own, a
  **replace-losses warning table** shows exactly what — a partial export
  uploaded in Replace mode is the classic mistake; use Merge or re-scan.
- **Merge** — adds counts on top (for partial scans). Re-merging the same
  exact file is refused with a "Merge anyway" (force) escape hatch.
- **Always click "Preview (dry run)" first** — full matching report and
  projected totals, zero writes.
- The report lists every unmatched row with its reason (unknown set, no such
  number, ambiguous name); unmatched rows are never guessed. Import history at
  the bottom is the `imports` audit table.
- **Notes & diffs:** an optional note field annotates the upload ("additional
  cards from sealed competition"); every import (dry runs included) records a
  per-card before→after **diff**. In history, click a row's change count to
  expand the diff, click the Note column to annotate after the fact.
- **Sealed extraction:** when an import added cards, the diff offers
  **⧉ Copy added cards** (clipboard text list) and a sealed-deck picker with
  **→ Add to sealed pool** — pushes exactly the positive deltas into that
  deck's pool (`POST /imports/{id}/to-pool`), the league-night workflow:
  scan packs → Merge upload with a note → push the diff into the pool.
- Every real import also writes a `collection_snapshots` row at its exact
  timestamp, so the Stats chart shows the jump where it happened.

### 9.5 Decks (`/decks`, `/decks/{id}`)

- **The deck list is a sortable table**: # (deck id — what sim tools
  reference), name (→ detail), type (constructed/sealed/sim), card count,
  ink dots, an inline **strategy** dropdown (Aggro/Rush/Midrange/Tempo/
  Control/Combo/Ramp/Damage/Mill/Toolbox/Other), an inline **notes** field
  (saved on blur/Enter via `PATCH /decks/{id}/meta`), and a **⬇ CSV**
  download per deck (Dreamborn-compatible variant-row schema — imports
  straight back into Dreamborn.ink or our own Upload page). Click any header
  to sort ascending/descending.
- **Create:** empty deck by name, or paste a Dreamborn text list
  (`4 Elsa - Spirit of Winter` per line) and import. Name matching prefers a
  print you own, then a **Core-legal** print, then earliest release (promo
  prints often predate the main set — without the Core preference an unowned
  promo match falsely flags decks non-Core).
- **Sim-only decks** (mig 016): check "Sim-only" when importing an opponent
  netdeck to run simulations against — no ownership/buildable checks, can't be
  built or want-listed, SIM badge everywhere. Toggle on the deck page. Pick the format at
  creation: **Constructed** (60 cards, ≤4 per name, ≤2 inks) or **Sealed /
  limited** (minimum 40 cards, no copy/ink limits — Lorcana limited rules).
- **Sealed decks** get a SEALED badge and a **pool panel**: paste each week's
  pulls and they accumulate; the deck validates and builds against the pool
  (rows go red when the deck uses cards not in the pool), never against your
  collection — and marking a sealed deck built never allocates collection
  copies, since pack cards are separate physical cards.
- **Deck detail:** add cards via live search — filterable by ink, type,
  **Core-legal** (default on), and **free copies only** (owned copies not
  allocated to built decks); results show ink dots, cost, and free count.
  Per-card −/+ qty (⚠ above 4 copies), owned and **free** columns (short rows
  highlighted); remove with ✕. Every edit saves immediately. The card table's
  columns are click-sortable, including **Str / Will / Lore** (printed stats;
  added 2026-09-04), with a **deck totals** line below (Σ qty × printed
  strength / willpower / lore) for at-a-glance positioning — effect-granted
  stats are rules text and not counted.
- **Live composition panel:** cost-curve bars, per-ink counts, type breakdown,
  inkable/uninkable split, avg cost, and total character lore — updating with
  every edit (the same analysis the export sheet shows, without leaving the
  builder).
- **Buildable check:** green ✔ when the deck is coverable from free copies,
  red ✘ with the exact shortfall **and cost to complete** (missing copies ×
  current prices). Validation warnings (60 cards, ≤4 per name, ≤2 inks,
  dual-ink fit) show as ⚠ lines — warnings, not blocks.
- **Want list:** unbuilt constructed decks get a ☆ **Add to want list** button.
  The **Want List** page (linked from Decks) aggregates every missing copy
  across flagged decks — on top of what built decks already allocate, so it's
  the true "make everything buildable simultaneously" shopping list — priced
  per card, biggest ticket first. Per-row ✕ removes a card ("bought it") with
  a restore link; **Clear want list** unflags every deck at once. Two copy
  buttons: plain text, and **Copy for TCGplayer** — Mass Entry lines with the
  printed card code ("4 Elinor - Renowned Diplomat (86/204)"), which is the
  identity TCGplayer product names carry, so pasting into
  tcgplayer.com/massentry matches where bare names fail. Below it, **named
  want lists** (mig 028) organize wants by purpose ("Want for Rainbow Hunny",
  "Foils"): create ad-hoc lists, add cards by name (standard printing
  preferred over Enchanted/Epic reprints), or link a deck so the list tracks
  its live shortfall automatically. Agents manage the same lists via
  `lorcana_want_edit`.
- **Mark built / in use:** allocates the deck's copies. If the missing copies
  are sleeved in **other built decks**, the dialog lists those donor decks and
  offers to **pull** — one click un-builds the donors (their recipes stay
  intact; a cannibalized deck is honestly "not built") and builds this one.
  That's the on-the-fly rebuild workflow: recipes never change, `in_use`
  tracks physical reality. Force remains for true shortfalls, but the DB then
  over-claims and the Decks page flags it. Un-marking is never blocked.
- **Duplicate as version:** clones the list/notes as a new unbuilt deck
  (auto-suggests "… v5"), so a rebuild preserves the old version's recipe and
  its match-log references.
- **History:** every deck page shows its lifecycle (`deck_events`, mig 015) —
  created/cloned/built/un-built, with reasons like "copies pulled for
  'Ruby/Steel v4'". Answers "where did my cards go" weeks later.
- **Over-allocation banner:** the Decks page (and a brief warning line) flags
  any card claimed by built decks beyond owned copies — the safety net for
  force-builds and unscanned precon cards (`GET /allocation-conflicts`).
- **Export / print** (`/decks/{id}/export`): printable tournament sheet
  (player/event/date blanks), Core Constructed legality verdict (our
  `sets.core_legal` truth, with per-card violations), full card table,
  composition (type counts, total lore, ink counts, inkable split, avg cost)
  and cost curve. Buttons: print, copy text list, download `.txt`
  (Dreamborn-compatible, re-importable), download `.csv`
  (`GET /decks/{id}/export.csv`, Dreamborn's own variant-row schema).

### 9.6 Match Log (`/matches`, `/matches/{id}`)

Tournament tracking. Standing rule (5.2): **fill between rounds, review before
pairings — never at the table.**

- **Start event:** date, venue (registry dropdown, nearest-first; "Other…" for
  free text), deck + version, rounds, players, entry fee.
- **Log round (~90 seconds):** opponent, result (2-0/2-1/1-2/0-2/DRAW/BYE,
  plus 1-0/0-1 for single-game online matches),
  their two inks, archetype shape (lore_rush/aggro/midrange/control/unclear),
  "they ran" tags, up to 4 threat cards, per-game play/draw + W/L with loss
  mode on losses (race/board/flood/screw/time), your dead card and MVP, and a
  one-liner. Re-logging a round offers overwrite.
- **Post-event ("fill in the car"):** final record, packs won, promo, cards
  never drawn, cards always dead, biggest repeated problem, and **one change
  for next week (one — not four)**.
- The event page is your pre-pairings review: every round with games,
  observations (⚔ threats, 💀 dead, ★ MVP), one-liners.
- **Everything is editable after the fact:** ✎ Edit on any round loads it back
  into the form (saving replaces that round atomically), and ✎ Edit event
  opens the header — date, venue, format, deck/version, rounds, players,
  entry fee — saved via a partial `PUT /events/{id}`.

This data feeds the **cut list** (cards never MVP, sorted by dead mentions —
MCP `lorcana_cut_list`), the **local meta** table (ink-pair frequencies +
losses), and the daily brief's deck watch.

**duels.ink (online play):** the venue registry includes `duels-ink`
("duels.ink (online)"), and pasting a duels.ink game log to any
MCP-connected Claude (`lorcana_import_duels_log`) files the match here as a
1-0/0-1 round with auto-detected seat, inferred opponent inks,
**impact-ranked** threat cards (banishes ×3, bounces ×3, lore swings,
draws — songs and items included), and the full turn log stored in
`duels_game_logs` for the sim-engine pipeline (§10). Both log dialects
parse — the copy-paste export and the timestamped bookmarklet capture
(timestamp-only lines become per-turn `undo_counts`). Events created by
imports are `event_type=practice`; the importer audits the log's own lore
bookkeeping and quarantines internally-inconsistent logs from the replay
corpus (duels.ink's tracker has been seen dropping sequences). Re-imports
are safe: identical retries no-op, `overwrite=True` replaces the round and
its stored log together. Default dates resolve in PT, not UTC.

**Match Stats** ("Win-rate analytics →" from the Match Log): overall record
and win rate, on-play vs on-draw, game 1 vs games 2–3, how games are lost
(loss-mode bars), vs opponent archetype, per-deck breakdown, and vs ink pairs
— filterable to a single deck. Backed by `GET /api/matchlog/stats`.

### 9.7 Brief (`/brief`)

The daily digest on demand: tonight's league night (from venue
`event_night`), week schedule, **official news** (latest 8 from
disneylorcana.com with NEW badges on items first seen in the last 36 h), last
event recap with your "one change" reminder, local meta (last 5 events),
dead-card watch for your last deck, owned-card price movers, **market
signals** (sealed premium × want-list competitive index — quadrant per sealed
SKU, CI/ceiling/trigger badges per want-list single; see §6.3), and collection
totals. Identical content to the 8am push (the push includes only NEW news
items).

### 9.8 Simulation run detail (`/sim/{id}`)

Reached from the **Detail** column on `/sim`. One run's performance and the
opening of two representative games.

* **Performance** — win rate, record, wins on the play vs the draw, average
  turns, and (when analysis exists) average turns in wins vs losses and the
  play/draw split of losses. Engine build and seed base are shown because
  they decide whether a run can be compared with another at all: different
  builds ran different rules, and a shared seed base means identical
  shuffles, which is what makes a paired comparison valid.
* **Lore curve** — mean lore per turn across the replayed games, wins and
  losses separately. Where the race is actually decided, as opposed to the
  final score.
* **Turning points** — decisions where search preferred a different line by a
  wide margin, from one representative game. Low-visit decisions are filtered
  out; a line the search barely explored is noise, not advice.
* **First 10 turns** — a turn-by-turn tape of one representative win and one
  representative loss. Representative means *most typical by game length*,
  not best and worst, so the two are comparable.

If a run was queued with analysis off (faster, records only the score) the
page says so rather than showing an empty section. Those games are
reproducible from the seed, so detail can be generated afterwards with the
backfill — note the backfill replays under the run's ORIGINAL policy in order
to verify against the recorded score, so backfilling an MCTS run costs about
as much as re-running it.

### 9.9 Rules (`/rules`)

Full-text search over the Comprehensive Rules index (§6.5b). One box, two
modes: free text ("bodyguard challenge", "shift cost") searches rules +
glossary; a rule number ("7.4.3") jumps to that exact paragraph with its
parent-section breadcrumbs and immediate sub-rules. Rule-key chips are
clickable to drill in; results show the full VERBATIM paragraph (rulings
examples included) — the point is citations for rules disputes, at home or
between rounds (the public URL works on a phone). The header line shows the
loaded CR version/effective date and warns when the index looks stale. The
same index answers `lorcana_rules` in any MCP-connected Claude.

### 9.10 Watch (`/watch`)

Market-timing view of every NAMED want list (the shopping-list view with
needs/totals/TCGplayer export stays on Want List): per card — price (chase
printings price on their foil ✦), 7d %, CI vs own 30-day average (green
≤0.90 dip = entry, red ≥1.10 = late), mv liquidity (red <5 = stale price,
trust the ask), median ask with GAP badge (ask <0.7× market — the real buy
window on thin markets), $/legal-week, and the brief's trigger verdict.
Rows sort triggers-first by default; every column is click-sortable
(numeric columns descending on first click, nulls always sink). Backed
by `GET /market/watch` (suspect-clean, as-of stamped). Cards newly added
to a list get their first ask at the next 05:30 fetch — run the job
manually (`kubectl -n lorcana create job ask-now --from=cronjob/lorcana-ask-fetch`)
to backfill sooner. On thin chase markets expect asks far ABOVE the
stale market price (Iconics: ~2×) — the ask is what buying actually
costs; a GAP flag on this list is rare and worth acting on. Seeded 2026-09-16: set-9 SR+ onto the market-watch list,
all 38 missing set-9 chase cards onto "Chase targets" (list #5).

---

## 10. Claude / MCP tools

The `lorcana` domain in odin-mcp (`odin_mcp/tools/lorcana.py`) exposes the
whole system to Claude at `http://jason-holt-blade-18-rz09-0484.local:30720/mcp`.
For Claude **Desktop** conversations, paste `docs/CLAUDE_DESKTOP_MCP_GUIDE.md`
into the project's instructions — it's the usage playbook (tool map,
conventions, worked examples) kept in-repo so it evolves with the tools. Deck-building
advice is grounded in actually-owned/free copies; the match log is designed to
be dictated conversationally between rounds.

| Tool | What it does |
|---|---|
| `lorcana_search` | Catalog search (foil ✦ price fallback on chase printings, 2026-09-08; promo rows print `(promo of 13/57)`) (name/rules text, set, ink, rarity, tags = classification multi-filter, lore, owned filter) with stats, price, owned counts per line. |
| `lorcana_tags` | All classification tags (Storyborn, Toy, Hunny, …) with catalog counts — the valid `tags` values. |
| `lorcana_card` | Full single-card detail by set + collector number — incl. per-finish day delta with 7/30-day percent change, 30-day price-movement count (liquidity), foil-premium ratio with a play-vs-collector read, sibling-printing prices, per-finish CI (now ÷ own 30d avg), Core-legal weeks left with $/legal-week, the set's sealed premium beside CI (the quadrant in one glance), and the snapshot as-of stamp; suspect ticks are excluded from Δ/CI/liquidity with a ⚠ note (guard-consistent with movers/holdings) and each finish shows n= obs in window — computed MCP-side from the endpoint's `price_history`/`sibling_printings`. |
| `lorcana_collection_stats` | Collection totals + per-set completion/playsets/value. |
| `lorcana_missing` | Want-list: unowned cards in a set with rarity + price (foil price ✦ for foil-only chase printings — fixed 2026-09-08, was n/a on all Epics/Enchanteds) + $/legal-week, optional `rarity` filter, and `deck_need` from wanted-deck shortfalls (needed cards sort first). |
| `lorcana_decks` / `lorcana_deck` | List decks / full deck with own-free-allocated per card, legality warnings, buildable verdict. |
| `lorcana_save_deck` | Import a text deck list (idempotent; `overwrite`, `strict` legality mode, `format` constructed/sealed); reports buildability. Never touches collection counts. |
| `lorcana_deck_pool` | Record opened packs into a sealed deck's pool (add or replace) — dictate your pulls after cracking packs. |
| `lorcana_deck_wanted` / `lorcana_want_list` | Flag decks to build; get the aggregated, priced shopping list + all named lists (`tcg=True` returns TCGplayer Mass Entry card-code lines). |
| `lorcana_want_edit` | Manage want lists: create_list/delete_list (optionally deck-linked), add/remove cards on named lists, skip/restore cards on the deck list, clear_deck_wants. |
| `lorcana_sim_run` / `lorcana_sim_runs` / `lorcana_sim_result` | Queue engine simulations (vs baselines or a sim-only opponent deck), list runs, and fetch results incl. the teacher pass (turning points of a typical loss) — coaching raw material. |
| `lorcana_sim_compare` / `lorcana_sim_coverage` | Compare two runs (Wilson CIs, paired McNemar, comparability gates) / whole-catalog engine coverage. |
| `lorcana_import_duels_history` | Import the duels.ink account-ledger CSV (complete record; upsert on game_id; two linking passes — lore fingerprint via stored logs, then deck/date/result on match rows — ambiguity reported, never guessed). Ran for real 2026-09-20: 78 games, 0 unresolved card ids, 21 linked, 10 ambiguous; the two pre-v6 Hunny Rescue deck ids remain unmapped pending Jason. |
| `lorcana_duels_coverage` | Capture coverage vs the ledger + unlogged games by PT day (the paste-next list); the survivorship-bias readout. `lorcana_cut_list`/`lorcana_match_stats`/`lorcana_sim_calibration` append a ⚠ win-skew warning while loss coverage < 80% of win coverage. |
| `lorcana_import_duels_log` | Paste a raw duels.ink game log (any of three dialects: spectator copy-paste, timestamped bookmarklet, or logged-in second-person PvP — "You/Opponent" is translated to Player 1/2, redacted opponent draws tolerated): parses winner/turns/lore/plays/impact + undo markers (take-backs REVERT the preceding line since 2026-09-18 — state-snapshot restore, single-depth — so clean undos no longer quarantine a log or double-count plays; three undo surface forms incl. third-person "(free undo)"), auto-detects your seat, infers opponent inks, ranks threats by impact, files a 1-0/0-1 match under the day's duels.ink practice event **for the same deck** (a same-day duels event for a different deck is never reused — added 2026-08-26 after six Hunny games landed under an Elinor event, re-parented as events #23–25), stores the full log (quarantined if internally inconsistent). `overwrite` replaces round+log; identical retries no-op; mvp/dead/tags/threat overrides inline. |
| `lorcana_coverage_priority` | Engine-authoring priority from REAL play: unspecced cards ranked by how often they hit the table in stored logs. |
| `lorcana_scout_deck` | Auto-draft a sim-only opponent deck from real games vs an ink pair (copy counts from max plays seen, engine-covered filler to 60). Re-scouting updates in place ONLY for decks scouting created (`created_source='scout'`); a name collision with any other deck — sim-only included — is refused with a 409, never overwritten. |
| `lorcana_sim_calibration` | Sim win rate vs real record per matchup, Wilson CIs both sides; DIVERGES when intervals don't overlap. Sim side scoped to the current engine build — other-build runs are excluded and counted (a `real_only` row may just need re-simulation on the current build). |
| `lorcana_replay_status` | Replay-validation health per engine build + open divergences (see docs/SIM_ENGINE_HANDOFF.md). |
| `lorcana_export_deck` | Dreamborn text + composition + Core legality (points to the printable web sheet). |
| `lorcana_deck_in_use` | Mark built/not-built; 409 shortfall flow with `force` after user confirmation. |
| `lorcana_delete_deck` | Delete (confirm with the user first) — tombstoned with the full card list. |
| `lorcana_restore_deck` | Undo a delete: resurrect from the tombstone by the ORIGINAL deck id (new id assigned; refuses double-restores). |
| `lorcana_graded` / `lorcana_grade_card` | Collector grading portfolio / track a copy through raw→submitted→graded (grader, cert, grade, declared value; capped at owned count; remove returns it to the player pool). Update semantics: omitted = untouched, `''` clears a text field, 0 is a real declared value and a NEGATIVE one clears it; status regressions (graded→raw) clear the stale dates; `card`+`copy_id` together cross-check and refuse on mismatch; foil correctable. Creates echo the resolved printing and list alternates (premium slabs: re-track by card_id). |
| `lorcana_venues` | Venue registry with slugs, nights, times. |
| `lorcana_log_event` | Start an event (fuzzy venue + deck-name resolution → returns event id). `date` is OPTIONAL since 2026-09-18 — omitted, the server uses today in PT (agents passing their own UTC-rolled "today" dated three events a day late); a date landing the day AFTER the venue's league night returns a `date_warning`. |
| `lorcana_update_event` | Edit an existing event's header (date, venue, deck, rounds, players, type, notes) — the gap that made the mis-dated events unfixable from chat. Partial: only passed fields change. |
| `lorcana_log_match` | Log a round from shorthand — games parse from text like `"G1 play W; G2 draw L race"`; inks, shape, tags, threats, dead/MVP cards. `overwrite=True` is a **full REPLACE** of the round; identical retries return success without writing. |
| `lorcana_events` / `lorcana_event` | Recent events / full pre-pairings review of one event. |
| `lorcana_match_stats` | Local meta: ink-pair frequencies, losses, known opponents (filter by store / last N events / `event_type`). |
| `lorcana_cut_list` | Evidence-based cuts: never-MVP cards ranked by dead mentions, plus proven MVPs. `event_type='sanctioned'` keeps practice bot-game evidence out. |
| `lorcana_brief` | The daily brief text on demand (incl. market signals). |
| `lorcana_card_audit` | Rogue-count tracker: when/why a card's counts changed — current counts, deck allocation, change log (imports w/ file + note, manual edits w/ source). States its horizon honestly. |
| `lorcana_nickname` | List/register/delete card shorthand ("HAM" → 13/40) — agents register their own instead of assuming. |
| `lorcana_price_check` | Batch price check: list of 'set/number' printings (max 20) → one line each with both finishes (Δ, 7d %, CI, mv, n= per finish), foil ratio, $/legal-week, owned counts; header carries canonical set names + one as-of stamp; accepts registered nicknames; shows median ask with ⚠ask-gap; ✦x suppressed on bulk normals (<$0.50). |
| `lorcana_holdings` | Top owned cards by holding value: per-finish day deltas ($ and unit-%), foil-premium ratio (~1 play-priced, 2+ collector-priced), 30-day liquidity proxy, snapshot as-of stamp — the Grafana Top-20 as text for agents. |
| `lorcana_movers` | Biggest PERCENT price moves per card+finish over N days (default 7) with a min-price floor (default $1); filters `set_code`/`finish`/`rarity`/`core_legal`/`owned`; each row carries `ci` (now ÷ own 30d avg); suspect ticks excluded; as-of stamped. |
| `lorcana_rules` | Cite the Comprehensive Rules: free text searches rules + glossary full-text; a rule number ("7.4.3") returns that exact paragraph with parent context and sub-rules. Verbatim text + paragraph numbers, stamped with the CR version, stale-index warning built in. |
| `lorcana_sealed_price` | Sealed price log for the scalper-vs-demand signal: no args lists tracked SKUs with latest premium; `product`+`price` logs an observation ("trove is $88 at Game Kastle"); `msrp` (+`set_code`/`kind`) starts tracking a new SKU. |

---

## 11. API endpoint reference

All under `/api` at `:30710`. JSON unless noted. No auth.

| Method & path | Purpose |
|---|---|
| `GET /health` | `SELECT 1` liveness. |
| `GET /sets` | Sets + card counts. |
| `GET /cards` | Paged search: `q, set, ink, rarity, type, tags` (comma-separated classifications, card must carry all), `lore, owned=all\|owned\|missing, sort=set\|name\|cost\|price, page, page_size≤100`. |
| `GET /cards/tags` | All classification tags with card counts (feeds the tag filter). |
| `GET /cards/{set}/{number}` | Card detail + decks containing it + `qty_free` + `price_history` (nightly) + `rotation_est`/`legal_weeks_left` + `sibling_printings` (every other same-set printing of the card — chase variants from a standard print, the standard print from a chase card — each with its own nightly price history). |
| `PUT /collection/{card_id}` | Set absolute `{qty_normal, qty_foil}`. |
| `POST /imports` | Multipart upload: `file, mode=replace\|merge, dry_run, force, note`. 413 >10 MiB, 409 duplicate merge, 422 bad format. Real imports also snapshot the collection. |
| `GET /imports`, `GET /imports/{id}` | Import history / full report incl. unmatched rows + per-card diff. |
| `PATCH /imports/{id}` | Set/clear the upload note after the fact. |
| `POST /imports/{id}/to-pool` | Push the import's added cards (positive diff deltas) into a sealed deck's pool. |
| `GET /stats`, `GET /stats/sets` | Collection totals / per-set stats. Per set: `cards_in_set`/`unique_owned` (master), `base_in_set`/`base_owned` (standard rarities), `base_foil_owned` (foil completion), `playsets`, `total_qty`, `value`. |
| `GET /stats/snapshots?days=` | Collection snapshots (daily + per-import) with breakdowns — the Stats history charts. |
| `GET /stats/value-history` | Collection value at each daily price snapshot. |
| `GET /stats/movers?days=&limit=` | Top owned-card price gainers/losers over the window. |
| `GET /missing?set=&rarity=` | Unowned cards in a set, with both finish prices, `legal_weeks_left`, and `deck_need` (wanted-deck shortfall copies). |
| `GET /brief` | Structured brief + rendered `text` (incl. `market`: sealed quadrants + want-list singles' CI/ceiling/triggers). |
| `GET /market/watch` | Watch page: named lists with per-card price/7d%/CI/mv/ask/gap/trigger, chase-aware display finish. |
| `GET /market/holdings?limit=` | `{as_of, rows}`: owned cards by holding value — qty/unit prices per finish, per-finish day deltas ($ + `pct_*` unit-%), `foil_ratio`, `ci_*` (now ÷ own 30d avg), `moves_*_30d` liquidity proxy; suspect ticks excluded (cap 100). |
| `GET /market/movers?days=&min_price=&limit=&owned=&set_code=&finish=&rarity=&core_legal=&wantlist=&min_ci=` | `{as_of, rows}`: biggest percent moves per card+finish over the window, price-floored, filterable, each row with `ci` + `n_obs_30d`; `wantlist=true` restricts to want-list members (manual ∪ deck-derived); the price floor applies to the LARGER endpoint (a card rising through the floor counts — fixed 2026-09-08 after 13/99 foil vanished from a $5 run); suspect ticks excluded. |
| `GET /collection/{card_id}/log` | Count audit trail, newest first (import filename/mode/note joined). |
| `GET/PUT/DELETE /cards/nicknames[/{nick}]` | Shorthand registry rows (nick, printing, note). |
| `GET /duels/replays` `?deck_id=&limit=&offset=` | Replay listing (game/date/result/opp_kind/link) — pick games without pulling bodies. |
| `GET /duels/replays/{game_id}` | Decoded duels-replay-v1 JSON. Empirical format notes live in the endpoint docstring: `deckOrder` is BOTTOM-FIRST (draws off the END; verified on keep-7 games, non-draw removals consume entries; a mulligan reshuffles it away — drive draws from the logs), opponent draws fully redacted in perspective files. |
| `GET /duels/replays/{game_id}/cardmap` | duels card id → base-printing ODIN identity for every referenced card (first-print id → name → base printing). |
| `POST /duels/import-replay` | Upload one *.replay.gz; parses + stores (see §7.2 `duels_replays`). |
| `POST /duels/import-history` | Raw CSV body: the duels.ink ledger import (see §7.2 `duels_games`). |
| `GET /duels/coverage` | Ledger capture coverage; feeds the Match Log badge + MCP bias warnings. |
| `GET /rules/meta` | Loaded CR version, effective date, counts, `possibly_stale` verdict. |
| `GET /rules/search?q=` | CR full-text search (rules + glossary, websearch syntax); a rule-number `q` returns that paragraph as `exact` with context/children. |
| `GET /rules/{key}` | One CR paragraph by number with parent chain + immediate sub-rules. |
| `GET /market/sealed` | Tracked sealed SKUs with MSRP, latest observation, and sealed premium. |
| `POST /market/sealed` | Track a sealed SKU (`name`, `msrp`, optional `set_code`, `kind`). Upserts by name. |
| `POST /market/sealed/{id}/obs` | Log a hand-observed sealed price (`price`, optional `source`); returns the premium. |
| `GET/POST /decks`, `GET/PUT/DELETE /decks/{id}` | Deck CRUD (name unique; PUT replaces the whole card list). DELETE writes a tombstone first (`?source=webui\|mcp\|api`). |
| `GET /deck-tombstones`, `GET /deck-tombstones/{id}` | Deleted decks (mig 029) with full recipes — explains deck-id gaps (ids are never reused); detail carries the recoverable card list. |
| `POST /deck-tombstones/{id}/restore` | Resurrect a deleted deck as a NEW deck from the tombstone recipe (optional `name` when the original is taken; missing catalog cards skipped + reported; tombstone gains `restored_deck_id`). |
| `GET/POST /graded`, `PUT/DELETE /graded/{id}` | Grading pipeline: list portfolio (declared totals, market compare), track a copy (capped at owned count per finish; POST returns `resolved` printing + `other_printings`), advance lifecycle (stamps AND clears dates on transitions both directions; `declared_value<0` clears to NULL), remove. Card detail shows a Collector grading panel; `qty_free`/deck `free`/donor pulls all exclude submitted+graded copies. |
| `POST /decks/import` | Text list import: `overwrite`, `strict` (422 with warnings), idempotent (`unchanged`). |
| `GET /decks/{id}/buildable` | Free-copy check with per-card shortfalls (sealed decks: pool check instead). |
| `POST /decks/{id}/pool/import` | Add/replace a sealed deck's pool from a text list. |
| `DELETE /decks/{id}/pool/{card_id}` | Remove a card from a sealed pool. |
| `GET /decks/{id}/export` | Text list + composition + Core legality. |
| `GET /decks/{id}/export.csv` | Dreamborn-compatible CSV download (variant-row schema). |
| `PATCH /decks/{id}/meta` | Inline strategy/notes update (empty string clears). |
| `PUT /decks/{id}/in_use` | Toggle allocation; 409 lists donor decks + `after_pull_missing`; `pull_from_decks=true` un-builds donors, `force=true` overrides. |
| `POST /decks/{id}/clone` | Duplicate as a new unbuilt version. |
| `GET /allocation-conflicts` | Cards claimed by built decks beyond owned copies. |
| `GET/POST /events`, `GET/PUT/DELETE /events/{id}` | Event CRUD; PUT is the post-event partial update (replaces event-level observations when given). |
| `POST /events/{id}/matches` | Log a round (unique per round; `overwrite` replaces). |
| `DELETE /matches/{id}` | Delete a round. |
| `GET/POST /venues`, `PUT /venues/{slug}` | Venue registry (nearest-first; retire with `active=false`). |
| `GET /matchlog/ink-pairs` | Meta stats (`store`, `last_events`, `event_type`). |
| `GET /matchlog/cut-list?deck_id=` | Never-MVP / dead-mention analysis (`event_type` filter). |
| `GET /matchlog/stats?deck_id=` | Win-rate analytics (overall, play/draw, game no., loss modes, shapes, per deck; `event_type` filter). |
| `PUT /decks/{id}/wanted` | Flag/unflag a deck for the want list. |
| `GET /wantlist` | Aggregated, priced shopping list across wanted decks (rows carry `legal_weeks_left`); skipped cards listed separately; `text` + `tcg_text` (TCGplayer Mass Entry card codes) exports. |
| `POST /wantlist/skips`, `DELETE /wantlist/skips/{card_id}` | Remove/restore one card on the aggregated list without unflagging decks. |
| `POST /wantlist/clear` | Unflag every wanted deck (empties the deck-derived list; skips kept). |
| `GET/POST /wantlists`, `DELETE /wantlists/{id}` | Named want lists ("Want for Rainbow Hunny"), optionally deck-linked — a linked list auto-includes that deck's live shortfall. |
| `PUT /wantlists/{id}/cards` | Upsert a card on a named list by id or name (standard printing preferred; qty=0 removes). |
| `POST/GET /duels/logs`, `GET/DELETE /duels/logs/{id}` | Store / list (`match_id` filter) / read / delete full duels.ink game logs (delete is used by overwrite re-imports). |
| `GET /duels/coverage-priority` | Cards seen in real games vs engine coverage, ranked by play frequency. |
| `POST /duels/scout` | Auto-draft a sim-only opponent deck from real games (`inks`, `shape`, `handle`, `save`, `covered_only`). Upserts only onto `created_source='scout'` decks; any other name collision 409s (guard added after this path could bypass the tombstone system). |
| `GET /duels/replay-corpus` | Real-game corpus for the engine's replay validator (card_map + replayable flag; quarantined logs excluded unless `include_excluded`). |
| `POST /duels/replay-validations`, `GET /duels/replay-status` | Engine posts per-game verdicts / per-build health + divergences. |
| `GET /sim/calibration` | Sim vs real win rates per matchup, Wilson CIs, divergence verdicts. |
| `GET /sim/runs/{id}` | One run with its analysis blob (tapes, aggregates, turning points) — backs the `/sim/{id}` detail page. |
| `POST /sim/runs/{id}/analysis` | Replace one FINISHED run's analysis only; cannot touch wins/losses/status. The backfill path for runs that predate the tape, or that were queued with analysis off. |
| `/sim/*` (runs, results, compare, coverage) | Sim-engine pipeline endpoints — see `api/app/routers/sim.py` and the Lorcana-Sim repo. `queue_sim` persists `opponent_policy`/`require_build` (a result is uninterpretable without the opponent pilot); the web Sim page's paired deltas and re-runs carry them too. |
