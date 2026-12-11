import pytest

from querymind.guardrail import GuardrailError, check_sql, tables_in_query

TABLES = {"orders", "order_items", "customers", "products"}

ALLOWED = [
    "SELECT * FROM orders",
    "select count(*) from orders where status = 'delivered';",
    "WITH t AS (SELECT customer_id, COUNT(*) n FROM orders GROUP BY 1) SELECT * FROM t WHERE n > 3",
    "SELECT customer_id FROM orders UNION SELECT customer_id FROM customers",
    "SELECT o.order_id, SUM(oi.quantity) OVER (PARTITION BY o.customer_id) FROM orders o JOIN order_items oi USING (order_id)",
    "SELECT DATE_TRUNC('month', order_date)::date, COUNT(*) FROM orders GROUP BY 1",
    "SELECT name FROM products WHERE name LIKE '%Kettle%'",
    "SELECT * FROM (SELECT * FROM orders) sub",
]

BLOCKED = [
    ("DELETE FROM orders", "Only SELECT"),
    ("UPDATE orders SET status = 'x'", "Only SELECT"),
    ("INSERT INTO orders VALUES (1)", "Only SELECT"),
    ("DROP TABLE orders", "Only SELECT"),
    ("TRUNCATE orders", ""),
    ("SELECT 1; DROP TABLE orders", "Exactly one"),
    ("SELECT * INTO backup FROM orders", "INTO"),
    ("SELECT * FROM orders FOR UPDATE", "LOCK"),
    ("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "DELETE"),
    ("SELECT pg_sleep(10)", "pg_sleep"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("SELECT * FROM pg_catalog.pg_authid", "system catalog"),
    ("SELECT * FROM information_schema.tables", "system catalog"),
    ("SELECT * FROM pg_shadow", "system catalog"),
    ("COPY orders TO '/tmp/out.csv'", ""),
    ("GRANT ALL ON orders TO public", ""),
    ("SET statement_timeout = 0", ""),
    ("SELECT * FROM salaries", "Unknown table"),
    ("", "Empty"),
    ("SELEC * FRM orders", ""),
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allows_read_only_queries(sql):
    result = check_sql(sql, allowed_tables=TABLES)
    assert result.tables <= TABLES
    assert not result.sql.endswith(";")


@pytest.mark.parametrize(("sql", "fragment"), BLOCKED)
def test_blocks_unsafe_queries(sql, fragment):
    with pytest.raises(GuardrailError) as exc:
        check_sql(sql, allowed_tables=TABLES)
    assert fragment in str(exc.value)


def test_cte_names_are_not_treated_as_tables():
    res = check_sql("WITH recent AS (SELECT * FROM orders) SELECT * FROM recent", allowed_tables=TABLES)
    assert res.tables == {"orders"}


def test_tables_in_query():
    sql = "WITH x AS (SELECT * FROM orders o JOIN customers c USING (customer_id)) SELECT * FROM x JOIN products p ON true"
    assert tables_in_query(sql) == {"orders", "customers", "products"}


def test_sqlite_dialect():
    assert check_sql("SELECT strftime('%Y', order_date) FROM orders", dialect="sqlite", allowed_tables=TABLES)


HUB_TABLES = {"crm.customers", "billing.accounts", "network.sims", "identity.customer_identity"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM crm.customers",
        "SELECT c.full_name FROM crm.customers c JOIN billing.accounts a ON norm_ic(a.id_no) = norm_ic(c.ic_number)",
        "WITH x AS (SELECT msisdn FROM network.sims) SELECT * FROM x",
        "SELECT * FROM CRM.Customers",
    ],
)
def test_schema_qualified_tables(sql):
    assert check_sql(sql, allowed_tables=HUB_TABLES).tables <= HUB_TABLES


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        ("SELECT * FROM customers", "schema.table"),
        ("SELECT * FROM hr.salaries", "Unknown schema 'hr'"),
        ("SELECT * FROM crm.salaries", "Unknown table 'crm.salaries'"),
        ("SELECT * FROM public.customers", "Unknown schema 'public'"),
        ("SELECT * FROM crm_db.public.customers", "Cross-database"),
        ("SELECT * FROM postgres_fdw_get_connections()", "postgres_fdw_get_connections"),
        ("SELECT * FROM temp.scratch", "system catalog"),
    ],
)
def test_rejects_unknown_schemas_and_tables(sql, fragment):
    with pytest.raises(GuardrailError) as exc:
        check_sql(sql, allowed_tables=HUB_TABLES)
    assert fragment in str(exc.value)


def test_default_schema_prefix_is_accepted():
    assert check_sql("SELECT * FROM public.orders", allowed_tables=TABLES).tables == {"orders"}


def test_tables_in_query_keeps_schemas():
    sql = "SELECT * FROM crm.customers c JOIN billing.accounts a ON true JOIN public.orders o ON true"
    assert tables_in_query(sql) == {"crm.customers", "billing.accounts", "orders"}
