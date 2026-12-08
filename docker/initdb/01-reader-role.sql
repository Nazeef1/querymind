-- Read-only role used by the API. The agent's queries run as this role, so even a query that
-- slipped past the guardrail could not modify data.
CREATE ROLE querymind_reader WITH LOGIN PASSWORD 'querymind_reader';
GRANT CONNECT ON DATABASE querymind TO querymind_reader;
GRANT USAGE ON SCHEMA public TO querymind_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO querymind_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO querymind_reader;
ALTER ROLE querymind_reader SET statement_timeout = '15s';
ALTER ROLE querymind_reader SET default_transaction_read_only = on;
