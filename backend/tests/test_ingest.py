from app.core.ingest import ingest_csv, table_name_for
from app.core.session import Session


def test_sample_tables_loaded_with_types(session):
    t = session.tables["sales_orders"]
    kinds = {c.name: c.kind for c in t.columns}
    assert kinds["order_date"] == "temporal"
    assert kinds["revenue"] == "numeric"
    assert kinds["region"] == "categorical"
    assert t.rows > 5000


def test_quality_report_finds_injected_issues(session):
    issues = {(i["type"], i["column"]) for i in session.tables["sales_orders"].quality["issues"]}
    assert ("duplicates", None) in issues
    assert ("missing", "channel") in issues
    assert ("negative_values", "revenue") in issues


def test_rejects_bad_files(settings):
    s = Session(settings)
    assert not ingest_csv(s, "empty.csv", b"").ok
    assert not ingest_csv(s, "image.png", b"\x89PNG").ok
    assert not ingest_csv(s, "bin.csv", b"a,b\n\x00\x00\x00").ok
    assert "header but no data" in ingest_csv(s, "hdr.csv", b"a,b\n").error
    assert not s.tables


def test_handles_messy_headers_semicolons_and_latin1(settings):
    s = Session(settings)
    raw = "Unit Price;Région;Unit Price\n1,5;Nord;2\n2,5;Sud;3\n".encode("latin-1")
    res = ingest_csv(s, "Messy File (v2).csv", raw)
    assert res.ok, res.error
    assert res.table == "messy_file_v2"
    cols = [c.name for c in s.tables[res.table].columns]
    assert cols[0] == "unit_price" and cols[2].startswith("unit_price_")
    assert res.warnings


def test_table_names_are_unique_and_safe():
    assert table_name_for("2024 Sales.csv", set()) == "t_2024_sales"
    assert table_name_for("sales.csv", {"sales"}) == "sales_2"
    assert table_name_for("'; DROP TABLE x; --.csv", set()) == "drop_table_x"


def test_reupload_replaces_query_cache(settings):
    s = Session(settings)
    ingest_csv(s, "a.csv", b"x\n1\n2\n")
    assert s.query("SELECT SUM(x) FROM a").rows[0][0] == 3
    s.drop_table("a")
    ingest_csv(s, "a.csv", b"x\n10\n")
    assert s.query("SELECT SUM(x) FROM a").rows[0][0] == 10
