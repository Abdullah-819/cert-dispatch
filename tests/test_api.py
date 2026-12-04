import csv
import io
import zipfile

CSV = (
    "email,certificate,name\n"
    "ayesha@example.com,ayesha.pdf,Ayesha Khan\n"
    "bilal@example.com,BILAL.pdf,Bilal\n"
    "bad-email,carol.pdf,Carol\n"
    "ayesha@example.com,dan.pdf,Dan\n"
    "erin@example.com,missing.pdf,Erin\n"
    "frank@example.com,,Frank\n"
    "gina@example.com,ayesha.pdf,Gina\n"
)


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, d in entries.items():
            zf.writestr(n, d)
    return buf.getvalue()


def create(client, csv_text=CSV, files=None, **extra):
    files = (
        files
        if files is not None
        else [
            ("certificates", ("ayesha.pdf", b"%PDF-1", "application/pdf")),
            ("certificates", ("bilal.pdf", b"%PDF-2", "application/pdf")),
        ]
    )
    data = {"name": "Spring", "subject": "Your certificate", "body": "Hi {name}"} | extra
    return client.post(
        "/api/campaigns",
        data=data,
        files=[("csv", ("r.csv", csv_text.encode(), "text/csv")), *files],
    )


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/api/health").json() == {"status": "ok"}


def test_create_returns_validation_summary(client):
    r = create(client)
    assert r.status_code == 201, r.text
    s = r.json()["summary"]
    assert s["total"] == 7 and s["ready"] == 3 and s["invalid"] == 4
    assert s["reasons"] == {
        "bad_email": 1,
        "duplicate": 1,
        "missing_file": 1,
        "empty_certificate": 1,
    }
    assert s["warnings"] == 1  # ayesha.pdf used by Ayesha and Gina


def test_get_campaign_has_counters_and_draft_state(client):
    cid = create(client).json()["campaign_id"]
    c = client.get(f"/api/campaigns/{cid}").json()
    assert c["state"] == "draft"
    assert c["counts"] == {
        "total": 7,
        "pending": 3,
        "sending": 0,
        "sent": 0,
        "failed": 0,
        "invalid": 4,
        "unknown": 0,
    }
    assert [x["id"] for x in client.get("/api/campaigns").json()] == [cid]


def test_zip_upload_and_case_insensitive_match(client):
    z = make_zip({"nested/ayesha.pdf": b"x", "BILAL.PDF": b"y"})
    r = create(client, files=[("zip", ("certs.zip", z, "application/zip"))])
    assert r.json()["summary"]["ready"] == 3


def test_disallowed_extension_reported(client):
    r = create(
        client,
        csv_text="email,certificate\na@x.com,run.exe\n",
        files=[("certificates", ("run.exe", b"x", "application/octet-stream"))],
    )
    assert r.json()["summary"]["reasons"] == {"bad_extension": 1}


def test_bad_csv_rejected_and_nothing_created(client):
    r = create(client, csv_text="email\na@x.com\n")
    assert r.status_code == 400 and "certificate" in r.json()["detail"]
    assert client.get("/api/campaigns").json() == []


def test_zip_bomb_rejected(client, settings):
    settings.max_certificate_mb = 1
    z = make_zip({"ayesha.pdf": b"0" * (2 * 1024 * 1024)})
    r = create(client, files=[("zip", ("c.zip", z, "application/zip"))])
    assert r.status_code == 400
    assert client.get("/api/campaigns").json() == []


def test_header_injection_in_subject_rejected(client):
    assert create(client, subject="Hi\r\nBcc: x@y.com").status_code == 422


def test_upload_size_limit(client, settings):
    settings.max_upload_mb = 0
    assert create(client).status_code == 413


def test_unknown_campaign_404(client):
    assert client.get("/api/campaigns/nope").status_code == 404
    assert client.get("/api/campaigns/nope/recipients").status_code == 404
    assert client.get("/api/campaigns/nope/export").status_code == 404


def test_recipients_filter_search_paging(client):
    cid = create(client).json()["campaign_id"]
    url = f"/api/campaigns/{cid}/recipients"
    assert client.get(url).json()["total"] == 7
    pending = client.get(url, params={"status": "pending"}).json()
    assert [r["email"] for r in pending["items"]] == [
        "ayesha@example.com",
        "bilal@example.com",
        "gina@example.com",
    ]
    assert client.get(url, params={"q": "BILAL"}).json()["total"] == 1
    assert client.get(url, params={"q": "%"}).json()["total"] == 0  # wildcard is escaped
    page = client.get(url, params={"limit": 2, "offset": 2}).json()
    assert page["total"] == 7 and [r["row_number"] for r in page["items"]] == [4, 5]
    assert client.get(url, params={"status": "bogus"}).status_code == 400


def test_export_invalid_rows_csv(client):
    cid = create(client).json()["campaign_id"]
    r = client.get(f"/api/campaigns/{cid}/export", params={"status": "invalid"})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert len(rows) == 4
    assert {x["error"] for x in rows} >= {
        "duplicate of row 2",
        "certificate file not found: missing.pdf",
    }


def test_export_neutralises_formulas(client):
    text = 'email,certificate,name\na@x.com,a.pdf,=HYPERLINK("http://evil")\nb@x.com,a.pdf,-1+1\n'
    cid = create(
        client,
        csv_text=text + "c@x.com,@cmd.pdf,ok\n",
        files=[("certificates", ("a.pdf", b"x", "application/pdf"))],
    ).json()["campaign_id"]
    # make every row exportable regardless of status
    r = client.get(f"/api/campaigns/{cid}/export", params={"status": "pending,invalid"})
    body = r.content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(body)))
    assert any(x["name"] == '\'=HYPERLINK("http://evil")' for x in rows)
    assert any(x["name"] == "'-1+1" for x in rows)
    assert all(not x["name"].startswith(("=", "-", "+", "@")) for x in rows)
    assert any(x["certificate"] == "'@cmd.pdf" for x in rows)


def smtp_body(fake_smtp, **over):
    from tests.fake_smtp import PASSWORD, USER

    return {
        "host": fake_smtp.host,
        "port": fake_smtp.port,
        "security": "none",
        "username": USER,
        "password": PASSWORD,
        "from_address": "certs@example.org",
    } | over


def test_test_smtp_endpoint(client, fake_smtp):
    cid = create(client).json()["campaign_id"]
    url = f"/api/campaigns/{cid}/test-smtp"
    assert client.post(url, json=smtp_body(fake_smtp)).json() == {"ok": True, "error": None}
    assert fake_smtp.received == []
    bad = client.post(url, json=smtp_body(fake_smtp, password="nope")).json()
    assert bad["ok"] is False and "authentication failed" in bad["error"]
    assert "nope" not in bad["error"]


def test_test_smtp_validates_input(client, fake_smtp):
    cid = create(client).json()["campaign_id"]
    url = f"/api/campaigns/{cid}/test-smtp"
    assert client.post(url, json=smtp_body(fake_smtp, from_address="nope")).status_code == 422
    assert client.post(url, json=smtp_body(fake_smtp, port=0)).status_code == 422
    assert (
        client.post("/api/campaigns/missing/test-smtp", json=smtp_body(fake_smtp)).status_code
        == 404
    )


# ------------------------------------------------------------ start / pause / resume / retry


def wait_state(client, cid, wanted, timeout=20):
    from tests.helpers import wait_for

    ok = wait_for(lambda: client.get(f"/api/campaigns/{cid}").json()["state"] in wanted, timeout)
    return ok, client.get(f"/api/campaigns/{cid}").json()


def certs(n):
    return [
        ("certificates", (f"u{i}.pdf", f"%PDF {i}".encode(), "application/pdf")) for i in range(n)
    ]


def many_csv(n):
    return "email,certificate,name\n" + "".join(
        f"u{i}@example.com,u{i}.pdf,U{i}\n" for i in range(n)
    )


def test_full_flow_upload_validate_start_done(client, fake_smtp):
    from tests.helpers import assert_at_most_once

    n = 12
    r = create(client, csv_text=many_csv(n), files=certs(n))
    cid, summary = r.json()["campaign_id"], r.json()["summary"]
    assert summary["ready"] == n and summary["invalid"] == 0
    assert fake_smtp.received == []  # validation sends nothing

    started = client.post(f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp, delay_seconds=0))
    assert started.status_code == 200 and started.json()["state"] in ("running", "done")
    ok, c = wait_state(client, cid, {"done"})
    assert ok, c
    assert c["counts"]["sent"] == n and c["counts"]["pending"] == 0
    assert len(fake_smtp.received) == n
    assert_at_most_once(fake_smtp)
    sent = client.get(f"/api/campaigns/{cid}/recipients", params={"status": "sent"}).json()
    assert sent["total"] == n and all(i["smtp_code"] == 250 for i in sent["items"])


def test_start_errors(client, fake_smtp):
    cid = create(client, csv_text=many_csv(2), files=certs(2)).json()["campaign_id"]
    assert client.post("/api/campaigns/nope/start", json=smtp_body(fake_smtp)).status_code == 404
    bad = smtp_body(fake_smtp)
    bad.pop("host")
    assert client.post(f"/api/campaigns/{cid}/start", json=bad).status_code == 422
    assert (
        client.post(
            f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp, delay_seconds=0)
        ).status_code
        == 200
    )
    ok, _ = wait_state(client, cid, {"done"})
    assert ok
    # done campaigns cannot be started or resumed
    assert client.post(f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp)).status_code == 409
    assert client.post(f"/api/campaigns/{cid}/resume", json=smtp_body(fake_smtp)).status_code == 409


def test_cannot_start_with_nothing_ready(client, fake_smtp):
    cid = create(client, csv_text="email,certificate\nbad,x.pdf\n", files=[]).json()["campaign_id"]
    r = client.post(f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp))
    assert r.status_code == 409 and "no pending" in r.json()["detail"]


def test_double_start_is_rejected(client, fake_smtp):
    n = 6
    cid = create(client, csv_text=many_csv(n), files=certs(n)).json()["campaign_id"]
    body = smtp_body(fake_smtp, delay_seconds=0.3)
    assert client.post(f"/api/campaigns/{cid}/start", json=body).status_code == 200
    again = client.post(f"/api/campaigns/{cid}/start", json=body)
    assert again.status_code == 409
    assert client.post(f"/api/campaigns/{cid}/resume", json=body).status_code == 409
    client.post(f"/api/campaigns/{cid}/pause")
    wait_state(client, cid, {"paused", "done"})


def test_pause_then_resume_via_api(client, fake_smtp):
    from tests.helpers import assert_at_most_once, wait_for

    n = 8
    cid = create(client, csv_text=many_csv(n), files=certs(n)).json()["campaign_id"]
    client.post(f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp, delay_seconds=0.2))
    assert wait_for(lambda: len(fake_smtp.received) >= 2)
    assert client.post(f"/api/campaigns/{cid}/pause").status_code == 200
    ok, c = wait_state(client, cid, {"paused"})
    assert ok and 0 < c["counts"]["pending"] < n
    assert client.post(f"/api/campaigns/{cid}/pause").status_code == 409  # not running any more

    assert (
        client.post(
            f"/api/campaigns/{cid}/resume", json=smtp_body(fake_smtp, delay_seconds=0)
        ).status_code
        == 200
    )
    ok, c = wait_state(client, cid, {"done"})
    assert ok and c["counts"]["sent"] == n
    assert_at_most_once(fake_smtp)


def test_auth_failure_then_resume_with_correct_password(client, fake_smtp):
    cid = create(client, csv_text=many_csv(3), files=certs(3)).json()["campaign_id"]
    client.post(
        f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp, password="wrong", delay_seconds=0)
    )
    ok, c = wait_state(client, cid, {"stopped_error"})
    assert ok and "authentication failed" in c["last_error"] and c["counts"]["pending"] == 3
    assert "wrong" not in c["last_error"]
    assert (
        client.post(
            f"/api/campaigns/{cid}/resume", json=smtp_body(fake_smtp, delay_seconds=0)
        ).status_code
        == 200
    )
    ok, c = wait_state(client, cid, {"done"})
    assert ok and c["counts"]["sent"] == 3 and c["last_error"] is None


def test_retry_only_touches_failed_unless_unknown_requested(client, fake_smtp):
    from tests.helpers import assert_at_most_once

    n = 5
    fake_smtp.reject_rcpt = {"u1@example.com"}
    fake_smtp.drop_on = {"u2@example.com"}
    cid = create(client, csv_text=many_csv(n), files=certs(n)).json()["campaign_id"]
    client.post(f"/api/campaigns/{cid}/start", json=smtp_body(fake_smtp, delay_seconds=0))
    ok, c = wait_state(client, cid, {"done"})
    assert (
        ok
        and c["counts"]["failed"] == 1
        and c["counts"]["unknown"] == 1
        and c["counts"]["sent"] == 3
    )

    # default: only failed rows are requeued, unknown stays untouched
    fake_smtp.reject_rcpt = set()
    r = client.post(f"/api/campaigns/{cid}/retry").json()
    assert r == {"requeued": 1, "state": "paused"}
    c = client.get(f"/api/campaigns/{cid}").json()
    assert c["counts"]["unknown"] == 1 and c["counts"]["pending"] == 1 and c["counts"]["sent"] == 3

    client.post(f"/api/campaigns/{cid}/resume", json=smtp_body(fake_smtp, delay_seconds=0))
    ok, c = wait_state(client, cid, {"done"})
    assert ok and c["counts"]["sent"] == 4 and c["counts"]["unknown"] == 1
    assert fake_smtp.deliveries("u2@example.com") == 1  # unknown one never re-sent
    assert_at_most_once(fake_smtp)

    # only when explicitly included does unknown go back to pending
    assert (
        client.post(f"/api/campaigns/{cid}/retry", params={"statuses": "unknown"}).json()[
            "requeued"
        ]
        == 1
    )
    assert (
        client.post(f"/api/campaigns/{cid}/retry", params={"statuses": "sent"}).status_code == 400
    )
    assert (
        client.post(f"/api/campaigns/{cid}/retry", params={"statuses": "bogus"}).status_code == 400
    )
    assert client.post("/api/campaigns/nope/retry").status_code == 404


# ------------------------------------------------------------------ extra (typed) recipients


def test_extra_recipients_appended_to_csv_and_validated(client):
    extra = (
        "zed@example.com, ayesha.pdf, Zed\n"
        "bad-email,bilal.pdf,Bad\n"
        "ayesha@example.com,bilal.pdf,Dup\n"
    )
    r = create(client, extra_recipients=extra)
    assert r.status_code == 201, r.text
    cid = r.json()["campaign_id"]
    rows = client.get(f"/api/campaigns/{cid}/recipients?q=zed").json()["items"]
    assert [(x["email"], x["status"], x["certificate_file"]) for x in rows] == [
        ("zed@example.com", "pending", "ayesha.pdf")
    ]
    reasons = r.json()["summary"]["reasons"]
    assert reasons["bad_email"] == 2  # the CSV's bad row + the typed one
    assert reasons["duplicate"] == 2  # CSV's duplicate + typed duplicate of ayesha@
    assert r.json()["summary"]["total"] == 10  # 7 CSV rows + 3 typed


def test_extra_recipients_without_any_csv(client):
    files = [("certificates", ("a.pdf", b"%PDF-1", "application/pdf"))]
    r = client.post(
        "/api/campaigns",
        data={
            "name": "N",
            "subject": "S",
            "body": "Hi {name}",
            "extra_recipients": "one@example.com,a.pdf,One\ntwo@example.com,a.pdf\n",
        },
        files=files,
    )
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["ready"] == 2 and r.json()["summary"]["total"] == 2


def test_no_csv_and_no_extra_is_rejected(client):
    r = client.post("/api/campaigns", data={"name": "N", "subject": "S", "body": "b"})
    assert r.status_code == 400


def test_extra_line_with_too_many_fields_rejected(client):
    r = create(client, extra_recipients="a@example.com,a.pdf,Name,oops\n")
    assert r.status_code == 400 and "too many fields" in r.json()["detail"]


def test_extra_respects_csv_column_order(client):
    csv_text = "name,certificate,email\nAyesha,ayesha.pdf,ayesha@example.com\n"
    r = create(client, csv_text=csv_text, extra_recipients="new@example.com,bilal.pdf,Newbie")
    assert r.status_code == 201, r.text
    cid = r.json()["campaign_id"]
    row = client.get(f"/api/campaigns/{cid}/recipients?q=new@").json()["items"][0]
    assert (row["email"], row["name"], row["certificate_file"]) == (
        "new@example.com",
        "Newbie",
        "bilal.pdf",
    )
