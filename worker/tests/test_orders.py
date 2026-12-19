"""The optional orders export, from upload to report (exit discipline, Part C): /preview
and /analyze take it, its rows are stored encrypted, and report and cycle_review jobs
pass every uploaded order to the engine (true 1R, exit classification, exit_at_plan
tracking). Synthetic data only (tests/synth.py); the coach model is always a stub."""

from __future__ import annotations

import json

import pytest
from coach_engine.cycle import ProgressView
from coach_engine.models import AccountInfo
from coach_engine.result import EngineResult, WarningItem, analyze
from conftest import TOKEN
from fastapi.testclient import TestClient
from stub_writer import StubWriter
from synth import ADOPTED_AT, EXIT_ACCOUNT, exits_uploads

import jobs
from app import app
from crypto import Envelope, LocalKeyWrapper
from parsing import merge_orders, parse_orders_upload, parse_uploads

AUTH = {"X-Worker-Token": TOKEN}
EXIT_AT_PLAN = {"kind": "exit_at_plan", "id": "exit_at_plan"}


def _env() -> Envelope:
    return Envelope(LocalKeyWrapper.from_env())


def _trader(conn, user: str = "user_exits") -> str:
    tid = str(conn.execute("INSERT INTO traders (clerk_user_id) VALUES (%s) RETURNING id", (user,)).fetchone()[0])
    conn.execute("INSERT INTO accounts (trader_id, external_name, kind, commission_per_side)"
                 " VALUES (%s, %s, 'eval', 0.62)", (tid, EXIT_ACCOUNT))
    return tid


def _files(fills: str, orders: str | None) -> list:
    out = [("files", ("fills.csv", fills.encode(), "text/csv"))]
    if orders is not None:
        out.append(("orders", ("orders.csv", orders.encode(), "text/csv")))
    return out


def _upload(conn, tid: str, fills: str, orders: str | None) -> dict:
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz) VALUES (%s, 'tradovate', 'UTC')"
                       " RETURNING id", (tid,)).fetchone()[0]
    r = TestClient(app).post("/analyze", files=_files(fills, orders), data={"upload_id": str(uid)}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "queued", r.json()
    return r.json()


def _drain(dsn, client) -> list[int]:
    ran = []
    while (jid := jobs.run_one(dsn, client=client)) is not None:
        ran.append(jid)
    return ran


def _stored(conn, rid: str, tid: str) -> tuple[dict, dict]:
    report_enc, result_enc = conn.execute("SELECT report_enc, engine_result_enc FROM reports WHERE id = %s",
                                          (rid,)).fetchone()
    return (json.loads(_env().open(bytes(report_enc), "reports", tid)),
            json.loads(_env().open(bytes(result_enc), "reports", tid)))


@pytest.fixture(scope="module")
def synth():
    return exits_uploads()


# --- /preview and /analyze ----------------------------------------------------

def test_preview_reads_the_orders_export(synth):
    (fills, orders), _ = synth
    r = TestClient(app).post("/preview", files=_files(fills, orders), headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["n_fills"] == 40
    assert body["orders"] == {"file": "orders.csv", "n_orders": 66, "n_stop_orders": 20,
                              "accounts": [EXIT_ACCOUNT], "unreadable_rows": [], "source_tz": "Etc/GMT+5",
                              "warnings": []}


def _scatter_fill_times(orders: str) -> str:
    """The orders export with its filled rows' Fill Time shifted by 0..3 hours in turn:
    joined to the fills, no one zone fits them."""
    import csv
    import io
    from datetime import datetime, timedelta
    rows = list(csv.reader(io.StringIO(orders)))
    col = [h.strip() for h in rows[0]].index("Fill Time")
    n = 0
    for r in rows[1:]:
        if r[col].strip():
            t = datetime.strptime(r[col].strip(), "%m/%d/%Y %H:%M:%S") + timedelta(hours=n % 4)
            r[col] = t.strftime("%m/%d/%Y %H:%M:%S")
            n += 1
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def test_orders_whose_zone_the_fills_contradict_are_left_out(dsn, conn, synth):
    (fills, orders), _ = synth
    bad = _scatter_fill_times(orders)
    r = TestClient(app).post("/preview", files=_files(fills, bad), headers=AUTH)
    assert r.status_code == 200, r.text
    o = r.json()["orders"]
    assert o["n_orders"] == 0 and o["source_tz"] is None
    assert len(o["warnings"]) == 1 and "left out" in o["warnings"][0]
    assert "--orders-tz" not in o["warnings"][0]
    assert "Set Tradovate's display time zone to your usual zone, export the Orders again, " \
           "and upload it with the fills from the same export." in o["warnings"][0]
    tid = _trader(conn, "user_badzone")
    out = _upload(conn, tid, fills, bad)
    assert out["n_orders"] == 0
    assert any("left out" in w for w in out["warnings"])
    assert not any("--orders-tz" in w for w in out["warnings"])
    assert conn.execute("SELECT count(*) FROM orders WHERE trader_id = %s", (tid,)).fetchone()[0] == 0


def test_preview_without_orders_says_null(synth):
    (fills, _), _ = synth
    r = TestClient(app).post("/preview", files=_files(fills, None), headers=AUTH)
    assert r.status_code == 200 and r.json()["orders"] is None


def test_a_fills_file_is_refused_as_the_orders_export(synth):
    (fills, _), _ = synth
    r = TestClient(app).post("/preview", files=_files(fills, fills), headers=AUTH)
    assert r.status_code == 422
    assert r.json()["detail"] == "[orders] orders.csv: not a Tradovate orders export"


def test_an_orders_export_without_a_readable_order_is_refused(synth):
    (fills, orders), _ = synth
    header = orders.splitlines()[0]
    r = TestClient(app).post("/preview", files=_files(fills, header + "\n"), headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"] == "[orders] orders.csv: no readable orders"


def test_orders_errors_are_marked_even_when_a_fills_file_shares_its_name(synth, monkeypatch):
    (fills, _), _ = synth
    files = [("files", ("same.csv", fills.encode(), "text/csv")),
             ("orders", ("same.csv", b"\xff\xfe not text", "text/csv"))]
    r = TestClient(app).post("/preview", files=files, headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"] == "[orders] same.csv: not UTF-8 text"
    import app as app_module
    monkeypatch.setattr(app_module, "MAX_FILE_BYTES", len(fills) + 1)
    files[1] = ("orders", ("same.csv", fills.encode() * 2, "text/csv"))
    r = TestClient(app).post("/preview", files=files, headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"].startswith("[orders] same.csv: larger than")


def test_the_orders_file_counts_toward_the_file_cap(synth, monkeypatch):
    (fills, orders), _ = synth
    import app as app_module
    monkeypatch.setattr(app_module, "MAX_FILES", 1)
    r = TestClient(app).post("/preview", files=_files(fills, orders), headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"].startswith("too many files")


def test_analyze_stores_each_order_encrypted(dsn, conn, synth):
    (fills, orders), _ = synth
    tid = _trader(conn)
    out = _upload(conn, tid, fills, orders)
    assert out["n_orders"] == 66
    rows = conn.execute("SELECT upload_id, payload_enc FROM orders WHERE trader_id = %s", (tid,)).fetchall()
    assert len(rows) == 66 and {str(r[0]) for r in rows} == {out["upload_id"]}
    for _, blob in rows:
        assert EXIT_ACCOUNT.encode() not in bytes(blob) and b"MESZ6" not in bytes(blob)
    first = json.loads(_env().open(bytes(rows[0][1]), "orders", tid))
    assert first["account"] == EXIT_ACCOUNT
    with pytest.raises(Exception):
        _env().open(bytes(rows[0][1]), "fills", tid)  # bound to its table


def test_orders_on_unknown_accounts_are_skipped_with_a_warning(dsn, conn, synth):
    (fills, orders), _ = synth
    tid = _trader(conn)
    extra = orders.rstrip("\n").splitlines()[1].replace(EXIT_ACCOUNT, "SYN-OTHER-1")
    out = _upload(conn, tid, fills, orders + extra + "\n")
    assert out["n_orders"] == 66
    assert "1 order row(s) on accounts you haven't added were skipped." in out["warnings"]
    assert not any("SYN-OTHER-1" in w for w in out["warnings"])


def test_orders_on_another_traders_account_are_skipped(dsn, conn, synth):
    """The orders' account exists, but under another trader: never stored for this one,
    and the other trader's rows are untouched (skip with a count-only warning)."""
    (fills, orders), _ = synth
    owner = _trader(conn, "user_owner")
    me = str(conn.execute("INSERT INTO traders (clerk_user_id) VALUES ('user_me') RETURNING id").fetchone()[0])
    conn.execute("INSERT INTO accounts (trader_id, external_name, kind, commission_per_side)"
                 " VALUES (%s, 'SYN-MINE-1', 'eval', 0.62)", (me,))
    mine = fills.replace(EXIT_ACCOUNT, "SYN-MINE-1")  # my fills; the orders name the owner's account
    out = _upload(conn, me, mine, orders)
    assert out["n_orders"] == 0
    assert "66 order row(s) on accounts you haven't added were skipped." in out["warnings"]
    assert not any(EXIT_ACCOUNT in w for w in out["warnings"])
    assert conn.execute("SELECT count(*) FROM orders WHERE trader_id = %s", (me,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM orders WHERE trader_id = %s", (owner,)).fetchone()[0] == 0
    assert jobs._load_orders(conn, me, _env()) is None


def test_unreadable_order_rows_are_warned_by_count(dsn, conn, synth):
    (fills, orders), _ = synth
    tid = _trader(conn)
    bad = orders.rstrip("\n").splitlines()[1].replace("MESZ6", "NOPE")
    out = _upload(conn, tid, fills, orders + bad + "\n" + bad + "\n")
    assert out["n_orders"] == 66
    assert "2 order row(s) in the orders export couldn't be read and were skipped." in out["warnings"]
    assert not any("NOPE" in w for w in out["warnings"])


def test_orders_zone_comes_from_the_fills(synth):
    """The export's local clock is found by joining filled orders to their fills by order
    id: fixed UTC-5 here (an hour behind ET in September). Without fills that join, it
    is still read as UTC-5, with a warning."""
    from datetime import datetime

    from coach_engine.timeutil import ET
    (fills, orders), _ = synth
    path = _tmp(orders)
    parsed = parse_uploads([("fills.csv", _tmp(fills))], "auto", None, None)
    res = parse_orders_upload("o.csv", path, parsed.fills)
    assert res.source_tz == "Etc/GMT+5" and res.warnings == []
    first = res.orders[0]
    assert first.placed_ts == first.filled_ts == datetime(2026, 9, 1, 9, 35, tzinfo=ET)
    assert all(o.cancelled_ts is None for o in res.orders)  # the export has no cancel time
    alone = parse_orders_upload("o.csv", path)
    assert alone.source_tz == "Etc/GMT+5" and "UTC-5" in alone.warnings[0]["message"]
    assert [o.placed_ts for o in alone.orders] == [o.placed_ts for o in res.orders]


def test_the_old_synthetic_orders_layout_is_refused(synth):
    (fills, _), _ = synth
    old = ("_timestamp,Order ID,Account,Contract,B/S,Type,Stop Price,Limit Price,Quantity,Status,"
           "Fill Time,Cancelled Time\n2026-09-01 13:35:00.000Z,1,SYN-EXIT-EVAL-9,MESZ6,Buy,Market,,,1,"
           "Filled,2026-09-01 13:35:00.000,\n")
    r = TestClient(app).post("/preview", files=_files(fills, old), headers=AUTH)
    assert r.status_code == 422
    assert r.json()["detail"] == "[orders] orders.csv: not a Tradovate orders export"


def test_a_bad_orders_file_stores_nothing(dsn, conn, synth):
    (fills, _), _ = synth
    tid = _trader(conn)
    uid = conn.execute("INSERT INTO uploads (trader_id, platform, source_tz) VALUES (%s, 'tradovate', 'UTC')"
                       " RETURNING id", (tid,)).fetchone()[0]
    r = TestClient(app).post("/analyze", files=_files(fills, fills), data={"upload_id": str(uid)}, headers=AUTH)
    assert r.status_code == 422
    assert conn.execute("SELECT count(*) FROM fills WHERE trader_id = %s", (tid,)).fetchone()[0] == 0
    assert conn.execute("SELECT status FROM uploads WHERE id = %s", (uid,)).fetchone()[0] == "pending"


# --- report jobs ---------------------------------------------------------------

def test_report_with_orders_has_exits_and_true_r(dsn, conn, synth):
    (fills, orders), _ = synth
    tid = _trader(conn)
    out = _upload(conn, tid, fills, orders)
    stub = StubWriter()
    assert len(_drain(dsn, stub)) == 1
    report, result = _stored(conn, out["report_id"], tid)
    assert result["meta"]["r"]["MES"]["source"] == "order_stop"
    f = result["registry"]["fields"]
    assert f["exits.n_classified"]["value"] == 20 and f["exits.n_manual"]["value"] == 6
    assert f["exits.n_plan"]["value"] == 14 and "exits.plan_share" in f
    assert [p["ref"] for p in result["process"]] == ["process.exit_at_plan"]
    # the stub writer adopted the offered process rule into the playbook
    rules = {r["rule"]["kind"]: r for r in report["playbook"]}
    assert rules["exit_at_plan"]["rule_text"] == "Exit only at your stop or your target"
    assert EXIT_ACCOUNT not in json.dumps(stub.requests)


def test_report_without_orders_is_unchanged(dsn, conn, synth):
    (fills, _), _ = synth
    tid = _trader(conn)
    out = _upload(conn, tid, fills, None)
    assert out["n_orders"] == 0
    _drain(dsn, StubWriter())
    report, result = _stored(conn, out["report_id"], tid)
    assert "exits" not in result and "process" not in result
    assert result["meta"]["r"]["MES"]["source"] != "order_stop"
    assert not any(k.startswith(("exits.", "process.")) for k in result["registry"]["fields"])
    assert not any(r["rule"]["kind"] == "exit_at_plan" for r in report["playbook"])
    # exactly what the engine gives without an order history
    parsed = parse_uploads([("fills.csv", _tmp(fills))], "tradovate", "UTC", None)
    accounts = {EXIT_ACCOUNT: AccountInfo(account=EXIT_ACCOUNT, kind="eval", commission_per_side="0.62")}
    direct = analyze(parsed.fills, accounts, input_warnings=[WarningItem(message=w["message"], file=w["file"])
                                                             for w in parsed.warnings])
    assert EngineResult.model_validate(result) == direct


def _tmp(text: str):
    import tempfile
    from pathlib import Path
    p = Path(tempfile.mkdtemp()) / "f.csv"
    p.write_text(text)
    return p


def test_orders_uploaded_twice_are_deduped(dsn, conn, synth):
    (fills, orders), _ = synth
    tid = _trader(conn)
    _upload(conn, tid, fills, orders)
    _upload(conn, tid, fills, orders)
    assert conn.execute("SELECT count(*) FROM orders WHERE trader_id = %s", (tid,)).fetchone()[0] == 132
    assert len(jobs._load_orders(conn, tid, _env())) == 66
    assert jobs._load_orders(conn, _trader(conn, "user_none"), _env()) is None


def test_merge_orders_keeps_copies_within_an_upload(synth):
    (_, orders), _ = synth
    one = parse_orders_upload("o.csv", _tmp(orders)).orders
    assert len(merge_orders([one, one])) == len(one)
    assert len(merge_orders([one + one[:1], one])) == len(one) + 1
    assert len(merge_orders([one[:1], one + one[:1]])) == len(one) + 1


def _working(o):
    """o as a stale export saw it: still working, no fill or cancel yet."""
    return o.model_copy(update={"status": "working", "filled_ts": None, "cancelled_ts": None})


def test_merge_orders_keeps_the_latest_state_per_order_id(synth):
    (_, orders), _ = synth
    one = parse_orders_upload("o.csv", _tmp(orders)).orders
    done = [o for o in one if o.status in ("filled", "cancelled")]
    stale = [_working(o) for o in done]
    for batches in ([stale, done], [done, stale]):  # the final state wins, whichever came first
        merged = merge_orders(batches)
        assert len(merged) == len(done)
        assert all(o.status in ("filled", "cancelled") for o in merged)
    # a re-export whose modify chain grew: the longer chain replaces the shorter
    x = next(o for o in done if o.type == "stop" and o.filled_ts is not None)
    end = x.filled_ts or x.cancelled_ts
    assert end is not None and x.stop_price is not None
    moved = x.model_copy(update={"placed_ts": x.placed_ts + (end - x.placed_ts) / 2, "stop_price": x.stop_price + 1})
    first = x.model_copy(update={"status": "other", "filled_ts": None, "cancelled_ts": None})
    merged = merge_orders([[x], [first, moved]])
    assert merged == sorted([first, moved], key=lambda o: o.placed_ts)
    # rows without an order id keep whole-row dedup
    anon = [o.model_copy(update={"order_id": None}) for o in one[:3]]
    assert len(merge_orders([anon, anon])) == 3


def test_progress_measures_exit_at_plan_with_orders(dsn, conn, synth):
    """Adopt exit_at_plan; the next upload's report job tracks it from the orders."""
    (f1, o1), (f2, o2) = synth
    tid = _trader(conn)
    first = _upload(conn, tid, f1, o1)
    _drain(dsn, StubWriter())
    body = {"rules": [EXIT_AT_PLAN], "targets": [], "rule_texts": ["Exit only at your stop or your target"]}
    pid = str(conn.execute(
        "INSERT INTO plans (trader_id, cycle_no, plan_enc, source_report_id, adopted_at)"
        " VALUES (%s, 1, %s, %s, %s) RETURNING id",
        (tid, _env().seal(json.dumps(body).encode(), "plans", tid), first["report_id"], ADOPTED_AT)).fetchone()[0])
    _upload(conn, tid, f2, o2)
    _drain(dsn, StubWriter())
    (blob,) = conn.execute("SELECT progress_enc FROM plans WHERE id = %s", (pid,)).fetchone()
    view = ProgressView.model_validate_json(_env().open(bytes(blob), "plans", tid))
    assert view.n_so_far == "30"
    (rule,) = view.rules
    assert rule.rule_text == "Exit only at your stop or your target"
    # 15 days of two trades; a hand exit every fifth trade breaks 6 of them
    assert (rule.days_kept, rule.days_total, rule.days_unmeasured) == ("9", "15", "0")
    assert (rule.decisions_kept, rule.decisions_total) == ("24", "30")


def test_progress_without_orders_leaves_exit_at_plan_unmeasured(dsn, conn, synth):
    (f1, _), (f2, _) = synth
    tid = _trader(conn)
    _upload(conn, tid, f1, None)
    _drain(dsn, StubWriter())
    body = {"rules": [EXIT_AT_PLAN], "targets": []}
    pid = str(conn.execute(
        "INSERT INTO plans (trader_id, cycle_no, plan_enc, adopted_at) VALUES (%s, 1, %s, %s) RETURNING id",
        (tid, _env().seal(json.dumps(body).encode(), "plans", tid), ADOPTED_AT)).fetchone()[0])
    _upload(conn, tid, f2, None)
    _drain(dsn, StubWriter())
    (blob,) = conn.execute("SELECT progress_enc FROM plans WHERE id = %s", (pid,)).fetchone()
    (rule,) = ProgressView.model_validate_json(_env().open(bytes(blob), "plans", tid)).rules
    assert (rule.days_kept, rule.days_total, rule.days_unmeasured) == ("0", "15", "15")


def test_cycle_review_job_passes_the_orders(dsn, conn, synth, monkeypatch):
    (fills, orders), _ = synth
    tid = _trader(conn)
    first = _upload(conn, tid, fills, orders)
    _drain(dsn, StubWriter())
    body = {"rules": [EXIT_AT_PLAN], "targets": []}
    pid = str(conn.execute(
        "INSERT INTO plans (trader_id, cycle_no, plan_enc, source_report_id, adopted_at)"
        " VALUES (%s, 1, %s, %s, %s) RETURNING id",
        (tid, _env().seal(json.dumps(body).encode(), "plans", tid), first["report_id"], ADOPTED_AT)).fetchone()[0])
    rid = str(conn.execute("INSERT INTO reports (trader_id, kind) VALUES (%s, 'cycle') RETURNING id",
                           (tid,)).fetchone()[0])
    jobs.enqueue(conn, tid, "cycle_review", {"report_id": rid, "plan_id": pid})
    seen = {}

    def spy(*a, **k):
        seen.update(k)
        raise ValueError("stop here")  # the real one needs 100 decisions

    monkeypatch.setattr(jobs, "cycle_review_result", spy)
    _drain(dsn, StubWriter())
    assert len(seen["orders"]) == 66
    assert all(o.account == EXIT_ACCOUNT for o in seen["orders"])


def test_load_orders_never_opens_another_traders_rows(dsn, conn, synth):
    (fills, orders), _ = synth
    a = _trader(conn, "user_a")
    _upload(conn, a, fills, orders)
    b = _trader(conn, "user_b")
    assert jobs._load_orders(conn, b, _env()) is None
