# PortfoGuard

Yubi Campus Challenge, Problem 5: Autonomous Portfolio Management System.

> Status: M0 skeleton. The simulation is not implemented yet.

## Run

Requires Docker with Compose v2 and `make`. Nothing else is needed on the host.

```bash
make run
```

`docker compose` is required (not a bare `docker run`) because the system needs PostgreSQL:
row locks and constraints are part of the safety argument.

## Test and lint

```bash
make lint test
```

Tests run in a container against a real PostgreSQL 17, never SQLite or mocks.

## Windows

Run the same commands from WSL2 with Docker Desktop's WSL integration enabled. Keep the
checkout on the Linux filesystem (for example `~/yubi-challenge`), not under `/mnt/c`.
