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
report and the total wall time. On the development machine the whole command, including the
image build with cached base images, took 46 s; see `bench/RESULTS.md` for measured numbers.

`docker compose` is required, not a bare `docker run`, because the system needs PostgreSQL:
row locks, constraints and triggers are part of the safety argument.

| Command | What it does |
|---|---|
| `make run` | build + full 50 × 24 run + verifier + report (timed) |
| `make serve` | run once, then serve the API and dashboard at http://127.0.0.1:8000 |
| `make attack` | full run with the rogue allocator (random hostile baskets) |
| `make test` | full test suite (pytest -v) in a container against real PostgreSQL 17 |
| `make lint` | ruff, ruff format, mypy --strict, import-linter boundary contracts |
| `make bench` | benchmarks → `bench/results.json`, `bench/RESULTS.md` (several minutes) |
| `make down` / `make clean` | stop containers / remove images |

CLI options (inside the container, `portfoguard run --help`): `--seed`, `--periods`,
`--clients FILE`, `--instruments FILE`, `--prices CSV`, `--allocator optimizer|rogue`,
`--scenario NAME` (repeatable: `equity_crash`, `rate_shock`, `single_name_gap`, `halt`,
`spread_widening`, `mandate_tightening`), `--workers N`, `--json FILE`.
The exit code is non-zero if the verifier finds any invariant violation.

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
  Missing, zero, negative or non-numeric closes make an instrument untradable that day.

## Determinism

Same seed ⇒ same `run_hash` (a hash of the per-client audit chain heads, sorted by client id),
independent of client order and worker count. Inside the pinned image: `PYTHONHASHSEED=0`,
single-threaded BLAS, UUIDv5 ids, no wall clock in hashed data, optimiser weights rounded to
6 dp before integer sizing. Scope: same image and CPU architecture.

## Windows

Run the same commands from WSL2 with Docker available inside WSL. This checkout was developed
under `/mnt/c/...` from WSL. A checkout on the Linux filesystem builds faster.

## Known limitations

See the end of `SUBMISSION.md` and `docs/DECISIONS.md`: synthetic data only; the verifier does
not re-check the volatility ceiling; halted assets' variance is understated; the median client
holds a large cash share because unsuitable-class targets go to cash.
