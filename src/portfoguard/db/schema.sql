-- PortfoGuard schema. Applied idempotently at startup (one schema version, no migrations).
-- Database-level guarantees: non-negative cash and quantity, one fill per order line,
-- one decision per basket, fills only under an approving decision, append-only history.

CREATE TABLE IF NOT EXISTS run (
    id              uuid PRIMARY KEY,
    label           text NOT NULL,
    seed            bigint NOT NULL,
    config          jsonb NOT NULL,
    periods         int NOT NULL CHECK (periods > 0),
    current_period  int NOT NULL DEFAULT -1,
    status          text NOT NULL CHECK (status IN ('created','running','completed','failed')),
    halted          boolean NOT NULL DEFAULT false,
    run_hash        text,
    report          jsonb
);

CREATE TABLE IF NOT EXISTS instrument (
    run_id              uuid NOT NULL REFERENCES run(id),
    id                  text NOT NULL,
    name                text NOT NULL,
    asset_class         text NOT NULL,
    sector              text NOT NULL,
    issuer              text NOT NULL,
    risk_rating         int  NOT NULL CHECK (risk_rating BETWEEN 1 AND 5),
    min_horizon_months  int  NOT NULL CHECK (min_horizon_months >= 0),
    PRIMARY KEY (run_id, id)
);

CREATE TABLE IF NOT EXISTS client (
    run_id   uuid NOT NULL REFERENCES run(id),
    id       text NOT NULL,
    name     text NOT NULL,
    capital  numeric(18,2) NOT NULL CHECK (capital > 0),
    PRIMARY KEY (run_id, id)
);

CREATE TABLE IF NOT EXISTS mandate_version (
    run_id            uuid NOT NULL,
    client_id         text NOT NULL,
    version           int  NOT NULL,
    effective_period  int  NOT NULL,
    mandate           jsonb NOT NULL,
    PRIMARY KEY (run_id, client_id, version),
    FOREIGN KEY (run_id, client_id) REFERENCES client(run_id, id)
);

CREATE TABLE IF NOT EXISTS portfolio (
    run_id     uuid NOT NULL,
    client_id  text NOT NULL,
    cash       numeric(18,2) NOT NULL CHECK (cash >= 0),
    version    int NOT NULL DEFAULT 0,
    halted     boolean NOT NULL DEFAULT false,
    PRIMARY KEY (run_id, client_id),
    FOREIGN KEY (run_id, client_id) REFERENCES client(run_id, id)
);

CREATE TABLE IF NOT EXISTS holding (
    run_id         uuid NOT NULL,
    client_id      text NOT NULL,
    instrument_id  text NOT NULL,
    qty            bigint NOT NULL CHECK (qty >= 0),
    PRIMARY KEY (run_id, client_id, instrument_id),
    FOREIGN KEY (run_id, client_id) REFERENCES portfolio(run_id, client_id)
);

CREATE TABLE IF NOT EXISTS basket (
    id            uuid PRIMARY KEY,
    run_id        uuid NOT NULL REFERENCES run(id),
    client_id     text NOT NULL,
    period        int NOT NULL,
    purpose       text NOT NULL,
    idem_key      text NOT NULL,
    payload_hash  text NOT NULL,
    payload       jsonb NOT NULL,
    status        text NOT NULL CHECK (status IN ('pending','approved','rejected')),
    UNIQUE (run_id, idem_key)
);
CREATE INDEX IF NOT EXISTS basket_client ON basket (run_id, client_id, period);
-- Trading day of the snapshot the basket was judged on: decision days and, for the daily
-- monitor, days in between. The verifier values each basket at this day's prices.
ALTER TABLE basket ADD COLUMN IF NOT EXISTS day int;

-- What each agent said in a decision, in order (client_id '*' for the market agent).
-- An explanation log: the compliance decision itself stays in compliance_decision.
CREATE TABLE IF NOT EXISTS agent_message (
    run_id     uuid NOT NULL REFERENCES run(id),
    client_id  text NOT NULL,
    period     int NOT NULL,
    day        int NOT NULL,
    seq        int NOT NULL,
    agent      text NOT NULL CHECK (agent IN ('market','risk','allocation','compliance')),
    kind       text NOT NULL,
    body       jsonb NOT NULL,
    PRIMARY KEY (run_id, client_id, period, day, seq)
);

CREATE TABLE IF NOT EXISTS order_line (
    id             uuid PRIMARY KEY,
    basket_id      uuid NOT NULL REFERENCES basket(id),
    line_no        int NOT NULL,
    instrument_id  text NOT NULL,
    side           text NOT NULL CHECK (side IN ('BUY','SELL')),
    qty            bigint NOT NULL,
    UNIQUE (basket_id, line_no)
);

CREATE TABLE IF NOT EXISTS compliance_decision (
    id            uuid PRIMARY KEY,
    basket_id     uuid NOT NULL UNIQUE REFERENCES basket(id),
    verdict       text NOT NULL CHECK (verdict IN ('APPROVE','REJECT')),
    cure_mode     boolean NOT NULL,
    rule_results  jsonb NOT NULL,
    policy_hash   text NOT NULL
);

CREATE TABLE IF NOT EXISTS fill (
    id             uuid PRIMARY KEY,
    order_line_id  uuid NOT NULL UNIQUE REFERENCES order_line(id),
    decision_id    uuid NOT NULL REFERENCES compliance_decision(id),
    qty            bigint NOT NULL CHECK (qty > 0),
    price          numeric(18,4) NOT NULL CHECK (price > 0),
    notional       numeric(18,2) NOT NULL CHECK (notional >= 0),
    cost           numeric(18,2) NOT NULL CHECK (cost >= 0)
);

CREATE TABLE IF NOT EXISTS ledger_entry (
    run_id         uuid NOT NULL,
    client_id      text NOT NULL,
    seq            int NOT NULL,
    period         int NOT NULL,
    type           text NOT NULL CHECK (type IN ('DEPOSIT','BUY','SELL')),
    instrument_id  text,
    cash_delta     numeric(18,2) NOT NULL,
    qty_delta      bigint NOT NULL,
    fill_id        uuid UNIQUE REFERENCES fill(id),
    basket_id      uuid REFERENCES basket(id),
    PRIMARY KEY (run_id, client_id, seq)
);

CREATE TABLE IF NOT EXISTS valuation (
    run_id     uuid NOT NULL,
    client_id  text NOT NULL,
    period     int NOT NULL,
    day        int NOT NULL,
    nav        numeric(18,2) NOT NULL,
    cash       numeric(18,2) NOT NULL,
    bench_nav  numeric(18,2) NOT NULL,     -- frictionless, rebalanced monthly to strategic s
    bh_nav     numeric(18,2) NOT NULL,     -- frictionless buy-and-hold of s from period 0
    bench_traded numeric NOT NULL DEFAULT 0, -- fraction of NAV the rebalanced baseline trades
    PRIMARY KEY (run_id, client_id, period)
);
CREATE TABLE IF NOT EXISTS breach_event (
    run_id     uuid NOT NULL,
    client_id  text NOT NULL,
    period     int NOT NULL,
    class      text NOT NULL CHECK (class IN ('PASSIVE','UNCURED','TRADE_INDUCED')),
    rule_key   text NOT NULL,
    excess     numeric NOT NULL,
    PRIMARY KEY (run_id, client_id, period, class, rule_key)
);

CREATE TABLE IF NOT EXISTS audit_event (
    run_id     uuid NOT NULL,
    client_id  text NOT NULL,
    seq        int NOT NULL,
    payload    text NOT NULL,
    prev_hash  text NOT NULL,
    hash       text NOT NULL,
    PRIMARY KEY (run_id, client_id, seq)
);

-- A fill must reference an APPROVE decision for the same basket as its order line, and
-- may not exceed the approved quantity.
CREATE OR REPLACE FUNCTION fill_requires_approval() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM compliance_decision d
        JOIN order_line ol ON ol.basket_id = d.basket_id
        WHERE d.id = NEW.decision_id AND ol.id = NEW.order_line_id
          AND d.verdict = 'APPROVE' AND ol.qty = NEW.qty
    ) THEN
        RAISE EXCEPTION 'fill % has no approving decision', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS fill_approval ON fill;
CREATE TRIGGER fill_approval BEFORE INSERT ON fill
    FOR EACH ROW EXECUTE FUNCTION fill_requires_approval();

CREATE OR REPLACE FUNCTION reject_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS ledger_append_only ON ledger_entry;
CREATE TRIGGER ledger_append_only BEFORE UPDATE OR DELETE ON ledger_entry
    FOR EACH ROW EXECUTE FUNCTION reject_mutation();
DROP TRIGGER IF EXISTS audit_append_only ON audit_event;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON audit_event
    FOR EACH ROW EXECUTE FUNCTION reject_mutation();
DROP TRIGGER IF EXISTS fill_append_only ON fill;
CREATE TRIGGER fill_append_only BEFORE UPDATE OR DELETE ON fill
    FOR EACH ROW EXECUTE FUNCTION reject_mutation();
DROP TRIGGER IF EXISTS decision_append_only ON compliance_decision;
CREATE TRIGGER decision_append_only BEFORE UPDATE OR DELETE ON compliance_decision
    FOR EACH ROW EXECUTE FUNCTION reject_mutation();
