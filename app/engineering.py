"""Вычисления над рядами без доступа к БД и выполнению произвольного кода."""

import bisect
import math
import statistics
from collections import deque
from itertools import groupby

HELP = [
    ("shift_samples", 'shift_samples("имя")', "Архивные записи от начала включительно до конца исключительно."),
    ("aggregate_shift", 'aggregate_shift(x, "mean", calendar="A")',
     "Значение за каждую смену. Для непрерывного ряда mean и integral, для событий sum, mean, count. "
     "Неполная смена по умолчанию пропускается. partial=True разрешает часть окна."),
    ("median", "median(x)", "Медиана значений."),
    ("mad", "mad(x)", "Медиана абсолютных отклонений от медианы."),
    ("variance", "variance(x)", "Выборочная дисперсия по записям."),
    ("percentile", "percentile(x, p)", "Процентиль от 0 до 100."),
    ("time_mean", "time_mean(x)", "Среднее по времени с данными."),
    ("moving_integral", 'moving_integral(x, "15m", per="1h")', "Интеграл за полное окно перед каждой точкой."),
    ("counter_delta", 'counter_delta(x, mode="strict")', "Приращение. Режимы strict, zero, wrap с modulus, correction."),
    ("reset_count", 'reset_count(x, mode="strict")', "Число подтверждённых сбросов или переполнений. Правила как у counter_delta."),
    ("rising_count", "rising_count(x)", "Количество переходов из нуля в ненулевое значение."),
    ("falling_count", "falling_count(x)", "Количество переходов в ноль."),
    ("debounce", 'debounce(x, "5s")', "Подтверждение состояния после заданной выдержки."),
    ("time_since", 'time_since(x, "s")', "Время с последнего включения или события до конца окна."),
    ("cycle_time", 'cycle_time(x, "s")', "Время между соседними включениями или событиями без разрыва."),
]
for key, label in [("mean", "Среднее"), ("sum", "Сумма"), ("std", "Выборочное стандартное отклонение"),
                   ("min", "Минимум"), ("max", "Максимум")]:
    HELP.append(("rolling_" + key, f'rolling_{key}(x, "5m")', label + " по записям в скользящем окне."))
for key, label in [("longest", "Максимальная"), ("shortest", "Минимальная"), ("average", "Средняя")]:
    HELP.append((key + "_duration", f'{key}_duration(x, "min")', label + " длительность активного состояния."))


def rolling(s, width, how, check):
    """Однопроходное окно (t-width, t]. Пропуск начинает новое окно."""
    values = []
    queue = deque()
    start = n = 0
    mean = m2 = total = 0.0
    for i, (t, v) in enumerate(zip(s.t, s.v)):
        if not i % 1024:
            check()
        if v is None:
            queue.clear()
            start, n, mean, m2, total = i + 1, 0, 0., 0., 0.
            values.append(None)
            continue
        while start < i and s.t[start] <= t-width:
            old = s.v[start]
            if queue and queue[0] == start:
                queue.popleft()
            start += 1
            n -= 1
            if n:
                delta = old - mean
                mean -= delta / n
                m2 -= delta * (old - mean)
                total -= old
            else:
                total = mean = m2 = 0.
        n += 1
        total += v
        delta = v - mean
        mean += delta / n
        m2 += delta * (v - mean)
        if how in ("min", "max"):
            while queue and (s.v[queue[-1]] >= v if how == "min" else s.v[queue[-1]] <= v):
                queue.pop()
            queue.append(i)
            value = s.v[queue[0]]
        elif how == "std":
            value = math.sqrt(max(m2, 0) / (n-1)) if n > 1 else None
        else:
            value = total if how == "sum" else mean
        values.append(value)
    return s.derive(s.t, values, logical=False)


def transitions(s, end):
    prev = s.previous
    for t, v in zip(s.t, s.v):
        if t >= end:
            break
        if v is None:
            yield t, None
        elif s.events or prev is not None and bool(v) != bool(prev):
            yield t, 1 if s.events or v else -1
        prev = v


def runs(s):
    for state, group in groupby(s.segments(), lambda seg: None if seg[2] is None else bool(seg[2])):
        start, end, _ = next(group)
        for _, end, _ in group:
            pass
        yield start, end, state


class Engineering:
    """Методы вызываются только через разрешённые функции интерпретатора."""

    def continuous(self, x, name):
        s = self.series(x, name)
        if s.events:
            raise ValueError(f"{name} требует непрерывный ряд")
        return s

    def f_median(self, x):
        vals = self._values(x, "median")
        return statistics.median(vals) if vals else None

    def f_mad(self, x):
        vals = self._values(x, "mad")
        if vals:
            center = statistics.median(vals)
            return statistics.median(abs(v-center) for v in vals)
        return None

    def f_variance(self, x):
        vals = self._values(x, "variance")
        return statistics.variance(vals) if len(vals) > 1 else None

    def f_percentile(self, x, p):
        return self.f_quantile(x, self.number(p, "percentile", "процентиль") / 100)

    def f_time_mean(self, x):
        s = self.continuous(x, "time_mean")
        at = self._integrals(s)
        a, t = at(self.period[1])
        b, u = at(self.period[0])
        return (a-b)/(t-u) if t > u else None

    def _rolling(self, x, window, how):
        return rolling(self.series(x, "rolling_" + how), self.width(window), how, self.check_time)

    def f_rolling_mean(self, x, window):
        return self._rolling(x, window, "mean")

    def f_rolling_sum(self, x, window):
        return self._rolling(x, window, "sum")

    def f_rolling_min(self, x, window):
        return self._rolling(x, window, "min")

    def f_rolling_max(self, x, window):
        return self._rolling(x, window, "max")

    def f_rolling_std(self, x, window):
        return self._rolling(x, window, "std")

    def f_moving_integral(self, x, window, per="1h"):
        s = self.continuous(x, "moving_integral")
        w, k = self.width(window), self.width(per)
        at = self._integrals(s)
        values = []
        for t in s.t:
            a, d = at(t)
            b, e = at(t-w)
            values.append((a-b)/k if math.isclose(d-e, w, rel_tol=0, abs_tol=1e-6) and d > e else None)
        return s.derive(s.t, values, unit=None, logical=False)

    def _counter(self, x, mode, modulus, count):
        s = self.continuous(x, "counter_delta")
        if mode not in ("strict", "zero", "wrap", "correction"):
            raise ValueError("Укажите режим strict, zero, wrap или correction")
        if mode == "wrap":
            modulus = self.number(modulus, "counter_delta", "модуль")
            if not math.isfinite(modulus) or modulus <= 0:
                raise ValueError("Модуль должен быть положительным")
        if not s.t or s.t[0] > self.period[0] or s.end < self.period[1]:
            self.say("Счётчик • не покрыты границы периода")
            return None
        if s.boundary_missing:
            self.say("Счётчик • нет достоверного состояния перед началом периода")
            return None
        total = resets = 0
        prev = s.previous
        if prev is not None and mode == "wrap" and not 0 <= prev < modulus:
            self.say("Счётчик • начальное значение вне модуля")
            return None
        for t, v in zip(s.t, s.v):
            if t >= self.period[1]:
                break
            if v is None or mode == "wrap" and not 0 <= v < modulus:
                self.say("Счётчик • пропуск или значение вне модуля в " + self.when(t))
                return None
            if prev is not None:
                delta = v-prev
                if delta < 0:
                    if mode == "wrap":
                        resets += 1
                        delta += modulus
                    elif mode == "zero" and v == 0:
                        resets += 1
                        delta = 0
                    elif mode != "correction":
                        self.say("Счётчик • неоднозначное уменьшение в " + self.when(t))
                        return None
                total += delta
            prev = v
        return resets if count else total

    def f_counter_delta(self, x, mode="strict", modulus=None):
        return self._counter(x, mode, modulus, False)

    def f_reset_count(self, x, mode="strict", modulus=None):
        return self._counter(x, mode, modulus, True)

    def f_rising_count(self, x):
        return sum(d == 1 for _, d in transitions(self.continuous(x, "rising_count"), self.period[1]))

    def f_falling_count(self, x):
        return sum(d == -1 for _, d in transitions(self.continuous(x, "falling_count"), self.period[1]))

    def f_debounce(self, x, window):
        s = self.continuous(x, "debounce")
        width = self.width(window)
        times, values = [], []
        confirmed = None
        for a, b, state in runs(s):
            if state is None:
                confirmed = None
            times.append(a)
            values.append(confirmed)
            if state is not None and state != confirmed and a + width < b:
                times.append(a + width)
                confirmed = int(state)
                values.append(confirmed)
        return s.derive(times, values, logical=True, unit=None)

    def _duration(self, x, unit, fn):
        k = self.width("1" + str(unit))
        values = [(b-a)/k for a, b, state in runs(self.continuous(x, "duration")) if state]
        return fn(values) if values else None

    def f_longest_duration(self, x, unit="s"):
        return self._duration(x, unit, max)

    def f_shortest_duration(self, x, unit="s"):
        return self._duration(x, unit, min)

    def f_average_duration(self, x, unit="s"):
        return self._duration(x, unit, statistics.mean)

    def f_time_since(self, x, unit="s"):
        s = self.series(x, "time_since")
        k = self.width("1" + str(unit))
        prev = None
        for t, d in transitions(s, self.period[1]):
            if d != -1:
                prev = t if d else None
        return (self.period[1]-prev)/k if prev is not None and s.end >= self.period[1] else None

    def f_cycle_time(self, x, unit="s"):
        s = self.series(x, "cycle_time")
        k = self.width("1" + str(unit))
        prev = None
        times, values = [], []
        for t, d in transitions(s, self.period[1]):
            if d is None:
                prev = None
            elif d == 1:
                if prev is not None:
                    times.append(t)
                    values.append((t-prev)/k)
                prev = t
        return s.derive(times, values, events=True, logical=False, unit=unit)

    def f_aggregate_shift(self, x, how="mean", calendar=None, partial=False, per="1h"):
        s = self.series(x, "aggregate_shift")
        if type(partial) is not bool:
            raise ValueError("partial должен быть True или False")
        if how not in (("sum", "count", "mean") if s.events else ("mean", "time_mean", "integral")):
            raise ValueError("Для событий доступны sum, count, mean. Для сигнала mean, time_mean, integral")
        k = self.width(per)
        at = None if s.events else self._integrals(s)
        times, values = [], []
        skipped = 0
        for shift in self.data[("shifts", calendar)]:
            self.check_time()
            left, right = shift["starts_at"].timestamp(), shift["ends_at"].timestamp()
            a, b = max(left, self.period[0]), min(right, self.period[1])
            incomplete = a > left or b < right or b > s.end
            value = None
            if s.events:
                i, j = bisect.bisect_left(s.t, a), bisect.bisect_left(s.t, b)
                vals = [v for v in s.v[i:j] if v is not None]
                incomplete |= len(vals) != j-i
                incomplete |= s.verified_after >= a
                if vals:
                    value = len(vals) if how == "count" else math.fsum(vals)/(len(vals) if how == "mean" else 1)
            else:
                area0, dur0 = at(a)
                area1, dur1 = at(b)
                dt = dur1-dur0
                incomplete |= not math.isclose(dt, b-a, rel_tol=0, abs_tol=1e-6)
                if dt > 0:
                    value = (area1-area0)/(k if how == "integral" else dt)
            skipped += int(incomplete)
            times.append(a)
            values.append(value if partial or not incomplete else None)
        if skipped:
            self.say(f"Неполных смен — {skipped}. " + ("Показана доступная часть." if partial else "Итоги скрыты."))
        if not times:
            self.say("В этом периоде нет смен выбранного календаря.")
        return s.derive(times, values, events=True, logical=False,
                        unit=None if how in ("integral", "count") else s.unit)
