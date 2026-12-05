# PortfoGuard: Plan

Status: **blueprint approved (6 Dec 2026).** Build in progress, compressed track.

> **Deadline.** The PDF says "Sunday, 5:00 PM IST" with no date. Confirm it with the campus coordinator first. If it is 6 Dec 2026, use the compressed track below.

## 1. Concept
A deterministic portfolio management platform where **the proposer is untrusted**. Agents suggest trades; an independent compliance kernel and a transactional execution engine decide what can happen. The headline demo: replace the allocator with a hostile random order generator and the invariants still hold.

"Multi-agent" here means typed, single-responsibility stages with explicit message contracts. No LLM, no agent framework: neither adds anything to a deterministic financial decision, and both hurt reproducibility.

## 2. Where the original concept was weak
| Weakness | Fix |
|---|---|
| "Zero breaches" is impossible if price moves count: a rally can push a holding past its cap with no trade | Define breach classes (below), keep buffers, cure in the same period, report all of them |
| A system that stays in cash passes every compliance test | Report invested ratio, tracking error, turnover and baselines next to breach counts |
| "Post-trade state must satisfy all limits" deadlocks an already-breached portfolio | Cure mode: allow baskets that reduce violations and worsen none |
| Compliance reusing risk-agent numbers is not independent | Compliance recomputes from raw holdings, prices and mandate |
| Estimating expected returns from sample means gives unstable weights | Track a per-profile strategic portfolio under risk and cost constraints |
| 24 monthly points cannot support a Sharpe claim (annualised standard error about 0.7) | Report distributions over many seeds; call single-run Sharpe descriptive |
| Parallel runs break reproducibility through shared sequences | Deterministic IDs, per-client audit hash chains |
| Hardcoded universe fails out-of-sample evaluation | All clients, instruments and prices load from validated files |

### Breach definitions (state these in SUBMISSION.md)
- **Trade-induced**: our execution leaves a limit violated, or makes a violation worse. Target: 0, enforced.
- **Passive**: prices or ageing horizon violate a limit with no trade. Detected at valuation, cured that period. Counted and reported.
- **Uncured**: passive breach still open at period end (for example a halted instrument). Target: 0 in base data; escalated, never hidden.

Ask the coordinator or state the assumption: the PDF does not define "breach".

## 3. Essential vs. cut
**Essential:** compliance kernel, transactional execution, ledger reconciliation, determinism, adversarial tests, external data input, one-command run, measured benchmarks.
**Impressive and cheap:** rogue-allocator test, mutation check (disable a rule, the verifier must catch it), "why was this rejected" view, replay by seed.
**Cut:** LLMs, LangGraph, Kafka, Redis, Celery, Kubernetes, microservices, auth/RBAC, WebSockets, ML price prediction, Black-Litterman, tax lots, live data, Pandas (unless ingest needs it).

## 4. Requirement mapping (assignment PDF)
| Requirement | Feature / module | Test or evidence |
|---|---|---|
| Multi-agent system | `agents/`, `orchestrator/` | contract tests per agent |
| Continuous management, 50 accounts | `simulation/`, `data/clients.json` | full-run test: 50 x 24 |
| Two-year horizon | 24 monthly decisions on daily prices | period count assertion |
| Zero compliance breaches | `compliance/`, breach classifier | I1, I2; independent verifier |
| Zero unsuitable trades | suitability rules | I1; rogue-allocator test |
| Repo schema | README, SUBMISSION, Dockerfile, src/, tests/ | CI structure check |
| One command, under 3 min | `make run` | timed clean-clone run |
| Pinned dependencies | `uv.lock`, `package-lock.json`, image digests | no-cache build |
| Invariant suite | `tests/invariants/` | `make test` |
| No hardcoding, out-of-sample | `--clients`, `--instruments`, `--prices` inputs | unseen-seed and malformed-input tests |
| Stress workloads | stress scenarios, `make bench` | scenario tests, 500-client run |
| SUBMISSION.md, 8 sections, 800 words | template in repo | word-count test |
| AI audit log with a real flaw | `docs/AI_LOG.md` | filled during build |
| Frozen SHA before cutoff | release checklist | tag, then no pushes |
| Correctness 35% | M1-M4 | invariants |
| Engineering 25% | module boundaries, CI, docs | lint, types, coverage |
| Performance/quant 20% | M7 | bench report, multi-seed stats |
| Defense 20% | `docs/DEFENSE.md` | your rehearsal |

The PDF's examples mention "Problem 4", "7" and "10" with numbering that does not match its own five problems. Treat them as illustrations; the compliance-boundary example is the one relevant to Problem 5.

## 5. Milestones (in order)
| M | Deliverable | Exit check |
|---|---|---|
| M0 | Repo, Makefile, compose, pinned locks, CI, `make run` skeleton | clean build |
| M1 | Domain types, schema, seeded market and client generators, input validation | determinism tests |
| M2 | Compliance kernel and rules | boundary and property tests |
| M3 | Execution engine, ledger, idempotency, locking | concurrency tests |
| M4 | Risk, allocation, orchestrator, 24-period loop | 0 trade-induced breaches |
| M5 | Cure mode, stress scenarios, independent verifier, run hash | scenario suite |
| M6 | API and dashboard | integration tests |
| M7 | Benchmarks, multi-seed study, 500 clients | `bench/RESULTS.md` |
| M8 | README, SUBMISSION, defense rehearsal, freeze | clean-clone run |

Safety before intelligence: M2 and M3 come before the optimiser, so every later stage runs inside the guardrails.

## 6. Compressed track (about 16 hours)
| Hours | Work |
|---|---|
| 0-1 | M0 |
| 1-3 | M1 |
| 3-6 | M2 + M3 |
| 6-8 | M4 + run hash |
| 8-9 | **Sleep or rest** |
| 9-11 | Core invariant, concurrency and rogue tests; 2 stress scenarios |
| 11-12.5 | Minimal API and 3 pages: overview, client detail, rejections |
| 12.5-13.5 | Benchmarks |
| 13.5-15 | README, SUBMISSION, read your own code |
| 15-16 | Clean-clone run, push, submit. Do not use the last hour for features |

Drop first: extra pages, 500-client run, multi-process mode, extra scenarios. Never drop: invariants, one-command run, pinning, SUBMISSION.md. Commit after every step so there is always a submittable SHA.
