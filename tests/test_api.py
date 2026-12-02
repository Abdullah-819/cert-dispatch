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
