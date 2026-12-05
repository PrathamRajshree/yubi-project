# Decisions (minor ambiguities, safest reasonable option)

| # | Question | Decision | Why |
|---|---|---|---|
| D1 | The PDF does not define "breach". | Three classes: **trade-induced** (our basket leaves a limit violated or makes it worse; enforced at 0), **passive** (prices or the ageing horizon move a holding past a limit with no trade; detected at valuation, cured the same period), **uncured** (passive breach still open after the period's trading). All three are reported. | A rally can push a weight past its cap with no trade; claiming zero of those would be false. |
| D2 | Class bands in the architecture have lower bounds. | Class lower bounds are soft (allocator targets); only upper caps are hard. Cash is never capped. | Hard lower bounds can make "sell to cash" illegal, so no safe state would exist. |
| D3 | Unsuitable holdings (e.g. horizon expiry, mandate tightening). | Counted as a violation of their full weight (`R19_UNSUITABLE_HOLDING`), so cure mode must reduce them. | One mechanism (excess vector) for every limit. |
| D4 | Turnover cap vs cures. | Sell-only baskets are exempt from `R15_TURNOVER`. | A turnover cap must never block de-risking. |
| D5 | Execution price. | Decision at the close of the period's first day; fills at that same close plus costs. Data dated after it is never read (test: `test_no_look_ahead...`). | Simple, deterministic, no look-ahead. Slippage is modelled by the half-spread. |
| D6 | ORM. | Plain psycopg 3 with SQL, no SQLAlchemy. | Every statement in the transaction is visible and defensible; one less dependency. |
| D7 | `price` table. | Not stored; prices are regenerated from the seed or loaded from CSV and identified by a digest stored in `run.config`. | Saves ~15k rows per run; determinism is already guaranteed by the seed/digest. |
| D8 | `order_line.qty CHECK > 0`. | Not enforced on `order_line` (rejected hostile lines are stored verbatim for audit); enforced on `fill` (`qty > 0`). | Audit must show exactly what was attempted. |
| D9 | Halted instruments in covariance. | Gaps inside the covariance window are forward-filled. | Understates a halted asset's variance; listed as a known weakness. |
| D10 | Verifier scope. | Independent recomputation of position, sector, class and suitability limits, cash, quantities, ledger, approvals and audit chain. The volatility ceiling is enforced by the kernel but not re-verified. | An independent covariance estimate is a second model to defend; out of time. |
| D11 | Unplaceable strategic weight (no suitable instrument in a class). | Goes to cash. | Safest; costs invested ratio, which is reported. |
| D12 | `make run` vs dashboard. | `make run` runs the 50 x 24 simulation, prints the report and exits (timed). `make serve` starts API + dashboard on :8000. | The 3-minute requirement is about the end-to-end run. |
| D13 | Determinism scope. | Same image and CPU architecture. `run_hash` excludes run ids and timings. | Floating-point BLAS results can differ across architectures. |
| D14 | Benchmark. | Period-0 strategic weights, monthly rebalanced, frictionless. The buy-and-hold baseline was cut. | Time. |
| D15 | Commit identity. | Pratham Rajshree <prathamrajshree@gmail.com>, as instructed by the user. | User instruction overrides the goal text. |
