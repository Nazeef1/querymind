"""Builds the telco demo databases.

PostgreSQL (the demo): one server holds ``crm_db``, ``billing_db``, ``network_db``, ``porting_db``,
``hub_db`` and ``app_db``. The hub imports every source through ``postgres_fdw`` into a schema of the
same name (``crm.customers``, ``billing.accounts`` ...), so one query can join across systems without
copying data into a warehouse. Access is read-only at every layer: the API connects as
``hub_reader`` (SELECT only, read-only transactions), and the hub reaches each source through a user
mapping to that source's own read-only role.

SQLite (tests and quick local runs): one file per system, attached to an empty hub file under the
same schema names. Everything except the FDW layer behaves the same.

Both builds add ``norm_msisdn()`` / ``norm_ic()`` and ``identity.customer_identity``: one row per
(customer, identifier) found in any system, which is how the lookup lane finds a customer from any
number in any format.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url

from ..db import make_engine
from .audit import audit_metadata, install_append_only_guard
from .generator import TelcoDataset, generate
from .identifiers import norm_ic, norm_msisdn
from .schema import METADATA, SYSTEMS

log = logging.getLogger(__name__)

SOURCE_DB = {s: f"{s}_db" for s in SYSTEMS}
HUB_DB = "hub_db"
APP_DB = "app_db"
HUB_SCHEMAS = ("identity", *SYSTEMS)

# Demo credentials. A real deployment takes these from a secret store.
SOURCE_READER = {s: f"{s}_reader" for s in SYSTEMS}
HUB_READER = "hub_reader"
AUDIT_WRITER = "audit_writer"  # INSERT only
AUDIT_READER = "audit_reader"  # SELECT only


def _password(role: str) -> str:
    return role


# ------------------------------------------------------------------------------ identity view

IDENTITY_SELECT = """
WITH crm_people AS (
    SELECT customer_id, norm_ic(ic_number) AS ic, ic_number, mobile_no FROM crm.customers
),
canon AS (
    SELECT ic, MIN(customer_id) AS customer_id FROM crm_people GROUP BY ic
),
crm_link AS (
    SELECT p.customer_id AS crm_id, c.customer_id, p.ic, p.ic_number, p.mobile_no
    FROM crm_people p JOIN canon c ON c.ic = p.ic
),
crm_mobile AS (
    SELECT norm_msisdn(mobile_no) AS msisdn, MIN(customer_id) AS customer_id
    FROM crm_link GROUP BY norm_msisdn(mobile_no)
),
acct_by_ic AS (
    SELECT a.account_no, a.id_no, c.customer_id
    FROM billing.accounts a LEFT JOIN canon c ON c.ic = norm_ic(a.id_no)
),
acct_by_msisdn AS (
    SELECT s.account_no, MIN(m.customer_id) AS customer_id
    FROM billing.subscriptions s JOIN crm_mobile m ON m.msisdn = norm_msisdn(s.service_no)
    GROUP BY s.account_no
),
acct AS (
    SELECT a.account_no, a.id_no, COALESCE(a.customer_id, f.customer_id) AS customer_id
    FROM acct_by_ic a LEFT JOIN acct_by_msisdn f ON f.account_no = a.account_no
),
line_owner AS (
    SELECT norm_msisdn(s.service_no) AS msisdn, s.service_no, MIN(a.customer_id) AS customer_id
    FROM billing.subscriptions s JOIN acct a ON a.account_no = s.account_no
    WHERE a.customer_id IS NOT NULL
    GROUP BY norm_msisdn(s.service_no), s.service_no
),
sims AS (
    SELECT o.customer_id, s.msisdn, s.iccid, s.imsi
    FROM network.sims s JOIN line_owner o ON o.msisdn = norm_msisdn(s.msisdn)
),
ports AS (
    SELECT o.customer_id, p.msisdn, p.port_ref, p.legacy_subscriber_id
    FROM porting.port_requests p JOIN line_owner o ON o.msisdn = norm_msisdn(p.msisdn)
)
SELECT customer_id, 'crm_customer_id' AS id_type, CAST(crm_id AS VARCHAR(20)) AS id_value,
       'crm' AS source_system, 'customers.customer_id' AS source_column, CAST(crm_id AS VARCHAR(20)) AS source_value
FROM crm_link
UNION SELECT customer_id, 'ic', ic, 'crm', 'customers.ic_number', ic_number FROM crm_link
UNION SELECT customer_id, 'msisdn', norm_msisdn(mobile_no), 'crm', 'customers.mobile_no', mobile_no FROM crm_link
UNION SELECT customer_id, 'account', account_no, 'billing', 'accounts.account_no', account_no
      FROM acct WHERE customer_id IS NOT NULL
UNION SELECT customer_id, 'ic', norm_ic(id_no), 'billing', 'accounts.id_no', id_no
      FROM acct WHERE customer_id IS NOT NULL
UNION SELECT customer_id, 'msisdn', msisdn, 'billing', 'subscriptions.service_no', service_no FROM line_owner
UNION SELECT customer_id, 'msisdn', norm_msisdn(msisdn), 'network', 'sims.msisdn', msisdn FROM sims
UNION SELECT customer_id, 'iccid', iccid, 'network', 'sims.iccid', iccid FROM sims
UNION SELECT customer_id, 'imsi', imsi, 'network', 'sims.imsi', imsi FROM sims
UNION SELECT o.customer_id, 'imei', d.imei, 'network', 'devices.imei', d.imei
      FROM network.devices d JOIN line_owner o ON o.msisdn = norm_msisdn(d.msisdn)
UNION SELECT customer_id, 'msisdn', norm_msisdn(msisdn), 'porting', 'port_requests.msisdn', msisdn FROM ports
UNION SELECT customer_id, 'port_ref', port_ref, 'porting', 'port_requests.port_ref', port_ref FROM ports
UNION SELECT customer_id, 'legacy_id', legacy_subscriber_id, 'porting', 'port_requests.legacy_subscriber_id',
             legacy_subscriber_id
      FROM ports WHERE legacy_subscriber_id IS NOT NULL
"""

PG_FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION public.norm_msisdn(raw text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN d = '' THEN NULL
        WHEN left(d, 2) = '60' THEN '+' || d
        WHEN left(d, 1) = '0' THEN '+6' || d
        WHEN left(d, 1) = '1' THEN '+60' || d
        ELSE '+' || d
    END
    FROM (SELECT regexp_replace(raw, '\D', '', 'g') AS d) s
$$;
COMMENT ON FUNCTION public.norm_msisdn(text) IS 'Any Malaysian mobile number format -> E.164 (+60123456789)';

CREATE OR REPLACE FUNCTION public.norm_ic(raw text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT NULLIF(upper(regexp_replace(raw, '[^0-9A-Za-z]', '', 'g')), '')
$$;
COMMENT ON FUNCTION public.norm_ic(text) IS 'IC or passport number -> upper-case letters and digits only';
"""


# ------------------------------------------------------------------------------ helpers


def _load(engine: Engine, system: str, data: dict[str, list[dict]]) -> None:
    md = METADATA[system]
    md.drop_all(engine)
    md.create_all(engine)
    with engine.begin() as conn:
        for table in md.sorted_tables:
            rows = data[table.name]
            for i in range(0, len(rows), 5000):
                conn.execute(table.insert(), rows[i : i + 5000])


def _url_for(admin_url: str, database: str, user: str | None = None, password: str | None = None) -> str:
    url = make_url(admin_url).set(database=database)
    if user:
        url = url.set(username=user, password=password)
    return url.render_as_string(hide_password=False)


# ------------------------------------------------------------------------------ PostgreSQL


def seed_postgres(
    admin_url: str, scale: float = 1.0, seed: int = 7, fdw_host: str | None = None
) -> TelcoDataset:
    """Drop and rebuild every telco database on the server ``admin_url`` points at (needs a superuser)."""
    data = generate(scale=scale, seed=seed)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        server_port = conn.execute(text("SHOW port")).scalar()
        # Reach the sources over the server's own network address: password authentication applies
        # there, which postgres_fdw requires for non-superusers (loopback is often 'trust').
        host = fdw_host or conn.execute(text("SELECT host(inet_server_addr())")).scalar() or "localhost"
        for role in [*SOURCE_READER.values(), HUB_READER, AUDIT_WRITER, AUDIT_READER]:
            exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first()
            verb = "ALTER" if exists else "CREATE"
            conn.execute(text(f"{verb} ROLE {role} WITH LOGIN PASSWORD '{_password(role)}'"))
            conn.execute(text(f"ALTER ROLE {role} SET statement_timeout = '15s'"))
        for db in [*SOURCE_DB.values(), HUB_DB, APP_DB]:
            conn.execute(text(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {db}"))
            conn.execute(text(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC"))
        for role in [*SOURCE_READER.values(), HUB_READER, AUDIT_READER]:
            conn.execute(text(f"ALTER ROLE {role} SET default_transaction_read_only = on"))
    admin.dispose()

    # sources
    for system in SYSTEMS:
        url = _url_for(admin_url, SOURCE_DB[system])
        engine = make_engine(url)
        _load(engine, system, data.tables[system])
        reader = SOURCE_READER[system]
        with engine.begin() as conn:
            conn.execute(text(f"GRANT CONNECT ON DATABASE {SOURCE_DB[system]} TO {reader}"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {reader}"))
            conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {reader}"))
            conn.execute(text("ANALYZE"))
        engine.dispose()

    # hub
    hub = make_engine(_url_for(admin_url, HUB_DB))
    with hub.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgres_fdw"))
        for system in SYSTEMS:
            srv = f"{system}_srv"
            conn.execute(
                text(
                    f"CREATE SERVER {srv} FOREIGN DATA WRAPPER postgres_fdw OPTIONS "
                    f"(host '{host}', port '{server_port}', dbname '{SOURCE_DB[system]}', "
                    "fetch_size '5000', use_remote_estimate 'false')"
                )
            )
            conn.execute(
                text(
                    f"CREATE USER MAPPING FOR PUBLIC SERVER {srv} OPTIONS "
                    f"(user '{SOURCE_READER[system]}', password '{_password(SOURCE_READER[system])}')"
                )
            )
            conn.execute(text(f"CREATE SCHEMA {system}"))
            conn.execute(text(f"IMPORT FOREIGN SCHEMA public FROM SERVER {srv} INTO {system}"))
            conn.execute(text(f"COMMENT ON SCHEMA {system} IS 'Foreign tables of {SOURCE_DB[system]}'"))
        conn.exec_driver_sql(PG_FUNCTIONS)
        conn.execute(text("CREATE SCHEMA identity"))
        conn.execute(text(f"CREATE MATERIALIZED VIEW identity.customer_identity AS {IDENTITY_SELECT}"))
        conn.execute(text("CREATE INDEX ON identity.customer_identity (id_type, id_value)"))
        conn.execute(text("CREATE INDEX ON identity.customer_identity (id_value)"))
        conn.execute(text("CREATE INDEX ON identity.customer_identity (customer_id)"))
        conn.execute(text("ANALYZE identity.customer_identity"))
        conn.execute(text(f"GRANT CONNECT ON DATABASE {HUB_DB} TO {HUB_READER}"))
        for schema in HUB_SCHEMAS:
            conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {HUB_READER}"))
            conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {HUB_READER}"))
    hub.dispose()

    # audit log
    app = make_engine(_url_for(admin_url, APP_DB))
    audit_metadata.create_all(app)
    with app.begin() as conn:
        install_append_only_guard(conn)
        conn.execute(text(f"GRANT CONNECT ON DATABASE {APP_DB} TO {AUDIT_WRITER}, {AUDIT_READER}"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {AUDIT_WRITER}, {AUDIT_READER}"))
        conn.execute(text(f"GRANT INSERT ON audit_events TO {AUDIT_WRITER}"))
        conn.execute(text(f"GRANT SELECT ON audit_events TO {AUDIT_READER}"))
    app.dispose()

    # prove the read-only path works end to end: hub_reader -> FDW -> source reader
    reader = create_engine(_url_for(admin_url, HUB_DB, HUB_READER, _password(HUB_READER)))
    with reader.connect() as conn:
        conn.execute(text("SELECT COUNT(*) FROM crm.customers")).scalar()
    reader.dispose()
    return data


def postgres_urls(admin_url: str) -> dict[str, str]:
    """Connection URLs of the roles the API uses."""
    return {
        "hub": _url_for(admin_url, HUB_DB, HUB_READER, _password(HUB_READER)),
        "audit_write": _url_for(admin_url, APP_DB, AUDIT_WRITER, _password(AUDIT_WRITER)),
        "audit_read": _url_for(admin_url, APP_DB, AUDIT_READER, _password(AUDIT_READER)),
    }


# ------------------------------------------------------------------------------ SQLite


def _sqlite_functions(dbapi_conn) -> None:
    dbapi_conn.create_function("norm_msisdn", 1, norm_msisdn, deterministic=True)
    dbapi_conn.create_function("norm_ic", 1, norm_ic, deterministic=True)


def make_hub_engine(url: str) -> Engine:
    """Engine for the hub. For SQLite the sibling files are attached under the hub schema names."""
    if not url.startswith("sqlite"):
        return make_engine(url)
    folder = Path(make_url(url).database).parent
    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def _attach(dbapi_conn, _):
        _sqlite_functions(dbapi_conn)
        for schema in HUB_SCHEMAS:
            dbapi_conn.execute(f"ATTACH DATABASE '{(folder / f'{schema}.sqlite').as_posix()}' AS {schema}")

    return engine


def seed_sqlite(folder: str | Path, scale: float = 1.0, seed: int = 7) -> TelcoDataset:
    """Build the same layout as SQLite files in ``folder``: hub.sqlite plus one file per schema."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for f in folder.glob("*.sqlite"):
        f.unlink()
    data = generate(scale=scale, seed=seed)
    for system in SYSTEMS:
        engine = make_engine(f"sqlite:///{(folder / f'{system}.sqlite').as_posix()}")
        _load(engine, system, data.tables[system])
        engine.dispose()
    hub = make_hub_engine(sqlite_urls(folder)["hub"])
    with hub.begin() as conn:
        conn.exec_driver_sql(f"CREATE TABLE identity.customer_identity AS {IDENTITY_SELECT}")
        conn.exec_driver_sql(
            "CREATE INDEX identity.ix_identity_type_value ON customer_identity (id_type, id_value)"
        )
        conn.exec_driver_sql("CREATE INDEX identity.ix_identity_customer ON customer_identity (customer_id)")
    hub.dispose()
    app = make_engine(sqlite_urls(folder)["audit_write"])
    audit_metadata.create_all(app)
    with app.begin() as conn:
        install_append_only_guard(conn)
    app.dispose()
    return data


def sqlite_urls(folder: str | Path) -> dict[str, str]:
    folder = Path(folder)
    app = f"sqlite:///{(folder / 'app.sqlite').as_posix()}"
    return {"hub": f"sqlite:///{(folder / 'hub.sqlite').as_posix()}", "audit_write": app, "audit_read": app}
