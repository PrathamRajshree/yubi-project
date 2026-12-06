# Invariants, testing, benchmarks

## Invariants
| ID | Invariant | Enforced by | Proof |
|---|---|---|---|
| I1 | No fill outside mandate or suitability | kernel in TX | Hypothesis: random mandates and hostile baskets |
| I2 | No trade-induced exposure breach | kernel on post-state | exact-limit and limit+1 unit cases; verifier |
| I3 | Cash >= 0 | kernel, CHECK | costs exceeding cash by 0.01 |
| I4 | No oversell | kernel, CHECK, row lock | concurrent sells of one position |
| I5 | No duplicate execution | UNIQUE key and order_line | 50 threads, same key: one fill set |
| I6 | No execution without approval | FK + trigger, single entry point | direct INSERT of a fill fails; import contract |
| I7 | Rejection changes no portfolio state | single TX | snapshot before/after (audit rows excluded) |
| I8 | Everything auditable | audit in same TX | each fill and rejection has one event; tampering detected |
| I9 | Cash and holdings reconcile | ledger | `cash = capital + sum(cash_delta)`, `qty = sum(qty_delta)`, `nav = cash + sum(qty*price)`, exact |
| I10 | Concurrency safe | FOR UPDATE, version | competing buys that fit alone but not together |
| I11 | Deterministic | section 7 of architecture | two processes same hash; shuffled client order and parallel mode same hash |

Fault injection for I7/I9: raise after each write step inside the transaction and assert nothing persisted.

## Test layers
- Unit: metrics against hand calculations, rounding, every rule at its boundary.
- Property (Hypothesis): arbitrary states and baskets; approved implies verifier-clean.
- Integration: API to database, full 50 x 24 run.
- Concurrency: real PostgreSQL, real threads, barrier start, repeated many times.
- Adversarial: scenario list in architecture section 8; rogue allocator for a full run.
- Mutation check: disable one rule by test fixture; the verifier must report violations. This shows the zero is not vacuous.
- Out-of-sample: unseen seeds and a second client file with different instruments.

Tests find bugs; they do not prove absence. Say "tested under these conditions".

## Benchmarks (`make bench`)
Record CPU, cores, RAM, OS, Docker limits, Python and Postgres versions, git SHA, seed.
Warm-up run discarded; at least 10 repetitions; report median, p95, p99 and spread.

| Metric | Workload |
|---|---|
| Full simulation wall time, per-stage split | 50 clients x 24; then 500 |
| Order baskets/s, commit latency | 1, 8, 32 concurrent writers, distinct vs same portfolio |
| API latency | main GETs at 1 and 20 concurrent users |
| Peak RSS | 50 and 500 clients |
| Stress overhead | base vs crash scenario |
| Quant results | at least 30 seeds: breaches, rejections, invested ratio, tracking error, turnover, return, Sharpe, drawdown, against both baselines |

No numbers are written anywhere until this produces them.

## Expected 10x bottlenecks (hypotheses to measure)
| Likely bottleneck | Remedy |
|---|---|
| SLSQP per client, GIL-bound | process pool by client; proposals are pure functions. Later a real QP solver |
| Row-by-row inserts | bulk insert per basket, connection pool sizing |
| Repeated covariance work | compute once per period, share |
| Sequential orchestrator | Postgres job queue with `SKIP LOCKED`, several workers |
| Dashboard aggregates | per-period summary table, indexes |
| Ledger growth | partition by run |

## Added after the self-review (phases 1-4)

- `tests/unit/test_horizon_exit.py`: an instrument that ages out at the next decision is neither
  targeted nor kept, forces a rebalance, and is exited by the fallback.
- `tests/unit/test_agents.py`: the negotiation protocol with scripted agents (risk challenge,
  compliance rejection, bounded revisions, vetoes) and the risk agent's objection rules.
- `tests/unit/test_screen.py`: Hypothesis property, the monitor's float pre-screen never hides a
  breach; it defers at the exact limit, on unsuitable holdings and on missing prices.
- `tests/unit/test_attribution.py`: the return-gap identity reconciles exactly; CIs are
  deterministic.
- Integration: month-end breaches measured by the verifier (0 on seed 42) and detected under a
  disabled rule; daily monitor vs monthly-only under the equity crash; agent messages logged
  with compliance last; screen on/off gives identical hashes; attribution reconciles on a run.
