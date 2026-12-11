"""Quantities are hundredths of a unit. All instants use the cabinet's local civil time."""
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

DAY = timedelta(days=1)
TICK = datetime.resolution
HORIZON = datetime(9999, 12, 30)


def units(raw, *, positive=False, whole=False):
    try:
        n = Decimal(str(raw).strip())
        precision = Decimal("1") if whole else Decimal("0.01")
        if not n.is_finite() or n < 0 or n > 99999999 or n != n.quantize(precision):
            raise ValueError
        if positive and n == 0:
            raise ValueError
        return int(n * 100)
    except (ValueError, InvalidOperation):
        if whole:
            raise ValueError("添加药物时，实际剩余数量须为 0 至 99999999 的整数。")
        raise ValueError("数量须在允许范围内，最多两位小数；每次用量和入库量必须大于零。")


def pretty(n):
    return format(Decimal(n) / 100, "f")


def midnight(day):
    return datetime.combine(day, time.min)


class Schedule:
    def __init__(self, plans, pauses=(), skips=()):
        self.plans = sorted(plans, key=lambda p: p["start"])
        self.starts = [p["start"] for p in self.plans]
        self.pauses = list(pauses)
        self.skips = set(skips)

    def plan(self, instant):
        i = bisect_right(self.starts, instant) - 1
        return self.plans[i] if i >= 0 else None

    def paused(self, instant):
        return any(start <= instant < stop for start, stop in self.pauses)

    def slots(self, instant):
        p = self.plan(instant)
        if not p or self.paused(instant):
            return []
        slots = p["slots"]
        if instant.date() == p["start"].date() and p.get("first") is not None:
            slots = p["first"]
        return [(clock, qty) for clock, qty in slots
                if (p["id"], instant.date(), clock) not in self.skips]

    def blocks(self, start, end):
        """Yield consecutive days with identical timed doses, clipped to [start, end)."""
        if start >= end:
            return
        cuts = {start, end}
        bounds = list(self.starts)
        bounds.extend(t for pair in self.pauses for t in pair)
        bounds.extend(midnight(p["start"].date() + DAY) for p in self.plans if p.get("first") is not None)
        for _, d, _ in self.skips:
            bounds.extend((midnight(d), midnight(d + DAY)))
        cuts.update(t for t in bounds if start < t < end)
        cuts = sorted(cuts)
        for lo, hi in zip(cuts, cuts[1:]):
            slots = self.slots(lo)
            if not slots:
                continue
            last = (hi - TICK).date()
            day = lo.date()
            if day == last:
                selected = [(c, q) for c, q in slots if lo <= datetime.combine(day, c) < hi]
                if selected:
                    yield day, 1, selected
                continue
            first_slots = [(c, q) for c, q in slots if c >= lo.time()]
            if first_slots:
                yield day, 1, first_slots
            middle = (last - day).days - 1
            if middle:
                yield day + DAY, middle, slots
            last_slots = [(c, q) for c, q in slots if datetime.combine(last, c) < hi]
            if last_slots:
                yield last, 1, last_slots

    def balance(self, quantity, anchor, at):
        for _, days, slots in self.blocks(anchor + TICK, at + TICK):
            quantity -= days * sum(q for _, q in slots)
            if quantity <= 0:
                return 0
        return quantity

    def shortage(self, quantity, at):
        """First future scheduled dose that cannot be covered in full."""
        for day, days, slots in self.blocks(at + TICK, HORIZON):
            total = sum(q for _, q in slots)
            if quantity >= days * total:
                quantity -= days * total
                continue
            whole, remaining = divmod(quantity, total)
            day += DAY * whole
            for clock, qty in slots:
                if remaining < qty:
                    return datetime.combine(day, clock)
                remaining -= qty
        return None

    def covered_days(self, at, shortage):
        """Count distinct dates whose remaining doses are fully covered before shortage."""
        if shortage is None:
            return None
        count = 0
        last_day = None
        for first, days, _ in self.blocks(at + TICK, midnight(shortage.date())):
            count += days
            # An intraday plan change or pause can split one date across two blocks.
            if first == last_day:
                count -= 1
            last_day = first + DAY * (days - 1)
        return count
