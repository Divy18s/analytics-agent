"""The new agent's parts, tested with a small SQLite database and a scripted (fake) LLM.
The routing tests show that different situations take different paths through the graph."""
import json
import sqlite3

import pandas as pd
import pytest
from langgraph.types import Command

from sqlagent import agent as A
from sqlagent.critic import double_counting_warnings, parse_verdict
from sqlagent.db import DuckDBDatabase, SQLiteDatabase
from sqlagent.schema import Schema
from tools.sqlguard import check_sql


@pytest.fixture()
def shop(tmp_path):
    p = tmp_path / "shop.sqlite"
    con = sqlite3.connect(p)
    con.executescript("""
    CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, city TEXT);
    CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id),
                         shipping REAL, status TEXT);
    CREATE TABLE items (item_id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(order_id), qty INTEGER);
    INSERT INTO customers VALUES (1,'Pune'),(2,'Delhi');
    INSERT INTO orders VALUES (10,1,5.0,'Delivered'),(11,2,7.0,'Cancelled');
    INSERT INTO items VALUES (100,10,1),(101,10,2),(102,11,4);
    """)
    con.commit()
    con.close()
    return SQLiteDatabase(p)


# ---------------- schema ----------------

def test_declared_foreign_keys_and_bfs_join_path(shop):
    s = Schema.build(shop)
    assert {str(f) for f in s.fks} == {"orders.customer_id -> customers.customer_id",
                                       "items.order_id -> orders.order_id"}
    path = s.join_path("customers", "items")
    assert [str(f) for f in path] == ["orders.customer_id -> customers.customer_id",
                                      "items.order_id -> orders.order_id"]
    assert "FOREIGN KEYS" in s.describe()


def test_inferred_foreign_keys_for_csv_uploads():
    frames = {"customers.csv": pd.DataFrame({"id": [1, 2], "city": ["Pune", "Delhi"]}),
              "orders.csv": pd.DataFrame({"order_id": [10, 11, 12], "customer_id": [1, 2, 2]}),
              "notes.csv": pd.DataFrame({"order_id": [10, 99], "text": ["a", "b"]})}
    s = Schema.build(DuckDBDatabase(frames))
    found = {str(f) for f in s.fks}
    assert "orders.customer_id -> customers.id" in found          # id naming convention + values checked
    assert not any(f.startswith("notes.order_id") for f in found)  # 99 not in orders: only 50% contained


def test_duckdb_cannot_touch_files():
    db = DuckDBDatabase({"t.csv": pd.DataFrame({"a": [1]})})
    assert not db.run("SELECT * FROM read_csv('C:/Windows/win.ini')").ok
    assert db.run("SELECT a FROM t").rows == [(1,)]


def test_guard_blocks_duckdb_file_commands():
    schema = {"t": ["a"]}
    for bad in ["COPY t TO 'out.csv'", "INSTALL httpfs", "LOAD httpfs", "EXPORT DATABASE 'x'"]:
        assert not check_sql(bad, schema, dialect="duckdb")[0], bad


# ---------------- critic ----------------

def test_double_counting_detected_on_real_data(shop):
    w = double_counting_warnings(
        "SELECT SUM(o.shipping) FROM orders o JOIN items i ON o.order_id = i.order_id", shop)
    assert w and "double counting" in w[0]
    assert not double_counting_warnings(
        "SELECT SUM(i.qty) FROM orders o JOIN items i ON o.order_id = i.order_id", shop)
    assert not double_counting_warnings(
        "SELECT COUNT(DISTINCT o.order_id) FROM orders o JOIN items i ON o.order_id = i.order_id", shop)
    # per-line maths mixing both sides is correct, not double counting (found on real data)
    assert not double_counting_warnings(
        "SELECT SUM(o.shipping * i.qty) FROM orders o JOIN items i ON o.order_id = i.order_id", shop)


def test_parse_verdict_is_robust():
    assert parse_verdict('ok {"verdict": "revise", "confidence": "high", "issues": ["x"]}')["verdict"] == "revise"
    v = parse_verdict("not json")
    assert v["verdict"] == "accept" and v["confidence"] == "low" and not v["parsed"]


# ---------------- routing with a scripted LLM ----------------

def scripted(replies):
    replies = list(replies)

    def fn(system, user):
        return {"content": replies.pop(0), "prompt_tokens": 10, "completion_tokens": 5}
    return fn


def sql(q):
    return f"```sql\n{q}\n```"


def accept(conf="high"):
    return json.dumps({"verdict": "accept", "confidence": conf, "issues": []})


GOOD = "SELECT c.city, SUM(i.qty) FROM customers c JOIN orders o ON o.customer_id = c.customer_id " \
       "JOIN items i ON i.order_id = o.order_id GROUP BY c.city"


def test_happy_path_two_llm_calls(shop):
    g = A.build_graph(shop, llm_fn=scripted([sql(GOOD), accept()]))
    s = A.ask(g, "quantity by city")
    assert s["status"] == "answered" and s["calls"] == 2 and not s["needs_human"]
    assert s["path"] == ["schema", "sql", "guard", "execute", "critic", "approval", "answer"]
    assert sorted(s["rows"]) == [("Delhi", 4), ("Pune", 3)]


def test_guard_rejection_goes_back_to_sql_agent(shop):
    g = A.build_graph(shop, llm_fn=scripted([sql("DELETE FROM orders"), sql(GOOD), accept()]))
    s = A.ask(g, "quantity by city")
    assert s["status"] == "answered" and s["attempts"] == 2
    assert s["path"][:5] == ["schema", "sql", "guard", "feedback", "sql"]


def test_database_error_is_repaired(shop):
    g = A.build_graph(shop, llm_fn=scripted([sql("SELECT cty FROM customers"),
                                             sql("SELECT city FROM customers"), accept()]))
    s = A.ask(g, "list cities")
    assert s["status"] == "answered" and "execute" in s["path"] and s["path"].count("sql") == 2


def test_critic_sends_work_back(shop):
    revise = json.dumps({"verdict": "revise", "confidence": "high",
                         "issues": ["Filter status='Delivered' was not requested"]})
    g = A.build_graph(shop, llm_fn=scripted([
        sql("SELECT COUNT(*) FROM orders WHERE status = 'Delivered'"), revise,
        sql("SELECT COUNT(*) FROM orders"), accept()]))
    s = A.ask(g, "how many orders?")
    assert s["rows"] == [(2,)] and "revise" in s["path"] and s["calls"] == 4


def test_gives_up_after_three_attempts(shop):
    g = A.build_graph(shop, llm_fn=scripted([sql("SELECT nope FROM customers")] * 3))
    s = A.ask(g, "x")
    assert s["status"] == "failed" and s["attempts"] == 3


def test_low_confidence_is_flagged_for_a_human_in_batch_mode(shop):
    g = A.build_graph(shop, llm_fn=scripted([sql("SELECT city FROM customers"), accept("low")]))
    s = A.ask(g, "cities")
    assert s["status"] == "answered" and s["needs_human"]


def test_interactive_clarification_pauses_and_resumes(shop):
    ask_user = json.dumps({"verdict": "ask_user", "confidence": "low", "issues": [],
                           "question_to_user": "Include cancelled orders?"})
    g = A.build_graph(shop, llm_fn=scripted([sql("SELECT COUNT(*) FROM orders"), ask_user,
                                             sql("SELECT COUNT(*) FROM orders WHERE status <> 'Cancelled'"),
                                             accept()]), checkpointer=A.MemorySaver())
    cfg = {"configurable": {"thread_id": "t1"}, "recursion_limit": 60}
    out = g.invoke({"question": "how many orders?", "hint": "", "interactive": True, "use_critic": True,
                    "path": [], "calls": 0, "prompt_tokens": 0, "completion_tokens": 0}, cfg)
    assert out["__interrupt__"][0].value["question"] == "Include cancelled orders?"
    final = g.invoke(Command(resume="no, exclude cancelled"), cfg)
    assert final["status"] == "answered" and final["rows"] == [(1,)]
    assert "Clarification from the user: no, exclude cancelled" in final["question"]
