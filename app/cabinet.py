import json
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from .db import stamp
from .stock import DAY, HORIZON, Schedule, midnight, pretty, units


def short(raw, label, limit, required=False):
    s = str(raw or "").strip()
    if len(s) > limit or (required and not s):
        raise ValueError(f"请检查{label}，长度上限为 {limit} 个字符。")
    return s


def clock(raw):
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", str(raw)):
        raise ValueError("时间格式应为 HH:MM。")
    try:
        return time.fromisoformat(raw)
    except ValueError:
        raise ValueError("请选择有效的时刻。")


def day_input(raw):
    try:
        d = date.fromisoformat(str(raw))
        if not 2000 <= d.year <= 2200:
            raise ValueError
        return d
    except ValueError:
        raise ValueError("请选择 2000 至 2200 年间的有效日期。")


def raw_plan(form, at, opening=False):
    mode = form.get("mode")
    if mode == "manual":
        return [], None
    if mode != "daily":
        raise ValueError("请选择用量模式。")
    clocks, amounts = form.getlist("slot_time"), form.getlist("slot_qty")
    today_clocks = form.getlist("first_time")
    if not 1 <= len(clocks) <= 12 or len(clocks) != len(amounts):
        raise ValueError("每天可设置 1 至 12 个用药时段。")
    if opening and len(today_clocks) != len(clocks):
        raise ValueError("请确认今天每个时段的剩余用量。")
    regular, first = [], []
    for i, (c, q) in enumerate(zip(clocks, amounts)):
        t, qty = clock(c), units(q, positive=True)
        regular.append((t.strftime("%H:%M"), qty))
        if opening and today_clocks[i]:
            t = clock(today_clocks[i])
            if t <= at.time():
                raise ValueError("今天剩余的预计时间须晚于当前药箱时间；已经用过的时段请选择「今天已用」。")
            first.append((t.strftime("%H:%M"), qty))
    for values in (regular, first):
        if len({c for c, _ in values}) != len(values):
            raise ValueError("两个时段的时间相同，请合并该时段的用量。")
    return sorted(regular), sorted(first) if opening else None


def rule_values(form):
    rule = form.get("rule")
    if rule not in ("days", "quantity"):
        raise ValueError("请选择提醒依据。")

    def threshold(raw):
        if rule == "quantity":
            return units(raw)
        if not re.fullmatch(r"[0-9]{1,3}", str(raw or "")):
            raise ValueError("提前天数须为 0 至 999 的整数。")
        return int(raw)

    warning = threshold(form.get("warning"))
    raw = form.get("urgent", "")
    urgent = threshold(raw) if raw else None
    if urgent is not None and urgent >= warning:
        raise ValueError("紧急提醒阈值须小于首次提醒阈值，也可以留空。")
    return rule, warning, urgent


def add_plan(db, med, start, slots, first=None):
    db.execute("""INSERT INTO plans(medicine,start,slots,first) VALUES (?,?,?,?)
              ON CONFLICT(medicine,start) DO UPDATE SET slots=excluded.slots,first=excluded.first""",
               (med, stamp(start), json.dumps(slots), json.dumps(first) if first is not None else None))


def load_states(db, at, *, med=None, archived=False):
    # Both a single medicine and a whole inventory use the same four indexed queries.
    column, value = ("archived", int(archived)) if med is None else ("id", med)
    scope = f"SELECT id FROM medicine WHERE {column}=?"
    rows = db.execute(f"""
        SELECT m.*, a.at AS anchor, a.balance,
               (SELECT at FROM ledger WHERE medicine=m.id AND kind IN ('初始库存','实物盘点')
                ORDER BY at DESC,id DESC LIMIT 1) AS last_count
        FROM medicine m JOIN ledger a ON a.id=(
            SELECT id FROM ledger WHERE medicine=m.id ORDER BY at DESC,id DESC LIMIT 1)
        WHERE m.{column}=?""", (value,)).fetchall()
    if not rows:
        return []

    def decode(raw):
        return [(clock(c), q) for c, q in json.loads(raw)]

    plans, pauses, skips = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in db.execute(f"SELECT * FROM plans WHERE medicine IN ({scope})", (value,)):
        plans[r["medicine"]].append({"id": r["id"], "start": datetime.fromisoformat(r["start"]),
                                     "slots": decode(r["slots"]), "first": decode(r["first"]) if r["first"] else None})
    for key, start, stop in db.execute(f"SELECT medicine,start,stop FROM pauses WHERE medicine IN ({scope})", (value,)):
        pauses[key].append((datetime.fromisoformat(start), datetime.fromisoformat(stop)))
    for key, plan, day, slot in db.execute(f"""SELECT medicine,plan,day,clock FROM plans
            JOIN skips ON skips.plan=plans.id WHERE medicine IN ({scope})""", (value,)):
        skips[key].append((plan, date.fromisoformat(day), clock(slot)))

    items = []
    for row in rows:
        key = row["id"]
        items.append(project(dict(row), Schedule(plans[key], pauses[key], skips[key]), at))
    return items


def state(db, med, at):
    items = load_states(db, at, med=med if isinstance(med, int) else med["id"])
    if not items:
        raise KeyError("找不到这项药物。")
    return items[0]


def project(m, plan, at):
    qty = plan.balance(m.pop("balance"), datetime.fromisoformat(m["anchor"]), at)
    due = plan.shortage(qty, at)
    days_until_shortage = (due.date() - at.date()).days if due else None
    indicator = days_until_shortage if m["rule"] == "days" else qty
    level = 0
    if indicator is not None and not m["archived"]:
        if m["urgent"] is not None and indicator <= m["urgent"]:
            level = 2
        elif indicator <= m["warning"]:
            level = 1
    current = plan.plan(at)
    slots = current["slots"] if current else []
    paused = plan.paused(at)
    if m["archived"]:
        level, badge = 0, "已归档"
    elif paused:
        level, badge = 0, "已暂停"
    elif qty == 0:
        badge = "库存已空"
    else:
        badge = ["库存充足", "待补药", "优先补药"][level] if indicator is not None else "按需记录"
    m.update(qty=qty, due=due, days=plan.covered_days(at, due), level=level, badge=badge, paused=paused, plan=plan, slots=slots,
             last_count=m["last_count"][:10], manual=not slots, daily=sum(q for _, q in slots))
    return m


def medicines(db, at, archived=False):
    items = load_states(db, at, archived=archived)
    return sorted(items, key=lambda m: (m["paused"], m["qty"] > 0, -m["level"],
                                       m["due"].date() if m["due"] else date.max, m["name"]))


def entry(db, med, at, kind, delta, balance, note=""):
    if balance > 9999999900:
        raise ValueError("库存超过数量上限，请核对包装数和每包数量。")
    db.execute("INSERT INTO ledger(medicine,at,kind,delta,balance,note) VALUES (?,?,?,?,?,?)",
               (med, stamp(at), kind, delta, balance, note))


def visit_slots(m, at, days=7):
    end = midnight(at.date() + DAY * days)
    result = []
    for day, count, slots in m["plan"].blocks(at, end):
        for i in range(count):
            for c, qty in slots:
                instant = datetime.combine(day + DAY*i, c)
                result.append((instant, qty))
    return result


def reminder_dates(m, at, sent_level=0):
    if m["paused"] or m["archived"]:
        return []
    result = []
    for index, threshold in enumerate([m["warning"], m["urgent"]]):
        if threshold is None or index + 1 <= sent_level or index + 1 < m['level']:
            continue
        if m["rule"] == "days":
            when = m["due"].date() - timedelta(days=threshold) if m["due"] else None
        elif m["qty"] <= threshold:
            when = at.date()
        else:
            crossing = m["plan"].shortage(m["qty"] - threshold - 1, at)
            when = crossing.date() if crossing else None
        if when:
            result.append((max(when, at.date()), ["补药提醒", "紧急提醒"][index]))
    return result


def repair_alerts(db, med, at):
    level = state(db, med, at)["level"]
    db.execute("""UPDATE notify_state SET sent=min(sent,?),
               retry=NULL, failures=0 WHERE medicine=?""", (level, med))
