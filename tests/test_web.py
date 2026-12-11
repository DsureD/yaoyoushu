"""HTTP checks for the deployed runtime. All writes go to an isolated temporary directory."""
import io
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch


class FirstForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name") in ("csrf","action"):
            self.values.setdefault(a["name"], a.get("value"))


def fields(response):
    response.raise_for_status()
    parser = FirstForm()
    parser.feed(response.text)
    assert "csrf" in parser.values and "action" in parser.values
    return parser.values


def check_http():
    from fastapi.testclient import TestClient
    from PIL import Image
    from app import main

    at = datetime(2026,12,11,7)
    with patch.object(main,"now",return_value=at), TestClient(main.app) as client:
        assert client.get("/", follow_redirects=False).status_code == 303
        token = fields(client.get("/login"))
        assert client.post("/login",data={"password":"bad","csrf":"wrong"}).status_code == 403
        home = client.post("/login",data={**token,"password":os.environ["APP_PASSWORD"]})
        assert home.status_code == 200 and "药箱还没有药物" in home.text
        f = fields(client.get("/medicines/new"))
        invalid = client.post("/medicines", data={**f, "name":"示例药物", "unit":"片",
            "balance":"0.1", "rule":"quantity", "warning":"3", "mode":"manual"})
        assert invalid.status_code == 400 and "整数" in invalid.text
        picture = io.BytesIO()
        Image.new("RGB",(8,8),"green").save(picture,format="PNG")
        create_fields = {**f,"name":"示例药物","strength":"5 mg","unit":"片",
            "balance":"13","rule":"days","warning":"7","urgent":"2","mode":"daily",
            "slot_time":["08:00","20:00"],"first_time":["08:00","20:00"],"slot_qty":["1","1"]}
        upload = {"photo":("box.png",picture.getvalue(),"image/png")}
        prepare = main.stage_photo
        def stage_without_lock(file):
            con = sqlite3.connect(main.PHOTOS.parent / "cabinet.sqlite3", timeout=0)
            try:
                con.execute("BEGIN IMMEDIATE")
            finally:
                con.close()
            return prepare(file)
        with patch.object(main, "stage_photo", stage_without_lock):
            med = client.post("/medicines",data=create_fields,files=upload)
        assert med.status_code == 200 and "12 月 17 日 20:00" in med.text, med.text
        photo = re.search(r'/photos/[a-f0-9]{32}\.jpg',med.text).group()
        assert client.get(photo).headers["content-type"] == "image/jpeg"
        url = med.url.path
        existing = set(main.PHOTOS.iterdir())
        retry = client.post("/medicines",data=create_fields,files=upload)
        assert retry.status_code == 200 and set(main.PHOTOS.iterdir()) == existing
        edit_fields = {**fields(med),"name":"示例药物","unit":"片","rule":"days","warning":"7","urgent":"2"}
        # Interrupt the update after the new photo has been published but before commit.
        with main.database(True) as db:
            db.execute("""CREATE TRIGGER test_abort_photo BEFORE UPDATE OF photo ON medicine
                          BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        try:
            client.post(url+"/edit",data=edit_fields,files=upload)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("expected interrupted photo update")
        with main.database(True) as db:
            db.execute("DROP TRIGGER test_abort_photo")
        assert set(main.PHOTOS.iterdir()) == existing and client.get(photo).status_code == 200
        replacement = client.post(url+"/edit",data=edit_fields,files=upload)
        assert replacement.status_code == 200 and client.get(photo).status_code == 404
        photo = re.search(r'/photos/[a-f0-9]{32}\.jpg',replacement.text).group()
        assert set(main.PHOTOS.iterdir()) == {main.PHOTOS / photo.split("/")[-1]}
        f = {**fields(replacement),"op":"refill","packs":"2","amount":"14"}
        first = client.post(url+"/stock",data=f)
        again = client.post(url+"/stock",data=f)
        assert "操作后 41 片" in first.text and "操作后 41 片" in again.text
        assert "操作后 69 片" not in again.text
        cal = client.get("/calendar")
        assert cal.status_code == 200 and "补药 +28片" in cal.text
        count = client.post(url+"/stock",data={**fields(again),"op":"count","amount":"2.5"})
        assert "12 月 12 日 08:00" in count.text
        skip = client.post(url+"/schedule",data={**fields(count),"op":"skip","instant":"2026-12-11T08:00:00"})
        assert "12 月 12 日 20:00" in skip.text
        paused = client.post(url+"/schedule",data={**fields(skip),"op":"pause","through":"2026-12-13"})
        assert "已暂停" in paused.text and "12 月 15 日 08:00" in paused.text
        restored = client.post(url+"/schedule",data={**fields(paused),"op":"resume"})
        assert "12 月 12 日 20:00" in restored.text
        bad = client.post(url+"/stock",data={**fields(restored),"op":"count","amount":"-1"})
        assert bad.status_code == 400
        edit = client.get(url+"/edit")
        assert edit.status_code == 200 and "示例药物" in edit.text
        settings = client.post("/settings",data={**fields(client.get("/settings")),"bark_key":"device-test-123",
            "bark_base_url":"https://custom.example/bark/", "bark_enabled":"on","private":"on","send_at":"08:00"})
        assert settings.status_code == 200 and "device-test-123" not in settings.text
        assert 'value="https://custom.example/bark"' in settings.text
        rejected = client.post("/settings",data={**fields(settings),"bark_base_url":"https://new.example",
            "bark_enabled":"on","private":"on","send_at":"07:00"})
        assert rejected.status_code == 400 and "重新输入" in rejected.text
        settings = client.get("/settings")
        assert 'value="https://custom.example/bark"' in settings.text and 'value="08:00"' in settings.text
        with patch("app.notify.send",return_value=(True,"服务已接收")) as send:
            tested = client.post("/settings/test/bark",data=fields(settings))
            assert "服务已接收" in tested.text and send.call_count == 1
            assert send.call_args[0][1]["bark_base_url"] == "https://custom.example/bark"
        archive = client.post(url+"/schedule",data={**fields(tested),"op":"archive"})
        assert archive.status_code == 200 and "已归档" in archive.text
        assert "示例药物" in client.get("/?group=archived").text
        with main.database() as db:
            assert db.execute("SELECT count(*) FROM login_sessions").fetchone()[0] == 1
        # A second view of the same login signs out; the first still holds its original cookie.
        with TestClient(main.app) as same_login:
            same_login.cookies.update(client.cookies)
            signed_out = same_login.post("/logout",data=fields(archive))
            assert signed_out.url.path == "/login"
        assert client.get(photo,follow_redirects=False).status_code == 303
        with main.database() as db:
            assert db.execute("SELECT count(*) FROM login_sessions").fetchone()[0] == 0
        login = client.post("/login",data={**fields(client.get("/login")),"password":os.environ["APP_PASSWORD"]})
        assert login.url.path == "/"
        with main.database(True) as db:
            db.execute("UPDATE login_sessions SET expires=0")
        assert client.get(photo, follow_redirects=False).status_code == 303
        assert client.get("/login").status_code == 200


class WebTest(unittest.TestCase):
    def test_isolated_http_workflow(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "APP_PASSWORD":"test-only-cabinet-password", "COOKIE_SECURE":"0",
                   "APP_TIMEZONE":"Asia/Shanghai", "DATA_DIR":directory}
            subprocess.run([sys.executable,"-B","-m","tests.test_web","--isolated"], check=True,
                           cwd=Path(__file__).resolve().parents[1], env=env, timeout=90)


if __name__ == "__main__":
    if sys.argv[1:] == ["--isolated"]:
        check_http()
    else:
        unittest.main()
