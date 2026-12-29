from fastapi.testclient import TestClient

from app.access import COOKIE, local_admin, ANALYSIS, ENGINEERING
from app.main import create_app
from conftest import admin_client


def test_access_and_revocation(test_settings):
    app = create_app(test_settings)
    auth = "/api/auth/"
    users = "/api/v2/users"
    password = "synthetic password A"

    def login(name):
        response = client.post(auth+"login", json={"login":name,"password":password})
        assert response.status_code == 200
        current = client.get(auth+"me").json()["user"]
        client.headers["X-H2G-CSRF"] = current["csrf"]
        return client.cookies.get(COOKIE)

    with TestClient(app) as client:
        assert client.get(auth+"me").json()["setup"]
        assert client.post(auth+"login",json={}).status_code == 403
        assert client.get("/api/settings").status_code == 401
        assert client.get("/graphite/metrics/find").status_code == 401
        client.headers["X-H2G-Graphite"] = test_settings.graphite_token
        assert client.get("/graphite/metrics/find").status_code == 200
        assert client.get("/api/scripts").status_code == 401
        assert client.post("/api/copy/reset").status_code == 401
        client.portal.call(local_admin, app.state.db, "Root", password)
        client.headers["X-H2G-Request"] = "1"
        root = login("ROOT")
        csrf = client.headers.pop("X-H2G-CSRF")
        assert client.post("/api/copy/reset").status_code == 403
        client.headers["X-H2G-CSRF"] = csrf
        assert password not in client.post(users,json={"password":password}).text
        ids = {}
        for role in ["viewer","analyst","engineer"]:
            data = {"login":role,"role":role,"password":password}
            result = client.post(users,json=data)
            ids[role] = result.json()["user_id"]
            assert client.post(users,json=data).status_code == 409
        listing = client.get(users)
        assert password not in listing.text and "password_hash" not in listing.text
        change = {"role":"viewer","enabled":False,"revision":1}
        assert client.put(users+"/1",json=change).status_code == 400
        client.cookies.clear()
        sessions = {}
        for role in ids:
            sessions[role] = login(role)
            for path in ["settings","status","v2/users","v2/system","v2/audit"]:
                assert client.get("/api/"+path).status_code == 403
            for method,path in [("PUT","settings"),("POST","sources"),("POST","test"),
                                ("POST","copy/start"),("POST","copy/stop"),("POST","copy/reset"),
                                ("POST","v2/users"),("PUT","v2/users/1")]:
                assert client.request(method,"/api/"+path,json={}).status_code == 403
            if role == "viewer":
                for method, route in ANALYSIS | ENGINEERING:
                    path = route.format(key=1,asset=1,uid="x",tag_id=1,job_id=1,script_id=1)
                    assert client.request(method,path).status_code == 403, (method,path)
            else:
                assert client.get("/api/scripts").status_code == 200
                assert client.get("/api/tags").status_code == 200
                expected = 403 if role == "analyst" else 200
                assert client.post("/api/scripts",json={"name":"A","code":"stat(1)"}).status_code == expected
            client.cookies.clear()
        client.cookies.set(COOKIE,root,path="/api")
        client.headers["X-H2G-CSRF"] = csrf
        assert client.put(users+"/"+str(ids["engineer"]),json=change).is_success
        assert client.put(users+"/"+str(ids["analyst"]),json={**change,"enabled":True}).is_success
        assert password not in client.get("/api/v2/audit").text
        assert client.post(auth+"logout").is_success
        for token in (root,sessions["engineer"],sessions["analyst"]):
            client.cookies.clear()
            client.cookies.set(COOKIE,token,path="/api")
            assert client.get("/api/scripts").status_code == 401
        client.cookies.clear()
        login("viewer")
        assert client.post(auth+"password",json={"current":password,"password":password+"!"}).is_success
        assert client.get(auth+"me").json()["user"] is None
        for _ in range(6):
            assert client.post(auth+"login",json={"login":"viewer","password":password}).status_code == 401
        assert client.post(auth+"login",json={"login":"viewer","password":password}).status_code == 429


def test_reader_permissions(test_settings):
    app = create_app(test_settings)

    async def verify():
        async with app.state.db.acquire() as conn:
            for table in ("asset_link","asset_link_version","asset_link_current","user_account","audit_log","diagram_draft","app_setting","script","tag","tag_value"):
                for privilege in ("SELECT","UPDATE","INSERT","DELETE","TRUNCATE"):
                    allowed = await conn.fetchval(
                        "SELECT has_table_privilege('h2g_test_reader', $1::text, $2::text)",table,privilege)
                    assert allowed == (table in ("tag","tag_value") and privilege=="SELECT")
    with admin_client(app) as client:
        client.portal.call(verify)


def test_public_files_exclude_local_attachments(tmp_path):
    from app.main import WebFiles

    help_dir = tmp_path / "help"
    (help_dir / "img").mkdir(parents=True)
    (help_dir / "img" / "A.png").write_bytes(b"A")
    (help_dir / "scripts.html").write_text("A")
    web = WebFiles(directory=tmp_path)
    assert web.lookup_path("help/scripts.html")[1]
    assert web.lookup_path("help/img/A.png")[1] is None

    fonts = tmp_path / "vendor" / "fonts"
    fonts.mkdir(parents=True)
    for name in ("fonts.css", "LICENSE.txt", "golos-text-cyrillic-wght-normal.woff2",
                 "local.woff2", "local.txt", "local.js"):
        (fonts/name).write_bytes(b"A")
        assert bool(web.lookup_path("vendor/fonts/"+name)[1]) == (not name.startswith("local."))
