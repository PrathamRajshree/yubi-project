# PortfoGuard: working rules

Yubi Campus Challenge, Problem 5. Read `PLAN.md` and `docs/ARCHITECTURE.md` before changing code.
The assignment PDF overrides these docs. If they conflict, stop and say so.

## Non-negotiable
- No LLM anywhere in the decision, compliance or execution path.
- `compliance/` imports only `domain/`. Never import allocation, risk or agents into it.
- Money, price, quantity: `Decimal` / integer. Floats only inside `quant/`; convert at the boundary with explicit rounding.
- State changes only through `execution/`, in one DB transaction, under the portfolio row lock.
- No wall clock, `uuid4`, unseeded RNG or unordered iteration in the simulation path.
- No look-ahead: a decision at period t reads data dated <= t.
- No hardcoded clients, tickers, results or lookup tables in logic. Inputs come from data files.
- Never invent benchmark numbers, commit hashes or debugging stories.
- Never weaken a limit or a test to make a run pass.

## Workflow
- One milestone at a time, tests with the code, small commits.
- Done means: `make lint test` passes and the output is shown.
- Concurrency tests run against real PostgreSQL, never SQLite or mocks.
- Every dependency pinned in the lockfile. Ask before adding one.
- When generated code turns out wrong, record it in `docs/AI_LOG.md`: symptom, cause, fix, commit.
- Explain non-obvious design choices in a short comment; the author must defend every line live.
