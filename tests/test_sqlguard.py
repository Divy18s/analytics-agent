from tools.sqlguard import check_sql

SCHEMA = {"orders": ["order_id", "customer_id", "amount", "status"],
          "customers": ["customer_id", "city", "First Name"]}


def ok(sql):
    return check_sql(sql, SCHEMA)[0]


def test_allows_normal_selects():
    assert ok("SELECT city, SUM(amount) FROM orders o JOIN customers c ON o.customer_id = c.customer_id GROUP BY city")
    assert ok("SELECT COUNT(*) AS n FROM orders WHERE status = 'Cancelled' ORDER BY n")
    assert ok('SELECT "First Name" FROM customers')
    assert ok("WITH t AS (SELECT customer_id, SUM(amount) s FROM orders GROUP BY customer_id) SELECT MAX(s) FROM t")
    assert ok("SELECT city FROM customers UNION SELECT status FROM orders")


def test_blocks_writes_and_multiple_statements():
    for bad in ["DELETE FROM orders", "DROP TABLE orders", "UPDATE orders SET amount = 0",
                "INSERT INTO orders VALUES (1, 1, 1, 'x')", "SELECT 1; DROP TABLE orders",
                "ATTACH DATABASE 'x.db' AS x", "PRAGMA table_info(orders)"]:
        assert not ok(bad), bad


def test_blocks_unknown_tables_with_useful_reason():
    good, reason = check_sql("SELECT * FROM sales", SCHEMA)
    assert not good and "unknown table 'sales'" in reason
    assert not ok("WITH t AS (SELECT * FROM sales) SELECT * FROM t")


def test_double_quoted_values_are_allowed():
    """SQLite reads an unknown "double-quoted" name as a string literal (Spider uses this)."""
    assert ok('SELECT COUNT(*) FROM orders WHERE status = "Cancelled"')


def test_rejects_garbage():
    assert not ok("this is not sql at all )(")
