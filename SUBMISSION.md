Submission Header: Problem 5 - Autonomous Portfolio Management System
Candidate Name: [Full Name]
Institution & Roll Identifier: [VIT | Roll Number]
GitHub Repository Link: [URL]
Target Commit Hash: [SHA]

## 1. Problem Definition
Manage 50 accounts for 24 simulated months, rebalancing toward each strategy without ever executing an unsuitable or limit-breaking trade. "Zero breaches" needs defining: prices move holdings without trades. *Trade-induced*: our basket leaves a limit violated or worsens one (enforced at 0). *Passive*: market moves or horizon ageing cause it (detected, cured the same period). *Uncured*: passive breach still open after trading. All three are reported.

## 2. Solution Approach with Use Case
1. Load validated instruments, 50 mandates and prices (generated from a seed, or a CSV).
2. Each month, per client: value the portfolio, detect passive breaches, propose a basket.
3. Execution locks the portfolio row; the kernel judges the final post-trade state; approve or reject atomically, audited either way.
4. Rejected while in breach: a deterministic sell-only cure basket follows the same path.
5. An independent verifier recomputes everything from the ledger; the report and dashboard show it.

Trade-off: the proposer is untrusted. Safety lives in a small kernel plus database constraints, so optimiser bugs cost return, not compliance (the rogue allocator shows this).

## 3. User Interface Design
React dashboard served by FastAPI; every figure comes from `/api/v1`. Overview: compliance KPIs, AUM vs benchmark, client table. Client: mandate, holdings, NAV, breaches, decisions, trades. Compliance: rejections by rule, re-verify, a live hostile-order form. Stress: a scenario against its unstressed same-seed twin.

## 4. System Architecture & Technical Approach
Modular monolith: Market, Risk/Allocation and Rogue agents exchange immutable dataclasses through an orchestrator. Prices follow a 3-factor model with a calm/stress Markov regime (seeded PCG64). Allocation solves `min (w−s)'(Σ+ηI)(w−s) + ζ(Σw−Σs)² + κ·Σ|w−w0|` with SLSQP (ζ makes a binding vol ceiling substitute low-vol assets, not cash) under buffered position, sector, class and volatility limits (Σ: 252-day covariance shrunk 20% to diagonal). Whole units; sells before buys; buys trimmed to keep cash ≥ 0. Money is `Decimal` and half-even; floats exist only in `quant/`. PostgreSQL provides the row lock, `CHECK` constraints, `UNIQUE` idempotency keys, a fill-requires-approval trigger and append-only ledger/audit. import-linter keeps `compliance/` depending only on `domain/`; the independent verifier recomputes every limit, volatility included, with its own covariance code.

## 5. Invariants, Concurrency & Edge Conditions
I1 suitability, I2 no trade-induced breach, I3 cash ≥ 0, I4 no oversell, I5 no duplicate execution, I6 no fill without approval, I7 rejection changes nothing, I8 hash-chained audit, I9 exact ledger reconciliation, I10 concurrency safety, I11 determinism (same seed, shuffled order or 4 workers: same run hash). Tests: exact-limit vs +1 unit, cash short by ₹0.01, Hypothesis properties, 64 simultaneous submissions (same key and competing baskets), fault injection after each write, mutation check (disabled rules are caught by the verifier), rogue allocator, six stress scenarios, look-ahead, malformed CSV, out-of-sample universe.

## 6. Empirical Benchmarks & Performance Metrics
Environment: AMD Ryzen 7 6800H, 16 logical CPUs, 7.7 GB RAM, WSL2 Linux 6.6, PostgreSQL 17.7 on tmpfs, Python 3.12.16, BLAS 1 thread. Synthetic data, 12-month warm-up, 8 bps costs, rf 6%.
- 50×24 simulation: median 4.74 s (p95 4.92 s, n=10); 500 clients: 43.8 s.
- Execution: 323 baskets/s with 1 writer; 292 with 32 writers on distinct portfolios (p99 182 ms); 353 on one contended portfolio.
- Over 30 market seeds: trade-induced breaches max 0, uncured max 0, ledger mismatches max 0; passive drift mean 288; median invested ratio 0.905; tracking error 0.0108.
- Portfolio / rebalanced / buy-and-hold (frictionless, p50): return 0.144 / 0.186 / 0.179; vol 0.045 / 0.067 / 0.068; Sharpe 0.20 / 0.36 / 0.34; max drawdown -0.036 / -0.048 / -0.051; turnover 0.27 / 0.25 / 0. The portfolio does not beat the baselines on return or Sharpe; it has lower vol and drawdown. Baselines ignore costs, horizon ageing and the vol ceiling.
- Rogue: 1,140 of 1,200 hostile baskets rejected; 0 breaches.
Sharpe over 24 points is descriptive only.

## 7. Trade-Off Analysis & Scalability Limits
Deliberate: synchronous one-transaction-per-basket execution (simple, auditable) over throughput; cash over unsuitable exposure (invested ratio 0.905 is the measured cost). At 10×: the sequential orchestrator and SLSQP per client dominate (loop 95% of runtime). Remedies: process pool by client (proposals are pure), a Postgres `SKIP LOCKED` work queue, bulk inserts, run-partitioned ledger.

## 8. AI Assistance Audit Log
Tools: Claude (design), Claude Code with Claude Opus 5.5 (implementation). Real flaw: the generated execution engine upserted holdings with `INSERT … ON CONFLICT DO UPDATE qty = qty + delta`. PostgreSQL checks `CHECK (qty >= 0)` on the proposed (negative) insert row before resolving the conflict, so every sell aborted. The database guard caught it immediately; fixed with a plain `UPDATE` for sells. A second (primary-key race) is in `docs/AI_LOG.md`.
