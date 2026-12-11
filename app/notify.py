import secrets
from datetime import timedelta

import httpx

from . import bark
from .bark import clean_bark_url
from .cabinet import load_states, short, state
from .db import database, now, save_setting, setting, stamp
from .stock import pretty

CHANNELS = ("bark", "pushover")
NAMES = {"bark": "Bark", "pushover": "Pushover"}


def settings(db):
    cfg = dict(bark_enabled="0", bark_key="", bark_key_origin="", bark_base_url="",
               pushover_enabled="0", pushover_token="", pushover_user="", private="1", send_at="08:00")
    keys = ",".join("?" for _ in cfg)
    cfg.update(db.execute(f"SELECT key,value FROM config WHERE key IN ({keys})", tuple(cfg)))
    cfg["bark_base_url"] = cfg["bark_base_url"] or bark.default_url()
    if cfg["bark_key"]:
        try:
            trusted = cfg["bark_key_origin"] == bark.origin(cfg["bark_base_url"])
        except ValueError:
            trusted = False
        if not trusted:
            cfg["bark_key"] = ""
    return cfg


def save_bark_settings(db, form):
    previous = setting(db, "bark_base_url")
    override = clean_bark_url(form["bark_base_url"]) if "bark_base_url" in form else previous
    key = short(form.get("bark_key"), "Bark 设备密钥", 512)
    if key or (setting(db, "bark_key") and (override != previous or form.get("bark_enabled"))):
        destination = bark.origin(override or bark.default_url())
        if not key and setting(db, "bark_key_origin") != destination:
            raise ValueError("Bark 服务的协议、主机或端口已更改，请重新输入该服务的设备密钥。")
        if key:
            save_setting(db, "bark_key", key)
            save_setting(db, "bark_key_origin", destination)
    save_setting(db, "bark_base_url", override)


def send(channel, cfg, title, message):
    try:
        if channel == "bark":
            base = cfg["bark_base_url"].rstrip("/")
            if not cfg["bark_key"]:
                return False, "请为当前 Bark 服务地址填写设备密钥"
            r = httpx.post(base + "/push", json={"device_key": cfg["bark_key"], "title": title,
                           "body": message, "group": "药有数"}, timeout=12)
            ok = r.is_success and r.json().get("code") == 200
        else:
            if not cfg["pushover_token"] or not cfg["pushover_user"]:
                return False, "尚未配置用户密钥或应用令牌"
            r = httpx.post("https://api.pushover.net/1/messages.json",
                           data={"token": cfg["pushover_token"], "user": cfg["pushover_user"],
                                 "title": title, "message": message}, timeout=12)
            ok = r.is_success and r.json().get("status") == 1
        return (True, "服务已接收") if ok else (False, f"服务未接受请求（HTTP {r.status_code}），请检查密钥和配额")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
        return False, "连接超时、地址不可用或服务响应异常"


def log(db, med, channel, at, ok, detail):
    db.execute("INSERT INTO deliveries(medicine,channel,at,ok,detail) VALUES (?,?,?,?,?)",
               (med, channel, stamp(at), int(ok), detail))


def needs_update(previous, level, at, send_at):
    sent = previous["sent"] if previous else 0
    if sent > level:
        return True  # Rearm a tier even before today's sending window opens.
    if sent == level or at.strftime("%H:%M") < send_at:
        return False
    instant = stamp(at)
    return not previous or not ((previous["retry"] and previous["retry"] > instant)
                                or (previous["claim"] and previous["expires"] > instant))


def claim_job(med, channel, at):
    with database(True) as db:
        cfg = settings(db)
        if cfg[channel + "_enabled"] != "1":
            return
        m = state(db, med, at)
        s = db.execute("SELECT * FROM notify_state WHERE medicine=? AND channel=?", (med, channel)).fetchone()
        if not needs_update(s, m["level"], at, cfg["send_at"]):
            return
        if s and s["sent"] > m["level"]:
            db.execute("UPDATE notify_state SET sent=?,failures=0,retry=NULL WHERE medicine=? AND channel=?",
                       (m["level"], med, channel))
            return
        if not s:
            db.execute("INSERT INTO notify_state(medicine,channel) VALUES (?,?)", (med, channel))
        token = secrets.token_hex(16)
        db.execute("UPDATE notify_state SET claim=?,expires=? WHERE medicine=? AND channel=?",
                   (token, stamp(at + timedelta(minutes=5)), med, channel))
        title = "药有数 · " + ("优先补药" if m["level"] == 2 else "补药提醒")
        if cfg["private"] == "1":
            message = "药箱有库存需要补充，请打开网页查看。"
        else:
            message = f'{m["name"]} {m["strength"]}，预计余量 {pretty(m["qty"])} {m["unit"]}。'
            if m["due"]:
                due = m["due"]
                message += f"预计 {due:%m} 月 {due:%d} 日 {due:%H:%M} 缺药。"
        return token, cfg, m["level"], s["failures"] if s else 0, title, message


def tick(stop=None):
    scan_at = now()
    with database(True) as db:
        save_setting(db, "worker_seen", stamp(scan_at))
    with database() as db:
        cfg = settings(db)
        channels = [channel for channel in CHANNELS if cfg[channel + "_enabled"] == "1"]
        if not channels:
            return
        previous = {(s["medicine"], s["channel"]): s for s in db.execute("SELECT * FROM notify_state")}
        levels = [(m["id"], m["level"]) for m in load_states(db, scan_at)]
    for med, initial_level in levels:
        for channel in channels:
            if stop is not None and stop.is_set():
                return
            if not needs_update(previous.get((med, channel)), initial_level, scan_at, cfg["send_at"]):
                continue
            # The snapshot only selects candidates. Recheck under the write lock before sending.
            job = claim_job(med, channel, now())
            if not job:
                continue
            token, current, level, failures, title, message = job
            ok, detail = send(channel, current, title, message)
            with database(True) as db:
                at = now()
                active = state(db, med, at)["level"]
                db.execute("""UPDATE notify_state SET claim=NULL, expires=NULL,
                           sent=CASE WHEN ? THEN ? ELSE sent END, failures=?,retry=?
                           WHERE medicine=? AND channel=? AND claim=?""",
                           (int(ok), min(level, active), 0 if ok else failures + 1,
                            None if ok else stamp(at + timedelta(minutes=min(360, 2 ** min(9, failures + 1)))),
                            med, channel, token))
                log(db, med, channel, at, ok, detail)
