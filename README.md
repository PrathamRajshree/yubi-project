# PortfoGuard

Yubi Campus Challenge, **Problem 5: Autonomous Portfolio Management System**.

PortfoGuard manages 50 client accounts over a simulated 24-month horizon. Its safety design
rests on one idea: **the trade proposer is untrusted**. Agents suggest baskets. An independent
compliance kernel decides, inside the same database transaction that executes, under a row lock
on the portfolio. Replace the optimiser with a hostile random order generator and the
invariants still hold (`make attack`).

No LLM is used anywhere at runtime: every decision is deterministic and reproducible from a seed.

## One-command run

Requires Docker with Compose v2 and `make`. Nothing else is needed on the host.

```bash
make run
```

This builds the image (Python service plus the React dashboard), starts PostgreSQL, runs
50 clients × 24 months on the sample data, runs the independent verifier and prints the
report and the total wall time. Measured on the development machine from a fresh clone:
`docker compose build --no-cache` 22 s, then `make run` 14 s (simulation 5.0 s), 36 s in all.
See `bench/RESULTS.md` for repeated measurements.

`docker compose` is required, not a bare `docker run`, because the system needs PostgreSQL:
row locks, constraints and triggers are part of the safety argument.

| Command | What it does |
|---|---|
| `make run` | build + full 50 × 24 run + verifier + report (timed) |
| `make serve` | run once, then serve the API and dashboard at http://127.0.0.1:8000 |
| `make attack` | full run with the rogue allocator (random hostile baskets) |
| `make test` | full test suite (133 tests, pytest -v) in a container against real PostgreSQL 17 |
| `make lint` | ruff, ruff format, mypy --strict, import-linter boundary contracts |
| `make bench` | benchmarks → `bench/results.json`, `bench/RESULTS.md` (several minutes) |
| `make down` / `make clean` | stop containers / remove images |

CLI options (inside the container, `portfoguard run --help`): `--seed`, `--periods`,
`--clients FILE`, `--instruments FILE`, `--prices CSV`, `--allocator optimizer|rogue`,
`--scenario NAME` (repeatable: `equity_crash`, `rate_shock`, `single_name_gap`, `halt`,
`spread_widening`, `mandate_tightening`), `--workers N`, `--json FILE`.
The exit code is non-zero if the verifier finds any invariant violation.

## Architecture

A modular monolith in one Python package plus PostgreSQL; full detail in `docs/ARCHITECTURE.md`.

- **Agents propose, they never write.** The market agent builds a point-in-time snapshot
  (marks, tradable set, 252-day covariance shrunk 20% to the diagonal) from prices dated ≤ t.
  The allocation agent turns each mandate into strategic weights (a capped water-fill over
  suitable instruments) and solves a tracking problem with SLSQP under buffered position,
  sector, class and volatility limits. The rogue allocator replaces it with random hostile baskets.
- **The compliance kernel decides.** It imports only `domain/` and evaluates the *final*
  post-basket state (rules R00–R20, fail-closed). It runs inside the execution transaction.
- **Execution is the only writer**: one transaction per basket under the portfolio row lock.
- **The database is a second guard**: `CHECK (cash >= 0, qty >= 0)`, unique idempotency keys,
  a trigger that refuses fills without an approved decision, append-only ledger, audit and fills.
- **The verifier is independent**: it may not import compliance, agents or execution
  (import-linter). It replays the ledger and recomputes cash, quantities, every exposure limit,
  suitability and the volatility ceiling (own covariance code in `quant/risk_check.py`), plus
  the audit hash chain.
- Money, prices and quantities are `Decimal`/integers; floats exist only in `quant/`.

## Execution flow (one client, one period)

```
prices <= t ──► Market agent ──► Snapshot(t): marks, tradable set, shrunk covariance
                                      │
portfolio ──► valuation ──► passive breach detection (recorded)
                                      │
            Allocation agent (SLSQP tracking optimiser)  or  Rogue allocator
                                      │  basket proposal (untrusted)
                                      ▼
  ┌──────────── one PostgreSQL transaction ─────────────────────────────┐
  │ insert basket (idempotency key, ON CONFLICT DO NOTHING)             │
  │ SELECT portfolio ... FOR UPDATE            (the only lock)           │
  │ kill switch, stale-snapshot check                                    │
  │ Compliance kernel on the locked state's FINAL post-basket state      │
  │ reject → decision + audit row            approve → fills, ledger,    │
  │                                          holdings, cash, audit row   │
  └──────────────────────────────── commit ─────────────────────────────┘
                                      │
  rejected while in breach ──► deterministic sell-only cure basket (same path)
                                      │
            uncured breach detection ──► after the last period: independent Verifier
```

## Repository layout

```
src/portfoguard/
  domain/        types, Decimal money, basket effect, canonical JSON/ids (no I/O)
  quant/         factor-model price generator, covariance, metrics, SLSQP optimiser (floats live here)
  market/        input loading + validation (pydantic), client-book generator
  agents/        market (snapshot), allocation (+ cure fallback), rogue
  compliance/    exposure maths and the kernel; imports only domain (enforced by import-linter)
  execution/     the only writer of portfolio state: one transaction per basket
  orchestrator/  period loop, stress scenarios, report
  verify/        independent verifier; may not import compliance, agents or execution
  db/            schema.sql (constraints, approval trigger, append-only triggers)
  api/           FastAPI /api/v1 + static dashboard
  bench.py, cli.py
src/frontend/    React + Vite + TypeScript dashboard (every figure comes from the API)
tests/           unit/ invariants/ concurrency/ integration/
data/            instruments.json, clients.json (50 mandates), profiles.json
docs/            ARCHITECTURE, TESTING, DECISIONS, AI_LOG, DEFENSE
```

## API (`make serve`, http://127.0.0.1:8000)

| Method and path | Purpose |
|---|---|
| `GET /health` | liveness |
| `GET /api/v1/runs`, `GET /api/v1/runs/{id}` | runs and their status |
| `GET /api/v1/runs/{id}/summary` | stored report, AUM and benchmark series |
| `GET /api/v1/runs/{id}/portfolios[/{client}]` | per-client metrics; detail: mandate, holdings, NAV, breaches, decisions, trades |
| `GET /api/v1/runs/{id}/rejections`, `/breaches?cls=`, `/audit/{client}` | rejected baskets by rule, breach events, audit chain |
| `GET /api/v1/runs/{id}/verify` | rerun the independent verifier now |
| `POST /api/v1/runs/{id}/orders` | manual basket; `Idempotency-Key` header required; same key + different payload → 409 |
| `POST /api/v1/runs/{id}/halt`, `/resume` | kill switch (halted baskets are rejected with R18) |
| `POST /api/v1/stress` | run scenarios against an unstressed same-seed twin |

Request bodies are validated by pydantic and unknown fields are rejected (422); manual orders go
through the same execution path and kernel as the agents.

**No authentication.** Any caller that can reach the API can place manual orders and use the
kill switch. Compose therefore publishes the port on `127.0.0.1` only (`127.0.0.1:8000:8000`), so
it is reachable from this machine and nowhere else. Do not publish it on another interface
without putting authentication in front of it. The dashboard (`src/frontend/`) computes nothing it displays as a fact.

## Testing

`make test` runs `pytest -v` in the dev image against a real PostgreSQL 17 container: no
SQLite, no mocks for concurrency. Layout: `tests/unit/` (kernel rules at exact limit and
limit + 1 unit, Hypothesis property test, inputs, quant, allocation water-fill, baselines),
`tests/invariants/` (I6–I9 with fault injection after every write step),
`tests/concurrency/` (64 threads: same idempotency key, competing buys, concurrent sells),
`tests/integration/` (full runs, rogue allocator, mutation checks for disabled rules
including the volatility rule, six scenarios, look-ahead, CSV input, out-of-sample book, API).
`make lint` runs ruff, ruff format, mypy --strict and the import-linter contracts.

## Benchmark methodology

`make bench` (several minutes) writes `bench/results.json` and `bench/RESULTS.md`, including
environment details (CPU, memory, cgroup limits, OS, PostgreSQL version and storage, Python,
BLAS threads, git SHA). It measures:

- 50 × 24 simulation wall time: one discarded warm-up, then 10 repetitions (median, p95, p99,
  stdev) with a stage split; a 500-client run; an equity-crash run; peak RSS.
- Execution throughput through the full engine (lock, kernel, fills, ledger, audit) with 1, 8
  and 32 writers, on distinct portfolios and on one contended portfolio (p50/p95/p99 latency).
- The rogue allocator over 50 × 24, with rejections by rule.
- 30 market seeds: breach counts, invested ratio, tracking error, and return, volatility,
  Sharpe, drawdown and turnover for the portfolio, a monthly-rebalanced baseline and a
  buy-and-hold baseline. Baselines are frictionless and ignore horizon ageing and the
  volatility ceiling, so they are references, not compliant alternatives. Sharpe from 24
  monthly points is descriptive only.

Run it with nothing else using the machine; numbers are from one laptop under WSL2.

## Invariants and where they are proved

| ID | Invariant | Tests |
|---|---|---|
| I1 | No fill outside mandate or suitability | `test_i1_suitability_rules`, `test_i1_i2_property_approved_basket_is_clean` (Hypothesis) |
| I2 | No trade-induced exposure breach | `test_i2_*` exact-limit and limit+1-unit cases, verifier in every full run |
| I3 | Cash ≥ 0 | `test_i3_cash_exactly_enough_approved_and_one_paisa_short_rejected`, DB CHECK |
| I4 | No oversell | `test_i4_oversell_rejected`, `test_i4_concurrent_sells_never_oversell` (64 threads) |
| I5 | No duplicate execution | `test_i5_same_key_50_threads_one_fill_set` (64 threads), altered-payload conflict |
| I6 | No execution without approval | `test_i6_fill_without_approval_rejected_by_database`, append-only, single writer |
| I7 | Rejection changes no state | `test_i7_rejection_changes_no_portfolio_state`, kill switch, fault injection |
| I8 | Everything auditable, tamper-evident | `test_i8_every_decision_audited_and_tampering_detected` |
| I9 | Cash and holdings reconcile with the ledger | `test_i9_*`, fault injection after every write step |
| I10 | Concurrency safe | `test_i10_competing_buys_fit_alone_not_together`, `test_i10_limit_respected_under_concurrency` |
| I11 | Deterministic | `test_i11_same_seed_same_hash_shuffled_and_parallel`, `test_i11_different_seed_different_hash` |

Also: rogue allocator full run, mutation check (disable rules → the verifier must report
breaches), six stress scenarios, an out-of-sample universe and client book, a CSV price file
with malformed rows, a no-look-ahead test and malformed-input tests.

**Breach classes.** *Trade-induced*: our basket leaves a limit violated or makes a violation
worse, enforced at zero. *Passive*: prices or the ageing horizon push a holding past a limit
with no trade; detected at valuation and cured the same period. *Uncured*: passive breaches
still open after trading. All three are reported; see `docs/DECISIONS.md`.

## Inputs (nothing hardcoded)

- `data/instruments.json`: universe and factor-model parameters (validated: ratings 1-5,
  PSD correlations, unique ids).
- `data/clients.json`: 50 mandates generated once from `data/profiles.json`
  (`portfoguard gen-clients --n 50 --seed 2026`) and committed. It includes awkward clients:
  tiny capital, many banned sectors, a 12-month horizon.
- Prices are generated from the seed, or loaded from `--prices file.csv` (`day,instrument_id,close`).
  Missing, zero, negative or non-numeric closes make an instrument untradable that day; so do
  stale closes (`--stale-days`, default 5 identical closes in a row) and implausible one-day moves
  (`--max-jump`, default |ln ratio| 0.9). A duplicate `(day, instrument_id)` row rejects the file.

## Determinism

Same seed ⇒ same `run_hash` (a hash of the per-client audit chain heads, sorted by client id),
independent of client order and worker count. Inside the pinned image: `PYTHONHASHSEED=0`,
single-threaded BLAS, UUIDv5 ids, no wall clock in hashed data, optimiser weights rounded to
6 dp before integer sizing. Scope: same image and CPU architecture.

## Windows

Run the same commands from WSL2 with Docker available inside WSL. This checkout was developed
under `/mnt/c/...` from WSL. A checkout on the Linux filesystem builds faster.

## Known limitations

See `SUBMISSION.md` and `docs/DECISIONS.md`: the API has no authentication and is published on
127.0.0.1 only; synthetic data only; halted assets' variance is
understated; about 9.5% of NAV stays in cash (mandate cash targets plus weight with no suitable
instrument, see D19); the portfolio trails both frictionless baselines on return and Sharpe
while running lower volatility and drawdown; the verifier's covariance follows the same model
specification as the kernel's, so it checks the implementation, not the model.
