# Risks and defense preparation

## Risks and weaknesses
| Risk | Mitigation / honest answer |
|---|---|
| Synthetic data flatters the strategy | claim safety, not alpha; external data input |
| "Zero breaches" challenged on drift | breach definitions, reported counts |
| SLSQP can stop at an infeasible point | check output independently; fallback |
| Whole-unit rounding breaks tight limits on small accounts | buffers; reject and hold |
| Kernel has a bug | verifier shares only domain types; but same author, same interpretation of rules |
| Compose or 3-minute failure on grader machine | timed cold build, small images |
| Over-scoping | cut line in PLAN.md |
| You cannot explain generated code | read every module; rehearse changing a rule live |

## Questions to answer without notes
1. Why is this multi-agent and not just a pipeline? Why no LLM?
2. What exactly is a breach? What happens in a 40% single-name rally?
3. Walk through two concurrent requests for the same portfolio, SQL by SQL.
4. Why READ COMMITTED + FOR UPDATE and not SERIALIZABLE?
5. Crash between fill and ledger write: what survives?
6. Retry after a timeout: how is double execution prevented?
7. Which limits does the database enforce, and which does it not?
8. Derive the objective. Why not mean-variance with historical returns?
9. Why shrink the covariance? Is it positive semidefinite?
10. Where could look-ahead bias enter?
11. Why Decimal, and where do floats cross over?
12. How can two runs differ despite a fixed seed?
13. What does your Sharpe ratio actually tell us?
14. What breaks at 500 and 5,000 clients?
15. What is wrong with your design?

## Live-change drills (practise each under 15 minutes)
- Add an ESG exclusion or a new asset class.
- Tighten a sector cap mid-run.
- Add a daily turnover or drawdown stop rule.
- Switch to daily rebalancing.
- Add a T+1 settlement (settled vs unsettled cash).

If a change needs edits in many modules, the design is wrong.
