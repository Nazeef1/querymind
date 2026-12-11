import datetime as dt
from decimal import Decimal

import pytest

from querymind.config import PROJECT_ROOT
from querymind.db import QueryExecutionError, SQLExecutor, make_engine, to_jsonable
from querymind.embeddings import HashingEmbedder
from querymind.guardrail import GuardrailError
from querymind.sample_db import generate, metadata
from querymind.schema_catalog import SchemaCatalog

DESCRIPTIONS = PROJECT_ROOT / "data" / "schema_descriptions.yaml"


@pytest.fixture(scope="module")
def engine(sqlite_url):
    return make_engine(sqlite_url)


@pytest.fixture(scope="module")
def catalog(engine):
    cat = SchemaCatalog.from_engine(engine, DESCRIPTIONS)
    cat.build_index(HashingEmbedder())
    return cat


def test_generation_is_deterministic():
    a, b = generate(scale=0.05, seed=7), generate(scale=0.05, seed=7)
    assert a["orders"] == b["orders"]
    assert set(a) == set(metadata.tables)


def test_executor_runs_and_caps_rows(engine):
    ex = SQLExecutor(engine, max_rows=5)
    res = ex.execute("SELECT order_id, order_date FROM orders ORDER BY order_id")
    assert res.columns == ["order_id", "order_date"]
    assert res.row_count == 5 and res.truncated
    assert isinstance(res.rows[0][1], str)


def test_executor_rejects_writes_and_reports_db_errors(engine):
    ex = SQLExecutor(engine, allowed_tables={"orders"})
    with pytest.raises(GuardrailError):
        ex.execute("DELETE FROM orders")
    with pytest.raises(QueryExecutionError) as exc:
        ex.execute("SELECT no_such_column FROM orders")
    assert "no_such_column" in str(exc.value)
    # the connection is left writable for other users of the engine after a read-only query
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TEMP TABLE scratch (x int)")


def test_to_jsonable():
    assert to_jsonable(Decimal("12.50")) == 12.5
    assert to_jsonable(Decimal("100.00")) == 100
    assert to_jsonable(dt.date(2025, 1, 2)) == "2025-01-02"
    assert to_jsonable(dt.timedelta(hours=1)) == 3600.0


def test_catalog_introspection(catalog):
    assert len(catalog.tables) == 13
    orders = catalog.tables["orders"]
    status = next(c for c in orders.columns if c.name == "status")
    assert status.values == ["cancelled", "delivered", "pending", "returned", "shipped"]
    customer = next(c for c in orders.columns if c.name == "customer_id")
    assert customer.foreign_key == "customers.customer_id"
    assert "Exclude cancelled orders" in orders.description
    email = next(c for c in catalog.tables["customers"].columns if c.name == "email")
    assert email.values is None  # high-cardinality / skipped columns are not enumerated
    rendered = catalog.render(["orders"])
    assert "REFERENCES customers.customer_id" in rendered and "'delivered'" in rendered


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("average satisfaction score of support tickets", "support_tickets"),
        ("stock on hand below the reorder level", "inventory"),
        ("marketing campaign budget", "marketing_campaigns"),
        ("which supplier has the best rating", "suppliers"),
    ],
)
def test_schema_search(catalog, question, expected):
    hits = [h.name for h in catalog.search(question, k=3)]
    assert expected in hits


def test_related_tables(catalog):
    assert "orders" in catalog.related_tables(["order_items"])
    assert "products" in catalog.related_tables(["order_items"])


def test_telco_catalog_reads_every_schema(telco_dir):
    from querymind.telco.hub import make_hub_engine, sqlite_urls

    engine = make_hub_engine(sqlite_urls(telco_dir.path)["hub"])
    cat = SchemaCatalog.from_engine(engine, PROJECT_ROOT / "data" / "telco_descriptions.yaml")
    assert {
        "identity.customer_identity",
        "crm.customers",
        "billing.invoices",
        "porting.port_requests",
    } <= set(cat.tables)
    assert cat.schemas == {"identity", "crm", "billing", "network", "porting"}
    customers = cat.tables["crm.customers"]
    ic = next(c for c in customers.columns if c.name == "ic_number")
    assert ic.pii and ic.values is None  # PII is never sampled
    assert "billing.accounts.id_no via norm_ic()" in ic.links
    status = next(c for c in customers.columns if c.name == "status")
    assert not status.pii and status.values == ["active", "inactive"]
    assert "PII | LINKS" in cat.render(["crm.customers"])
    assert "billing.accounts" in cat.related_tables(["crm.customers"])
    assert cat.pii_columns()["billing.accounts"] == {"id_no", "account_name"}
    engine.dispose()
