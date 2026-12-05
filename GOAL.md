# /goal commands (Claude Code)

One goal is active at a time, max 4,000 characters, judged only from what appears in the transcript.
Run them in order, in auto mode if unattended. Review the diff and commit before the next one.
Check with `/goal`, stop with `/goal clear`.

## G1: Core and invariants (M0-M3)

```text
/goal Implement milestones M0-M3 of PLAN.md for PortfoGuard, following CLAUDE.md and docs/ARCHITECTURE.md. Done only when all of these are shown in the transcript: (1) `make lint test` exits 0, with the full pytest summary printed; (2) tests for invariants I1-I11 in docs/TESTING.md exist, are listed by name, and pass against a real PostgreSQL container; (3) the concurrency test fires at least 50 simultaneous submissions at one portfolio and shows no negative cash, no oversell, no duplicate fill; (4) the rogue-allocator property test runs random hostile order baskets and shows zero limit-violating fills; (5) an import-boundary check shows compliance/ depends only on domain/. Constraints: no LLM in the runtime path, no SQLite substitute, no skipped or xfail tests, no limits or assertions loosened to get green, no new dependency beyond docs/ARCHITECTURE.md without asking. If the docs are contradictory or wrong, stop and report instead of working around it. Stop after 40 turns.
```

## G2: Full simulation (M4-M5)

```text
/goal Implement milestones M4-M5 of PLAN.md. Done only when shown in the transcript: (1) `make run` from a clean checkout builds, simulates 50 clients for 24 months and prints the report, with wall time under 180 seconds; (2) the report shows 0 trade-induced breaches, 0 uncured breaches, 0 ledger mismatches, plus counts of passive drift events and rejected baskets, and invested ratio and tracking error versus an unconstrained-by-trading baseline; (3) two runs with the same seed print identical run hashes, and a different seed prints a different one; (4) every stress scenario in docs/ARCHITECTURE.md runs and prints its invariant results; (5) `make test` still exits 0. Constraints: do not tune seeds or relax mandates to hide breaches; report any breach honestly and fix its cause. Stop after 30 turns.
```

## G3: API, dashboard, benchmarks, submission (M6-M8)

```text
/goal Implement milestones M6-M8 of PLAN.md. Done only when shown in the transcript: (1) every endpoint in docs/ARCHITECTURE.md has a passing integration test; (2) the frontend builds and every page reads from the API, with a search showing no hardcoded metrics; (3) `make bench` writes bench/results.json and bench/RESULTS.md with environment details and the printed numbers; (4) README.md has the one-command run, architecture, API, test and benchmark sections; (5) SUBMISSION.md follows the eight-section template, a word count shows at most 800, and every number in it matches bench/results.json; (6) a clean clone with `docker compose build --no-cache` followed by `make run` succeeds. Constraints: leave candidate name, roll number, repo URL and commit hash as placeholders; write AI audit incidents only from docs/AI_LOG.md. Stop after 30 turns.
```
