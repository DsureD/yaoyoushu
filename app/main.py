import calendar
import hashlib
import hmac
import os
import re
import secrets
from contextlib import suppress
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

if __name__ == "__main__" and not __package__:
    # Direct script execution needs the project directory for package-relative imports.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "app"

from . import cabinet as cab
from . import notify, sessions
from .config import ENV_FILE
from .db import PHOTOS, ZONE, database, init, now, save_setting, session_key, setting, stamp
from .photos import LIMIT, stage_photo
from .stock import DAY, HORIZON, midnight, pretty, units
from .worker import reminder_lifespan

ROOT = Path(__file__).parent
PASSWORD = os.getenv("APP_PASSWORD", "")
if len(PASSWORD) < 12:
    raise RuntimeError(f"APP_PASSWORD 至少需要 12 个字符。请检查进程环境变量或配置文件 {ENV_FILE}。")
init()
# Direct execution also runs reminders. The ASGI services use their dedicated worker.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=reminder_lifespan if __name__ == "__main__" else None)
views = Jinja2Templates(directory=str(ROOT / "templates"))
views.env.filters["qty"] = pretty
views.env.globals.update(nonce=lambda: secrets.token_hex(20), zone=ZONE)
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


def render(req, template, status=200, **context):
    at = context.pop("at", None) or now()
    req.session.setdefault("csrf", secrets.token_hex(24))
    return views.TemplateResponse(request=req, name=template + ".html", status_code=status, context={
        "at": at, "today": at.date(), "weekday": "一二三四五六日"[at.weekday()], "csrf": req.session["csrf"],
        "view": "", **context})


def go(path):
    return RedirectResponse(path, status_code=303)


@app.middleware("http")
async def gate(req, call_next):
    path = req.url.path
    is_static = path.startswith("/static/")
    if not is_static and req.session.get("signed") and not await run_in_threadpool(sessions.active, req.session.get("sid")):
        req.session.clear()
    if not is_static and path != "/login" and not req.session.get("signed"):
        response = go("/login")
    else:
        response = await call_next(req)
    response.headers["Cache-Control"] = "no-cache" if is_static else "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' blob:; "
        "style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'")
    return response


class UploadLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        maximum = LIMIT + 128 * 1024
        received = 0

        async def limited():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > maximum:
                raise HTTPException(413, "表单过大，请使用 6 MB 以内的照片。")
            return message

        await self.app(scope, limited, send)


app.add_middleware(UploadLimit)
app.add_middleware(SessionMiddleware, secret_key=session_key(), session_cookie="cabinet_session",
                   max_age=sessions.MAX_AGE, same_site="lax", https_only=os.getenv("COOKIE_SECURE") == "1")


async def form_data(req: Request):
    form = await req.form(max_fields=180, max_files=1)
    try:
        # A fresh login form sets this session secret before submitting credentials.
        expected, actual = req.session.get("csrf", ""), form.get("csrf", "")
        if not expected or not isinstance(actual, str) or not secrets.compare_digest(expected.encode(), actual.encode()):
            raise HTTPException(403, "页面已过期，请刷新后重试。")
        yield form
    finally:
        await form.close()


@app.exception_handler(ValueError)
async def invalid(req, exc):
    return render(req, "error", 400, error=str(exc))


@app.exception_handler(KeyError)
async def missing(req, exc):
    return render(req, "error", 404, error=exc.args[0])


@app.exception_handler(HTTPException)
async def bad_request(req, exc):
    return render(req, "error", exc.status_code, error=exc.detail)


def once(db, f, at):
    token = f.get("action", "")
    if not re.fullmatch(r"[0-9a-f]{40}", token):
        raise ValueError("请重新打开表单后提交。")
    db.execute("DELETE FROM actions WHERE at<?", (stamp(at - timedelta(days=31)),))
    return db.execute("INSERT OR IGNORE INTO actions VALUES (?,?)", (token, stamp(at))).rowcount == 1


@app.get("/login")
def login(req: Request):
    return go("/") if req.session.get("signed") else render(req, "login")


@app.post("/login")
def sign_in(req: Request, f=Depends(form_data)):
    at = now()
    ip = req.client.host if req.client else "local"
    with database(True) as db:
        db.execute("DELETE FROM login_fail WHERE since<?", (stamp(at - timedelta(minutes=10)),))
        failed = db.execute("SELECT count FROM login_fail WHERE ip=?", (ip,)).fetchone()
        if failed and failed[0] >= 12:
            return render(req, "login", 429, error="尝试次数较多，请在 10 分钟后重试。")
        if not hmac.compare_digest(hashlib.sha256(str(f.get("password", "")).encode()).digest(),
                                   hashlib.sha256(PASSWORD.encode()).digest()):
            db.execute("INSERT INTO login_fail VALUES (?,1,?) ON CONFLICT(ip) DO UPDATE SET count=count+1",
                       (ip, stamp(at)))
            return render(req, "login", 401, error="密码不正确，请重新输入。")
        db.execute("DELETE FROM login_fail WHERE ip=?", (ip,))
        sessions.revoke(db, req.session.get("sid"))
        sid = sessions.issue(db)
    req.session.clear()
    req.session.update(signed=True, sid=sid, csrf=secrets.token_hex(24))
    return go("/")


@app.post("/logout")
def logout(req: Request, f=Depends(form_data)):
    with database(True) as db:
        sessions.revoke(db, req.session.get("sid"))
    req.session.clear()
    return go("/login")


@app.get("/")
def home(req: Request, group: str = "all", q: str = ""):
    at = now()
    with database() as db:
        active = cab.medicines(db, at)
        items = cab.medicines(db, at, archived=True) if group == "archived" else active
    low = [m for m in active if not m["paused"] and (m["level"] or m["qty"] == 0)]
    if group == "low":
        items = low
    if group == "paused":
        items = [m for m in active if m["paused"]]
    query = q.strip().lower()
    matches = {m["id"] for m in items if query in (m["name"] + " " + m["strength"]).lower()}
    recent_due = min((m["due"] for m in active if m["due"] and not m["paused"]), default=None)
    return render(req, "home", at=at, view="home", items=items, total=len(active), low=len(low),
                  recent_due=recent_due, group=group, q=q, matches=matches)


@app.get("/medicines/new")
def new(req: Request):
    return render(req, "editor", view="home", m=None)


@app.get("/medicines/{med}/edit")
def edit(req: Request, med: int):
    with database() as db:
        m = cab.state(db, med, now())
    return render(req, "editor", view="home", m=m)


def persist_med(f, med=None):
    name = cab.short(f.get("name"), "药名", 100, True)
    strength = cab.short(f.get("strength"), "规格", 100)
    unit = cab.short(f.get("unit"), "单位", 12, True)
    note = cab.short(f.get("note"), "备注", 1500)
    rule, warning, urgent = cab.rule_values(f)
    new_photo, old_photo = None, None
    staged = stage_photo(f.get("photo"))
    try:
        with database(True) as db:
            at = now()
            if not once(db, f, at):
                return go(f"/medicines/{med}" if med else "/")
            if med is None:
                slots, first = cab.raw_plan(f, at, opening=True)
                if not slots and rule == "days":
                    raise ValueError("按需用药请选择按余量提醒。")
                qty = units(f.get("balance"), whole=True)
                med = db.execute("""INSERT INTO medicine(name,strength,unit,note,rule,warning,urgent)
                                 VALUES (?,?,?,?,?,?,?)""", (name,strength,unit,note,rule,warning,urgent)).lastrowid
                cab.add_plan(db, med, at, slots, first)
                cab.entry(db, med, at, "初始库存", qty, qty)
            else:
                m = cab.state(db, med, at)
                if unit != m["unit"]:
                    raise ValueError("已有库存记录的药物须保留原单位。")
                if m["manual"] and rule == "days":
                    raise ValueError("按需用药请选择按余量提醒。")
                db.execute("""UPDATE medicine SET name=?,strength=?,note=?,rule=?,warning=?,urgent=? WHERE id=?""",
                           (name,strength,note,rule,warning,urgent,med))
                if (m["rule"],m["warning"],m["urgent"]) != (rule,warning,urgent):
                    db.execute("DELETE FROM notify_state WHERE medicine=?", (med,))
                old_photo = m["photo"]
            if staged:
                destination = staged.with_suffix(".jpg")
                staged.replace(destination)
                new_photo = destination.name
            if new_photo or f.get("remove_photo"):
                db.execute("UPDATE medicine SET photo=? WHERE id=?", (new_photo or "",med))
            else:
                old_photo = None
    except BaseException:
        if new_photo:
            (PHOTOS / new_photo).unlink(missing_ok=True)
        raise
    finally:
        if staged:
            with suppress(FileNotFoundError):
                staged.unlink()
    if old_photo:
        (PHOTOS / old_photo).unlink(missing_ok=True)
    return go(f"/medicines/{med}?ok=saved")


@app.post("/medicines")
def create(f=Depends(form_data)):
    return persist_med(f)


@app.post("/medicines/{med}/edit")
def update(med: int, f=Depends(form_data)):
    return persist_med(f, med)


@app.get("/photos/{name}")
def photo(name: str):
    if not re.fullmatch(r"[0-9a-f]{32}\.jpg", name) or not (PHOTOS / name).is_file():
        raise HTTPException(404, "照片不存在。")
    return FileResponse(PHOTOS / name, media_type="image/jpeg")


@app.get("/medicines/{med}")
def detail(req: Request, med: int):
    at = now()
    with database() as db:
        m = cab.state(db, med, at)
        history = list(db.execute("SELECT * FROM ledger WHERE medicine=? ORDER BY at DESC,id DESC LIMIT 60",(med,)))
        plans = list(reversed(m["plan"].plans))
        pauses = list(reversed(sorted(m["plan"].pauses)))
        skipped = sorted(((d,c) for _,d,c in m["plan"].skips), reverse=True)
    upcoming = cab.visit_slots(m, at)
    today_slots = cab.visit_slots(m, midnight(at.date()), days=1)
    # An already counted/stocked balance is an absolute anchor for earlier doses.
    selectable = sorted({d:q for d,q in today_slots + upcoming if stamp(d) > m["anchor"]}.items())
    return render(req, "detail", at=at, view="home", m=m, history=history, plans=plans,
                  pauses=pauses, skipped=skipped, selectable=selectable[:84], horizon=HORIZON)


@app.post("/medicines/{med}/stock")
def stock(med: int, f=Depends(form_data)):
    with database(True) as db:
        at = now()
        m = cab.state(db, med, at)
        if not once(db, f, at):
            return go(f"/medicines/{med}")
        if m["archived"]:
            raise ValueError("请先恢复已归档的药物。")
        op, qty = f.get("op"), m["qty"]
        memo = cab.short(f.get("memo"), "记录备注", 300)
        if op == "refill":
            amount = units(f.get("amount"), positive=True)
            boxes = str(f.get("packs", "1"))
            if not re.fullmatch(r"[1-9][0-9]{0,4}", boxes):
                raise ValueError("包装数应为 1 至 99999 的整数。")
            delta = amount * int(boxes)
            cab.entry(db, med, at, "补药入库", delta, qty + delta, memo)
        elif op == "count":
            actual = units(f.get("amount"))
            cab.entry(db, med, at, "实物盘点", actual - qty, actual, memo)
        elif op == "use" and m["manual"] and not m["paused"]:
            used = units(f.get("amount"), positive=True)
            if used > qty:
                raise ValueError("本次用量超过预计库存，请先核对余量。")
            cab.entry(db, med, at, "按需使用", -used, qty - used, memo)
        else:
            raise ValueError("当前模式不支持该库存操作。")
        cab.repair_alerts(db, med, at)
    return go(f"/medicines/{med}?ok=stock")


@app.post("/medicines/{med}/schedule")
def change_plan(med: int, f=Depends(form_data)):
    with database(True) as db:
        at = now()
        m = cab.state(db, med, at)
        if not once(db, f, at):
            return go(f"/medicines/{med}")
        op = f.get("op")
        if m["archived"] and op != "restore":
            raise ValueError("请先恢复已归档的药物。")
        if op == "plan":
            slots, _ = cab.raw_plan(f, at)
            d = cab.day_input(f.get("start"))
            if d < at.date():
                raise ValueError("新计划须从今天或之后的日期生效。")
            if not slots and m["rule"] == "days":
                raise ValueError("切换按需模式前，请先在编辑资料中将提醒依据改为余量。")
            cab.add_plan(db, med, max(at, midnight(d)), slots)
        elif op == "cancel":
            future = db.execute("SELECT id FROM plans WHERE medicine=? AND id=? AND start>?",
                                (med, f.get("plan"), stamp(at))).fetchone()
            if not future:
                raise ValueError("计划已生效或已取消，请刷新后查看。")
            db.execute("DELETE FROM skips WHERE plan=?", (future["id"],))
            db.execute("DELETE FROM plans WHERE id=?", (future["id"],))
        elif op == "skip":
            try:
                t = datetime.fromisoformat(str(f.get("instant")))
            except ValueError:
                raise ValueError("请选择要跳过的时段。")
            if t.tzinfo or t.date() < at.date() or t.date() >= at.date()+7*DAY or stamp(t) <= m["anchor"]:
                raise ValueError("此时段已超出可调整范围，请通过盘点校正库存。")
            p = m["plan"].plan(t)
            if not p or not any(c == t.time() for c,_ in m["plan"].slots(t)):
                raise ValueError("这个时段已取消或计划已变更。")
            db.execute("INSERT INTO skips VALUES (?,?,?)",(p["id"],t.date().isoformat(),t.strftime("%H:%M")))
        elif op == "pause":
            if m["paused"]:
                raise ValueError("药物已暂停。")
            stop = midnight(cab.day_input(f["through"]) + DAY) if f.get("through") else HORIZON
            if stop <= at:
                raise ValueError("暂停结束日期须为今天或之后。")
            db.execute("INSERT INTO pauses(medicine,start,stop) VALUES (?,?,?)",(med,stamp(at),stamp(stop)))
        elif op == "resume":
            db.execute("UPDATE pauses SET stop=? WHERE medicine=? AND start<=? AND stop>?",
                       (stamp(at),med,stamp(at),stamp(at)))
        elif op == "archive":
            # End any existing pause, then freeze consumption throughout the archive interval.
            db.execute("UPDATE pauses SET stop=? WHERE medicine=? AND start<=? AND stop>?",
                       (stamp(at),med,stamp(at),stamp(at)))
            db.execute("INSERT INTO pauses(medicine,start,stop) VALUES (?,?,?)",(med,stamp(at),stamp(HORIZON)))
            db.execute("UPDATE medicine SET archived=1 WHERE id=?",(med,))
        elif op == "restore" and m["archived"]:
            db.execute("UPDATE pauses SET stop=? WHERE medicine=? AND stop=?",(stamp(at),med,stamp(HORIZON)))
            db.execute("UPDATE medicine SET archived=0 WHERE id=?",(med,))
        else:
            raise ValueError("未知的计划操作。")
        cab.repair_alerts(db, med, at)
    return go(f"/medicines/{med}?ok=plan")


@app.get("/calendar")
def calendar_view(req: Request, month: str = ""):
    at = now()
    first = cab.day_input(month + "-01") if month else at.date().replace(day=1)
    next_month = (first.replace(day=28)+4*DAY).replace(day=1)
    prev_month = (first-DAY).replace(day=1)
    agenda_start = first if month else at.date()
    agenda_end = next_month if month else at.date() + 30 * DAY
    window_start, window_end = min(first, agenda_start), max(next_month, agenda_end)
    events = {}

    def add(d, title, kind, m):
        if window_start <= d < window_end:
            events.setdefault(d, []).append({"title":title, "kind":kind, "name":m["name"], "id":m["id"]})

    with database() as db:
        cfg = notify.settings(db)
        enabled = [c for c in notify.CHANNELS if cfg[c + "_enabled"] == "1"]
        sent = {(r["medicine"], r["channel"]): r["sent"] for r in db.execute(
            "SELECT medicine,channel,sent FROM notify_state")}
        for m in cab.medicines(db, at):
            if m["due"]:
                add(m["due"].date(), "预计缺药 " + m["due"].strftime("%H:%M"), "due", m)
            sent_level = min((sent.get((m["id"], c), 0) for c in enabled), default=0)
            for d,title in cab.reminder_dates(m, at, sent_level):
                add(d,title,"remind",m)
        for r in db.execute("""SELECT DISTINCT m.id,m.name,substr(d.at,1,10) AS sent_day
                            FROM deliveries d JOIN medicine m ON m.id=d.medicine
                            WHERE d.ok=1 AND d.at>=? AND d.at<?""",
                            (stamp(midnight(window_start)), stamp(midnight(window_end)))):
            add(date.fromisoformat(r["sent_day"]), "已发送提醒", "remind", r)
        for r in db.execute("""SELECT m.id,m.name,l.at,l.delta,m.unit FROM ledger l
                            JOIN medicine m ON m.id=l.medicine WHERE l.kind='补药入库' AND l.at>=? AND l.at<?
                            ORDER BY l.at""",(stamp(midnight(window_start)),stamp(midnight(window_end)))):
            add(date.fromisoformat(r["at"][:10]),"补药 +" + pretty(r["delta"]) + r["unit"],"refill",r)
    return render(req, "calendar", at=at, view="calendar", first=first, prev_month=prev_month,
                  next_month=next_month, weeks=calendar.Calendar(0).monthdatescalendar(first.year,first.month),
                  events=events, rolling=not month, agenda_start=agenda_start, agenda_last=agenda_end-DAY,
                  agenda=sorted((d,ev) for d,ev in events.items() if agenda_start <= d < agenda_end))


@app.get("/settings")
def preferences(req: Request):
    with database() as db:
        cfg = notify.settings(db)
        bark_override = setting(db, "bark_base_url")
        logs = list(db.execute("""SELECT d.*,m.name FROM deliveries d LEFT JOIN medicine m ON m.id=d.medicine
                              ORDER BY d.id DESC LIMIT 20"""))
        seen = setting(db, "worker_seen")
    return render(req, "settings", view="settings", cfg=cfg, bark_override=bark_override, logs=logs, seen=seen,
                  online=bool(seen and now()-datetime.fromisoformat(seen)<timedelta(minutes=5)))


@app.post("/settings")
def save_preferences(f=Depends(form_data)):
    send_at = cab.clock(f.get("send_at")).strftime("%H:%M")
    with database(True) as db:
        if not once(db, f, now()):
            return go("/settings")
        notify.save_bark_settings(db, f)
        cfg = notify.settings(db)
        for key in ("pushover_user","pushover_token"):
            if f.get(key):
                cfg[key] = cab.short(f[key], "推送密钥", 512, True)
                save_setting(db,key,cfg[key])
        for channel in notify.CHANNELS:
            enabled = "1" if f.get(channel+"_enabled") else "0"
            keys = ["bark_key"] if channel=="bark" else ["pushover_user","pushover_token"]
            if enabled=="1" and not all(cfg[k] for k in keys):
                raise ValueError("请填写 " + notify.NAMES[channel] + " 的密钥后启用。")
            save_setting(db,channel+"_enabled",enabled)
        save_setting(db,"private","1" if f.get("private") else "0")
        save_setting(db,"send_at",send_at)
    return go("/settings?ok=saved")


@app.post("/settings/test/{channel}")
def test_channel(channel: str, f=Depends(form_data)):
    if channel not in notify.CHANNELS:
        raise HTTPException(404, "通道不存在。")
    with database(True) as db:
        if not once(db,f,now()):
            return go("/settings")
        cfg = notify.settings(db)
    ok, msg = notify.send(channel,cfg,"药有数 · 测试通知","手机推送测试，请在设置页查看发送记录。")
    with database(True) as db:
        notify.log(db,None,channel,now(),ok,msg)
    return go("/settings?ok=" + ("test" if ok else "failed"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.getenv("APP_BIND") or "127.0.0.1", port=int(os.getenv("APP_PORT") or 8011))
