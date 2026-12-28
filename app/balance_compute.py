"""Общий снимок сигналов, итог и интервалы для расследования."""

import asyncio
import bisect
import math

from . import quality
from .material_balance import SIGN, Signal, component_result, used_tags


def combined_uncertainty(definition, components):
    if any(row["uncertainty"] is None for row in components):
        return None, "Не у всех составляющих задана неопределённость"
    n = len(components)
    correlations = {(min(r.a, r.b), max(r.a, r.b)): r.coefficient for r in definition.correlations}
    lower = []
    terms = [row["uncertainty"] ** 2 for row in components]
    for i, a in enumerate(definition.components):
        row = []
        for j, b in enumerate(definition.components[:i]):
            pair = tuple(sorted((a.tag_id, b.tag_id)))
            if a.uncertainty_group and a.uncertainty_group == b.uncertainty_group and pair not in correlations:
                return None, "Для связанных составляющих задайте коэффициент корреляции"
            k = correlations.get(pair, 0)
            terms.append(2 * k * SIGN[a.role] * SIGN[b.role] *
                         components[i]["uncertainty"] * components[j]["uncertainty"])
            remaining = k - math.fsum(row[p] * lower[j][p] for p in range(j))
            pivot = lower[j][j]
            if pivot == 0 and abs(remaining) > 1e-10:
                return None, "Матрица корреляций несовместима"
            row.append(remaining / pivot if pivot else 0)
        diagonal = 1 - math.fsum(v*v for v in row)
        if diagonal < -1e-10:
            return None, "Матрица корреляций несовместима"
        lower.append(row + [math.sqrt(max(0, diagonal))])
    return math.sqrt(max(0, math.fsum(terms))), None


def sum_known(values):
    return math.fsum(values) if all(value is not None for value in values) else None


def sustained_deviation(trail, total):
    trend = [point["residual"] for point in trail[-3:]] + [total]
    return len(trend) == 4 and all(v is not None and v * total > 0 for v in trend) and all(
        abs(b) > abs(a) for a, b in zip(trend, trend[1:]))


def score(body, material, observations, start, end):
    signals = {key: Signal(data) for key, data in observations.items()}
    bins = max(1, min(240, math.ceil((end-start)/60)))
    grid = [start+(end-start)*i/bins for i in range(bins)] + [end]
    results = [component_result(c, material, signals, grid) for c in body.components]
    components = [item[0] for item in results]
    totals = {role: sum_known([row["value"] for row in components if row["role"] == role]) for role in SIGN}
    residual = sum_known([SIGN[role] * v if v is not None else None for role, v in totals.items()])
    availability = [s.data["synced_until"] for s in signals.values()]
    available = min(availability) if all(t is not None for t in availability) else None
    coverage = min(1.0, quality.common_seconds([r[1] for r in results])/(end-start))
    spread, warning = combined_uncertainty(body, components)
    warnings = [f"{row['name']} — {reason}" for row in components for reason in row["warnings"]]
    if warning:
        warnings.append(warning)
    trail = []
    anomalies = []
    validity = [[b for _, b, _ in intervals] for _, intervals, _ in results]
    for i, t in enumerate(grid):
        fraction = i/bins
        cumulative = {}
        for role in SIGN:
            values = [trace[i]-row["bias"]*fraction if trace[i] is not None else None
                      for row, _, trace in results if row["role"] == role]
            cumulative[role] = sum_known(values)
        total = sum_known([SIGN[k]*v if v is not None else None for k, v in cumulative.items()])
        rate = None
        if trail and total is not None and trail[-1]["residual"] is not None:
            rate = (total-trail[-1]["residual"])*3600/(t-trail[-1]["time"])
        point = {"time": t, **cumulative, "residual": total, "rate": rate}
        if trail:
            prev = trail[-1]
            alert = None
            active_issues = []
            for (row, intervals, _), ends in zip(results, validity):
                j = bisect.bisect_right(ends, prev["time"])
                while j < len(intervals) and intervals[j][0] < t:
                    if intervals[j][2] != "GOOD":
                        active_issues.append(row["name"])
                        break
                    j += 1
            point["issues"] = active_issues
            if active_issues:
                alert = "QUALITY" if available is not None and t <= available else "UNSYNCED"
            elif prev.get("issues"):
                alert = "RECOVERY"
            elif (body.threshold and total is not None and prev["residual"] is not None
                  and abs(prev["residual"]) >= body.threshold > abs(total)):
                alert = "RETURN"
            elif body.rate_threshold and rate is not None and abs(rate) >= body.rate_threshold:
                alert = "CHANGE"
            elif body.threshold and total is not None and abs(total) >= body.threshold:
                alert = "DRIFT" if sustained_deviation(trail, total) else "DEVIATION"
            if alert:
                seconds = t-prev["time"]
                delta = total-prev["residual"] if total is not None and prev["residual"] is not None else None
                if (anomalies and anomalies[-1]["state"] == alert and
                        anomalies[-1]["end"] == prev["time"] and anomalies[-1]["components"] == active_issues):
                    anomalies[-1]["end"] = t
                    anomalies[-1]["duration"] += seconds
                    anomalies[-1]["residual"] = total
                    if delta is not None:
                        anomalies[-1]["change"] = (anomalies[-1]["change"] or 0) + delta
                else:
                    anomalies.append({"start": prev["time"], "end": t, "state": alert,
                                      "duration": seconds, "residual": total, "change": delta,
                                      "components": active_issues})
        trail.append(point)
    return {
        **{"stock_change" if key == "stock" else key: v for key, v in totals.items()},
        "residual": residual,
        "relative": 100 * residual / totals["inlet"] if residual is not None and totals["inlet"] else None,
        "coverage": coverage, "partial_scope": body.partial_scope,
        "quality": "INCOMPLETE" if residual is None else "PARTIAL" if body.partial_scope else "GOOD",
        "unit": material.unit, "available_until": available, "warnings": warnings,
        "uncertainty": spread, "components": components, "trace": trail, "anomalies": anomalies,
    }


async def evaluate(db, body, material, start, end):
    if not start < end or (end-start).total_seconds() > 90000:
        raise ValueError("Для баланса выберите одну смену длительностью до 25 часов")
    ids = used_tags(body, material)
    if len(ids) > 40:
        raise ValueError("Для одного баланса допустимо до 40 исходных тегов")
    async with db.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        calendar_date = await conn.fetchval("""
            SELECT ($2::timestamptz AT TIME ZONE zone - (day_start-time '00:00'))::date
            FROM calendar WHERE calendar_id=$1
        """, body.calendar_id, start)
        if calendar_date is None or calendar_date < material.effective:
            raise ValueError("Свойства материала ещё не действовали в этой смене")
        data = {}
        count = 0
        for key in sorted(ids):
            row = await quality.inspect_tag(db, key, start, end, connection=conn)
            count += len(row["samples"])
            if count > 300_000:
                raise ValueError("За период слишком много записей. Сократите окно или число составляющих")
            data[key] = row
    try:
        result = await asyncio.to_thread(score, body, material, data, start.timestamp(), end.timestamp())
        # Не сохраняем бесконечности как показания или промежуточные итоги.
        if any(isinstance(v, float) and not math.isfinite(v) for row in
               [result, *result["components"], *result["anomalies"], *result["trace"]] for v in row.values()):
            raise ValueError("Числа выходят за допустимый диапазон. Проверьте единицы и коэффициенты")
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("Числа выходят за допустимый диапазон. Проверьте единицы и коэффициенты") from exc
    return {**result, "start": start.isoformat(), "end": end.isoformat(),
            "material_effective": material.effective.isoformat()}
