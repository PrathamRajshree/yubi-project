# Architecture

## 1. Stack
| Choice | Why |
|---|---|
| Python 3.12, FastAPI, Pydantic | typed contracts, validated input |
| PostgreSQL, SQLAlchemy 2 (sync), psycopg 3 | row locks and constraints are part of the safety argument; async adds complexity with no gain here |
| NumPy, SciPy (SLSQP) | about 20 variables; no extra solver dependency |
| React, Vite, TypeScript, Tailwind, Recharts | static build served by FastAPI, one runtime container |
| Pytest, Hypothesis | property tests are the strongest evidence for invariants |
| import-linter, ruff, mypy | architectural boundaries checked, not promised |
| Docker Compose, uv lock | reproducible |

Plain `schema.sql` at startup instead of migrations: one schema version, nothing to upgrade.

## 2. Flow (one client, one period)
```
Market snapshot(t) -> Valuation -> Risk -> Allocation -> basket proposal
        -> [TX: lock portfolio -> Compliance -> Execution -> ledger + audit] -> commit
        -> independent Verifier (recomputes from ledger)
```
Compliance runs **inside** the execution transaction against the locked state. A check done before the lock is a time-of-check/time-of-use bug.

Modular monolith. Agents communicate by immutable dataclasses through the orchestrator, never with each other.

## 3. Components

Added after the self-review: `agents/risk.py` (basket review), `domain/messages.py` (typed
messages), `orchestrator/negotiation.py` (bounded revise loop, compliance last),
daily monitor in `orchestrator/loop.py` with `orchestrator/screen.py` + `quant/screen.py`
(float pre-screen), `orchestrator/attribution.py` + `quant/attribution.py` (return-gap
split). Tables added: `agent_message`; column `basket.day`. See D22-D26 in DECISIONS.md.
| Component | In -> Out | Method / structures | Depends | On failure | Tests |
|---|---|---|---|---|---|
| Market agent | prices <= t -> MarketSnapshot (prices, covariance, regime flag) | log returns, 252-day window, fixed-intensity shrinkage; NumPy arrays in fixed instrument order | data | missing/stale/non-positive price: mark instrument untradable | look-ahead, PSD, bad input |
| Risk agent | holdings, snapshot, mandate -> RiskReport | exposures, ex-ante vol, HHI, drawdown | market | report incomplete: no new buys | hand-computed cases |
| Allocation agent | report, mandate, strategic weights -> proposal | constrained optimisation (section 5) | risk | solver fails or output infeasible: hold, or de-risk to cash if breached | constraint satisfaction, fallback |
| Compliance kernel | locked state, basket, snapshot, mandate -> Decision(approve/reject, rule codes) | pure functions, Decimal, ordered rule list | domain only | any exception: reject (fail closed) | boundaries to the paisa, properties |
| Orchestrator | run config -> period workflow | state machine; deterministic client order; run-level advisory lock | all | one client fails: quarantine it, continue others, report | resume, double-step |
| Execution engine | proposal + key -> fills or rejection | single transaction | compliance, DB | rollback everything | idempotency, concurrency |
| Verifier | ledger, valuations -> violations | recomputation sharing only domain types | domain, DB | non-zero fails the run | mutation check |

No further agents. The verifier is a check, not an agent. A kill switch (halt a run or client) is a flag read inside the transaction.

## 4. Data model
| Table | Key columns | Guarantees |
|---|---|---|
| instrument | id, asset_class, sector, issuer, risk_rating 1-5, min_horizon_months | |
| price | dataset_id, instrument_id, day, close | PK; `CHECK close > 0`; append-only |
| client | id, name, capital | |
| mandate_version | client_id, version, effective_period, risk_score, horizon, limits JSONB, allowed classes, banned sectors | immutable |
| run | id, seed, dataset_id, config_hash, current_period, status, run_hash | |
| portfolio | (run_id, client_id), cash NUMERIC(18,2), version | `CHECK cash >= 0`; the lock target |
| holding | (run_id, client_id, instrument_id), qty BIGINT | `CHECK qty >= 0` |
| basket | id, run_id, client_id, period, idem_key, payload_hash, snapshot_id, mandate_version, status | `UNIQUE(run_id, idem_key)` |
| order_line | basket_id, instrument_id, side, qty | `CHECK qty > 0` |
| compliance_decision | basket_id, verdict, rule_results JSONB, policy_hash | `UNIQUE(basket_id)` |
| fill | order_line_id, qty, price, cost, decision_id | `UNIQUE(order_line_id)`; trigger requires an approved decision for the same basket |
| ledger_entry | run_id, client_id, seq, type, cash_delta, qty_delta, fill_id | append-only trigger |
| valuation | run_id, client_id, day, nav, cash, metrics | PK |
| breach_event | client, period, class, rule, opened, cured | |
| audit_event | run_id, client_id, seq, payload, prev_hash, hash | append-only, hash-chained per client |

Relations: client 1-n mandate_version; run 1-n portfolio 1-n holding; basket 1-n order_line 1-1 fill; basket 1-1 compliance_decision.

## 5. Financial model

**Market data.** Daily, 21 days per month, 24 months plus 12 months of warm-up. About 20 instruments (equities, bond series, ETFs, cash). Seeded factor model:
`r_i,t = mu_i*dt + beta_i . f_t + eps_i,t`, with factors for equity, rates and credit, and a two-state (calm/stress) Markov switch on factor volatility and correlation. `PCG64` with a `SeedSequence` child per stream.
Assumptions: bonds are total-return series (no coupon schedule or maturity); ETFs are classed by underlying asset class and have no look-through; no dividends, FX or tax.

**Clients.** 50 generated from a seed, committed as data: 3 to 5 risk profiles, horizons, capital, banned sectors, class bands, position and sector caps, volatility ceiling. Include awkward ones: tiny capital, banned-sector heavy, short horizon.

**Allocation.** Let `s` be the profile's strategic weights (restricted and renormalised to suitable instruments, then projected into limits), `w0` current, `w = w0 + u - v`:

```
min  (w-s)' S (w-s) + eta*||w-s||^2 + kappa * c'(u+v)
s.t. sum(w) = 1 - cost_reserve;  u, v >= 0
     0 <= w_i <= cap_i - buffer         (w_i = 0 if unsuitable or banned)
     L_class + buffer <= A w <= U_class - buffer
     sector/issuer caps - buffer
     w' S w <= (sigma_max - buffer_vol)^2
```
Cash is an element of `w`. The u/v split keeps the cost term smooth. Rebalance only on drift beyond a band, a breach, or a mandate change.
Mandates must always allow cash up to 100% as a hard limit (a cash target is soft), so a safe state always exists.

**Sizing.** Target value / price, floored to whole units; sells before buys; re-check cash after costs.
**Costs.** `cost = notional * (commission_bps + half_spread_bps) + fixed_fee`, rounded half-even to 2 dp. Stress widens spreads.
**Valuation and metrics.** `NAV = cash + sum(qty*price)`; return `NAV_t/NAV_{t-1} - 1` (no external flows); vol `std(r_m)*sqrt(12)`; Sharpe `mean(r_m - rf_m)/std(r_m - rf_m)*sqrt(12)`; max drawdown on daily NAV; HHI `sum(w_i^2)`.
**Baselines.** Buy-and-hold of `s`, and monthly unbuffered rebalance to `s`.

**Why buffers do not guarantee anything.** If one asset at weight w gains r relative to the rest, its new weight is `w(1+r)/(1+wr)`. At w=0.20, r=0.5 that is 0.27. No fixed buffer covers arbitrary moves, hence detect-and-cure.

## 6. Execution and compliance

Idempotency key: `run:client:period:purpose`. IDs are UUIDv5 of the same.

One transaction per basket:
1. Insert basket with `ON CONFLICT DO NOTHING`. Existing key with same payload hash returns the original result; different hash returns 409.
2. `SELECT ... FOR UPDATE` on the portfolio row.
3. Check kill switch, snapshot period equals run period (stale data), portfolio version.
4. Compliance evaluates the **final** post-basket state including costs.
5. Reject: store decision and audit row, commit. Portfolio, holdings and ledger untouched.
6. Approve: fills, ledger, holdings, cash, version+1, audit row, commit together.

Baskets are all-or-nothing, so intermediate states are never visible. READ COMMITTED is enough because every portfolio write takes the same row lock; one lock per transaction means no lock-order deadlock.

**Rules** (stable codes): known instrument, tradable, positive integer qty, no same-instrument buy and sell, asset class allowed, sector not banned, risk rating <= client score, instrument horizon <= remaining horizon, position/sector/class limits, volatility ceiling, concentration, cash >= 0, qty available, turnover cap.
**Cure mode:** if the pre-state is in breach, approve only if no violation magnitude increases, at least one falls, and no unsuitable instrument is bought.

**Enforcement layers.** Application: kernel. Transaction: lock, atomicity, version. Database: CHECK, UNIQUE, approval trigger, append-only triggers. Be precise in the defense: exposure and suitability limits are enforced in the application under the lock, **not** by the database. The verifier is the second line for those.

## 7. Determinism
Pinned image; single-threaded BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`); weights rounded to 6 dp before sizing; stable sort keys; no wall clock in hashed data. `run_hash` = hash of per-client chain heads sorted by client id, so parallel execution order does not matter. Guarantee scope: same image and CPU architecture. Do not claim bit-identical results across architectures.

## 8. Stress and adversarial scenarios
Equity crash; rate shock; correlation spike; single-name gap up (concentration drift); halted instrument; missing, stale, zero or NaN price; spread widening; mid-run mandate tightening; infeasible mandate (quarantine); horizon expiry making a holding unsuitable; duplicate and replayed requests; same key with altered payload; forged basket posted to the API.

## 9. API (`/api/v1`)
| Method, path | Purpose |
|---|---|
| POST /runs | create (seed, dataset, config) |
| POST /runs/{id}/step, /advance | one or n periods (idempotent by target period) |
| POST /runs/{id}/halt, /resume | kill switch |
| GET /runs/{id}, /runs/{id}/summary | status, compliance statistics, run hash |
| GET /runs/{id}/portfolios | all 50 |
| GET /runs/{id}/portfolios/{cid} | holdings, mandate, limits usage |
| GET .../{cid}/performance, /risk, /trades, /decisions | series and logs |
| GET /runs/{id}/rejections, /breaches, /audit | filterable, paginated |
| POST /runs/{id}/stress | schedule a scenario for a future period |
| POST /runs/{id}/orders | manual basket with `Idempotency-Key`; same compliance path |
| GET /runs/{id}/verify | independent verifier and chain check |
| GET /health | readiness |

No endpoint writes holdings or cash directly.

## 10. Frontend
```
AppShell (run selector, SimulationControls)
├─ /                Overview: KpiRow, ComplianceStats, AumChart, BreachFeed
├─ /portfolios      PortfolioTable (sort, filter)
├─ /portfolios/:id  MandateCard, AllocationDonut, PerformanceChart,
│                   RiskPanel (LimitGauge[]), TradeTable, DecisionTimeline
├─ /compliance      RejectionTable -> RuleBreakdownDrawer, VerifierResult
├─ /stress          ScenarioForm, before/after comparison
└─ /audit           AuditLog, ChainStatus
```
Every number comes from the API. A "Submit hostile order" button on /compliance shows a live rejection: the best 30 seconds of a demo.

## 11. Repository
```
README.md  SUBMISSION.md  Dockerfile  Makefile  docker-compose.yml  pyproject.toml  uv.lock  CLAUDE.md
src/portfoguard/
  domain/        types, money, mandate (no I/O)
  quant/         returns, covariance, metrics, optimiser
  market/        generator, loader, validation
  agents/        market, risk, allocation
  compliance/    rules, kernel
  execution/     engine, ledger
  orchestrator/  loop, scenarios
  verify/        independent verifier
  db/            schema.sql, repositories
  api/  cli.py
src/frontend/
tests/  unit/ integration/ invariants/ concurrency/ adversarial/
data/   instruments.json  clients.json
bench/  docs/
```

## 12. Docker and reproducibility
Multi-stage Dockerfile: Node builds the UI, Python slim runs it, base images pinned by digest, non-root. Compose: `db` (healthcheck) + `app`.
`make run`: compose up, wait healthy, simulate 50 x 24, verify, print report, leave dashboard on :8000. Also `make test`, `make bench`, `make attack`, `make clean`.
Risk: an evaluator may try bare `docker run`. README must say compose is required and why; the PDF accepts `make run`.
