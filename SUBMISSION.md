Submission Header: Problem 5 - Autonomous Portfolio Management System
Candidate Name: [Full Name]
Institution & Roll Identifier: [VIT | Roll Number]
GitHub Repository Link: [URL]
Target Commit Hash: [SHA]

## 1. Problem Definition
Manage 50 accounts for 24 simulated months: rebalance toward each client's strategy while never executing an unsuitable or limit-breaking trade. "Zero breaches" needs a definition, because prices move holdings with no trade. *Trade-induced*: our basket leaves a limit violated or worsens one (enforced at 0). *Passive*: market moves or horizon ageing cause it (detected, cured the same period). *Uncured*: passive breach still open after trading. All three are reported.

## 2. Solution Approach with Use Case
1. Load validated instruments, 50 mandates and prices (generated from a seed, or a CSV).
2. Each month, per client: value the portfolio, detect passive breaches, propose a basket.
3. Execution locks the portfolio row; the compliance kernel judges the final post-trade state; approve or reject atomically, with an audit row either way.
4. Rejected while in breach: a deterministic sell-only cure basket follows the same path.
5. An independent verifier recomputes everything from the ledger; the report and dashboard show it.

Trade-off: the proposer is untrusted. Safety lives in a small kernel plus database constraints, so optimiser bugs cost return, not compliance; the rogue allocator demonstrates this.

## 3. User Interface Design
React dashboard served by FastAPI; every figure comes from `/api/v1`. Overview: compliance KPIs, AUM vs benchmark, per-client table. Client page: mandate, holdings, NAV, breaches, decisions, trades. Compliance page: rejections by rule, re-verify, and a form to submit a hostile order live.

## 4. System Architecture & Technical Approach
Modular monolith: Market, Risk/Allocation and Rogue agents exchange immutable dataclasses through an orchestrator. Prices follow a 3-factor model with a calm/stress Markov regime (seeded PCG64). Allocation solves `min (w−s)'(Σ+ηI)(w−s) + κ·Σ|w−w0|` with SLSQP under buffered position, sector, class and volatility limits (Σ: 252-day covariance shrunk 20% to diagonal). Whole units, sells before buys, buys trimmed until cash ≥ 0. Money is `Decimal` and half-even; floats exist only in `quant/`. PostgreSQL provides the row lock, `CHECK` constraints, `UNIQUE` idempotency keys, a fill-requires-approval trigger and append-only ledger/audit. import-linter keeps `compliance/` depending only on `domain/`, and the verifier independent of both.

## 5. Invariants, Concurrency & Edge Conditions
I1 suitability, I2 no trade-induced breach, I3 cash ≥ 0, I4 no oversell, I5 no duplicate execution, I6 no fill without approval, I7 rejection changes nothing, I8 hash-chained audit, I9 exact ledger reconciliation, I10 concurrency safety, I11 determinism (same seed, shuffled order or 4 workers: same run hash). Tests: exact-limit vs +1 unit, cash short by ₹0.01, Hypothesis property test, 64 simultaneous submissions (same key and competing baskets), fault injection after each write, mutation check (disabled rules are caught by the verifier), rogue allocator, six stress scenarios, look-ahead, malformed CSV, out-of-sample universe.

## 6. Empirical Benchmarks & Performance Metrics
Environment: {{ENV}}. Synthetic data, 12-month warm-up, costs 8 bps, rf 6%.
- 50×24 simulation: median {{SIM_MED}} s (p95 {{SIM_P95}} s, n={{SIM_N}}); 500 clients: {{SIM500}} s.
- Execution: {{TP_1}} baskets/s with 1 writer; {{TP_32}} with 32 writers on distinct portfolios (p99 {{TP_32_P99}} ms); {{TP_32C}} on one contended portfolio.
- Over {{SEEDS}} market seeds: trade-induced breaches max {{TI_MAX}}, uncured max {{UNC_MAX}}, ledger mismatches max {{LM_MAX}}; passive drift events mean {{PASSIVE_MEAN}}; median invested ratio {{INV_P50}}; tracking error {{TE_P50}}; total return {{RET_P50}} vs benchmark {{BENCH_P50}}.
- Rogue run: {{ROGUE_REJ}} of {{ROGUE_N}} hostile baskets rejected; 0 breaches.
Single-run Sharpe over 24 points is descriptive only.

## 7. Trade-Off Analysis & Scalability Limits
Deliberate: synchronous one-transaction-per-basket execution (simple, auditable) over throughput; cash over unsuitable exposure (invested ratio {{INV_P50}} is the measured cost). At 10×: the sequential orchestrator and SLSQP per client dominate (loop {{LOOP_SHARE}} of runtime). Remedies: process pool by client (proposals are pure functions), a Postgres `SKIP LOCKED` work queue across workers, bulk inserts, run-partitioned ledger.

## 8. AI Assistance Audit Log
Tools: Claude (design), Claude Code with Claude Opus 5.5 (implementation). Real flaw: the generated execution engine upserted holdings with `INSERT … ON CONFLICT DO UPDATE qty = qty + delta`. PostgreSQL checks `CHECK (qty >= 0)` on the proposed (negative) insert row before resolving the conflict, so every sell aborted. The database guard caught it on the first run; fixed with a plain `UPDATE` for sells. A second, a race on a derived primary key, is in `docs/AI_LOG.md`.
