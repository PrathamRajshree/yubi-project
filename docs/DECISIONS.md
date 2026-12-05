# Decisions (minor ambiguities, safest reasonable option)

## Idle-cash diagnosis (D19), base run seed 42, 50 clients, periods 1-23 (1,150 client-periods)

Mean share of NAV held in cash, by cause (`portfoguard diagnose-cash`). "Unplaceable" is
strategic weight with no suitable instrument or no room under any cap.

| cause | before | after (a) water-fill | after (a)+(b) instruments | after (a)+(b)+(c) cash tracking |
|---|---|---|---|---|
| mandate cash target | 0.0620 | 0.0620 | 0.0620 | 0.0620 |
| class not allowed by mandate | 0.0222 | 0.0080 | 0.0072 | 0.0072 |
| no suitable instrument / no room under caps | 0.2202 | 0.1748 | 0.1271 | 0.1271 |
| hard caps and volatility ceiling (optimiser, zero buffers) | 0.1467 | 0.0938 | 0.1411 | 0.0002 |
| safety buffers and cost reserve | 0.0053 | 0.0002 | 0.0003 | 0.0003 |
| residual (whole units, drift band, costs) | -0.0067 | -0.0073 | -0.0044 | -0.0120 |
| **mean invested ratio** | **0.5504** | 0.6685 | 0.6667 | **0.8152** |
| **median invested ratio (report)** | **0.6268** | 0.8109 | 0.7627 | **0.9063** |

Why 1,150 and not 1,200: the run makes decisions at periods 0-23 and values the book at
period 24 (trading days 252 to 756, i.e. 504 days = 24 months; checked in the database:
valuation periods 0-24, 1,250 rows). Period 0 is excluded from the diagnosis because every
client starts 100% in cash before its first basket, so idle cash there measures the starting
point, not the allocator. Periods 1-23 x 50 clients = 1,150.

Adding instruments changes the seeded market paths, so columns 3-4 are not on the same price
path as columns 1-2. Solver fallbacks (optimiser failed, portfolio held that period) are now
counted in the run report.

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
| D10 | Verifier scope. | Independent recomputation of position, sector, class, suitability **and volatility-ceiling** limits, cash, quantities, ledger, approvals and audit chain. The volatility check uses `quant/risk_check.py`, a separate implementation of the same risk-model specification (252-day log returns, forward-filled gaps, 20% diagonal shrinkage); it matches the kernel's covariance to ~5e-11. A breach is flagged when post-trade variance exceeds both the ceiling and the pre-trade variance by more than 1e-8. Mutation test: with R12 disabled on a test-only book with a 0.1% ceiling, the verifier reports vol breaches; with R12 enabled it reports none. | Closes the earlier gap (user request). A verifier cannot check a risk limit without a risk model; the model spec is shared by design, the code is not. |
| D11 | Unplaceable strategic weight (no suitable instrument in a class). | Goes to cash. | Safest; costs invested ratio, which is reported. |
| D12 | `make run` vs dashboard. | `make run` runs the 50 x 24 simulation, prints the report and exits (timed). `make serve` starts API + dashboard on :8000. | The 3-minute requirement is about the end-to-end run. |
| D13 | Determinism scope. | Same image and CPU architecture. `run_hash` excludes run ids and timings. | Floating-point BLAS results can differ across architectures. |
| D14 | Benchmarks. | Two frictionless baselines from the period-0 strategic weights: monthly rebalanced (`bench_nav`, its turnover from drifted weights) and buy-and-hold (`bh_nav`, bought once, turnover 0). Return, volatility, Sharpe, drawdown and turnover are reported for the portfolio and both baselines, per run and across 30 seeds in `make bench`. Both baselines ignore costs, horizon ageing and the volatility ceiling, so they are upper references, not compliant alternatives. | Added at user request (was cut earlier). |
| D16 | Frontend scope. | Three pages (overview, client detail, compliance) in React + Vite + TS with plain CSS and inline SVG; no Tailwind, Recharts or router. A stress page was added later at user request; the audit page was cut (audit is available at `/api/v1/runs/{id}/audit/{cid}`). | Compressed track: cut extra pages first. |
| D17 | Risk agent. | No separate module: the drift/breach gate lives in `agents/allocation.needs_rebalance`, and risk figures come from compliance exposure maths and `quant/stats`. | One less hop; the kernel recomputes independently anyway. |
| D18 | Repo location. | Moved from `~/yubi-challenge` (WSL) to the user's Desktop folder at the user's request; history preserved. | User instruction. |
| D19 | Idle cash (invested ratio 0.63). | Diagnosed with `portfoguard diagnose-cash` (see table below), then fixed the causes without changing any mandate, limit or suitability rule: (a) strategic weights are a capped water-fill, so unplaceable class targets and per-instrument overflow flow to the client's other suitable instruments up to every cap minus buffer; (b) four short-horizon, low-risk instruments added to `data/instruments.json` (only two instruments were suitable after horizon expiry); (c) the optimiser tracks cash too (`ZETA`), so a binding volatility ceiling substitutes low-volatility suitable assets instead of scaling to cash. The volatility ceiling stays a hard constraint. | User request; the gap was a modelling defect, not a safety need. |
| D15 | Commit identity. | Pratham Rajshree <prathamrajshree@gmail.com>, as instructed by the user. | User instruction overrides the goal text. |
| D20 | Bad prices in a CSV feed. | A duplicate `(instrument, day)` row rejects the whole file. Closes repeated more than `--stale-days` (default 5) times in a row, and closes with \|ln(close / last accepted close)\| > `--max-jump` (default 0.9, about x2.46) become untradable for that day. Each day is judged against the last *accepted* close, so a one-day spike is dropped and trading resumes the next day; a permanent level shift beyond the threshold keeps the instrument untradable until a human checks the feed. Generated data is not filtered. | Audit: duplicates were silently last-wins, frozen and 1e9 closes were accepted. Defaults are tested against every stress scenario (largest move: x1.6 gap) so no shock is filtered away. |
| D21 | Per-rule test coverage. | `tests/unit/test_rule_isolation.py` has one targeted basket per kernel rule (R00-R16, R19, R20): it must be rejected with that code, so disabling or deleting only that rule fails the test. A second test pins the outcome with only that rule off: approved (the rule is the kernel's sole guard) or the named backup that still rejects. Backups: R01 off -> fail-closed R99; R05-R08 off -> R19 (holding an unsuitable instrument); R14 off -> R19 (a negative quantity reads as a positive suitability excess); R19 off -> nothing in that case; R20 is reachable only with R13 off. Outside the kernel: R03 -> `fill.qty > 0` CHECK, R13 -> `cash >= 0` CHECK, R14 -> engine guard and `qty >= 0` CHECK. R17/R18 are engine gates tested against PostgreSQL. | Audit: single-rule mutations on random baskets were masked by other rules, so they proved nothing. |
