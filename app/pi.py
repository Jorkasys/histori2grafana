"""Источники FactoryTalk Historian SE через установленные в Windows PI OLE DB провайдеры."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .historian import BAD, GOOD, HistorianError, Point, Tag, _float, split_masks

PROVIDERS = {"pi": "PIOLEDB", "pi_af": "PIOLEDBENT"}
BRIDGE = Path(__file__).with_name("pi_oledb.ps1")
ROW_LIMIT = 100_000
_ALIAS = re.compile(r"[\w][\w .-]{0,99}")
_NUMERIC = re.compile(r"(?:u?int(?:16|32|64)?|single|double|float(?:16|32|64)?|decimal|s?byte)")


def af_attributes(text: str) -> dict[str, tuple[str, str, str]]:
    r"""alias = \Area\Element|Attribute, относительно выбранного каталога AF."""
    result = {}
    aliases = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, path = line.partition("=")
        name, path = name.strip(), path.strip()
        element, delimiter, attribute = path.partition("|")
        parent, slash, leaf = element.rpartition("\\")
        if (not sep or not _ALIAS.fullmatch(name) or not delimiter or "|" in attribute
                or not element.startswith("\\") or "\\\\" in element or not slash
                or not leaf.strip() or not attribute.strip() or len(path) > 1024):
            raise HistorianError('Атрибут AF задаётся строкой «Сигнал = \\Группа\\Объект|Значение A»')
        if name.casefold() in aliases:
            raise HistorianError(f"Повторяется имя атрибута AF «{name}»")
        result[name] = (parent + "\\", leaf, attribute)
        aliases.add(name.casefold())
    if not 1 <= len(result) <= 500:
        raise HistorianError("Укажите от 1 до 500 атрибутов AF, по одному на строку")
    return result


def _literal(value: str, *, unicode: bool = False) -> str:
    return ("N" if unicode else "") + "'" + value.replace("'", "''") + "'"


def _date(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _mask(pattern: str) -> re.Pattern:
    expression = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.compile(expression, re.IGNORECASE | re.DOTALL)


def _datatype(value: str) -> str | None:
    kind = str(value).strip().lower().removeprefix("system.")
    if _NUMERIC.fullmatch(kind):
        return "float64"
    if kind in ("boolean", "bool"):
        return "bool"
    if kind in ("string", "digital", "enumeration", "afenumerationvalue", "enumerationvalue"):
        return "string"
    return None


def _powershell(provider: str) -> Path:
    if sys.platform != "win32":
        raise HistorianError("PI OLE DB нужен установленный провайдер в Windows-комплекте")
    import winreg

    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    for view, folder in ((winreg.KEY_WOW64_64KEY, "System32"), (winreg.KEY_WOW64_32KEY, "SysWOW64")):
        exe = root / folder / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if not exe.is_file():
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, provider + r"\CLSID", 0,
                                winreg.KEY_READ | view):
                return exe
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise HistorianError(f"Не удалось проверить регистрацию провайдера {provider}: {exc}") from exc
    raise HistorianError(f"Провайдер {provider} не зарегистрирован на компьютере приложения. "
                         "Сверьте провайдер из UDL и установите соответствующий PI OLE DB")


class TooManyRows(HistorianError):
    pass


class OleDb:
    """Одно соединение в отдельном процессе. Повторные запросы используют ту же сессию."""

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None

    async def open(self, provider: str, server: str, catalog: str) -> None:
        exe = _powershell(provider)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                str(exe), "-NoLogo", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "RemoteSigned", "-File", str(BRIDGE),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, NotImplementedError) as exc:
            raise HistorianError(f"Не удалось запустить Windows PowerShell для PI OLE DB: {exc}") from exc
        try:
            await self._request({"provider": provider, "server": server, "catalog": catalog}, 20)
        except (HistorianError, asyncio.CancelledError):
            await self.close()
            raise

    async def query(self, sql: str) -> list[list]:
        return (await self._request({"sql": sql, "limit": ROW_LIMIT}, 40))["rows"]

    async def _request(self, request: dict, timeout: int) -> dict:
        proc = self.proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None
        try:
            async with asyncio.timeout(timeout):
                proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                line = await proc.stdout.readline()
            response = json.loads(line.decode("utf-8-sig"))
        except TimeoutError:
            raise HistorianError(f"PI OLE DB не ответил за {timeout} с") from None
        except (OSError, ValueError):
            raise HistorianError("Нет ответа от PI OLE DB. Проверьте, разрешён ли запуск "
                                 "локального app/pi_oledb.ps1 политикой Windows PowerShell") from None
        if response.get("overflow"):
            raise TooManyRows(f"PI OLE DB: в запросе больше {ROW_LIMIT} строк")
        if "error" in response:
            raise HistorianError(f"PI OLE DB: {response['error']}")
        return response

    async def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=1)
        except (TimeoutError, BrokenPipeError, ConnectionResetError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.communicate()


class PIHistorian:
    def __init__(self, config: dict, *, connection=None) -> None:
        self.config = config
        self.driver = config["kind"]
        self.provider = PROVIDERS[self.driver]
        self.enterprise = self.driver == "pi_af"
        self.conn = connection if connection is not None else OleDb()
        self.attributes = af_attributes(config.get("pi_attributes", "")) if self.enterprise else {}
        self.include = split_masks(config.get("include")) if not self.enterprise else []
        self.exclude = split_masks(config.get("exclude")) if not self.enterprise else []
        self.catalog = config.get("database", "") if self.enterprise else ""
        if self.enterprise and (not self.catalog or any(c in self.catalog for c in "[]\x00\r\n")):
            raise HistorianError("Укажите допустимое имя каталога PI AF")
        self._attributes_by_id: dict[str, list[str]] = {}
        self._digitals: set[str] = set()

    async def open(self) -> None:
        if not self.config["server"]:
            raise HistorianError("Укажите сервер PI AF" if self.enterprise else "Укажите сервер PI Data Archive")
        await self.conn.open(self.provider, self.config["server"], self.catalog)

    async def close(self) -> None:
        await self.conn.close()

    async def server_info(self) -> list[str]:
        details = [f"Провайдер {self.provider}, учетная запись Windows процесса приложения"]
        if self.enterprise:
            details.append(f"Каталог PI AF: {self.catalog}")
        return details

    async def list_tags(self) -> list[Tag]:
        if self.enterprise:
            return await self._af_tags()
        include, exclude = list(map(_mask, self.include)), list(map(_mask, self.exclude))
        where = []
        for mask in self.include:
            if "*" not in mask and "?" not in mask:
                where.append(f"tag = {_literal(mask)}")
            else:
                # Окончательно проверяем маску в Python: _ и % в имени тега могут быть литералами.
                like = mask.replace("*", "%").replace("?", "_")
                where.append(f"tag LIKE {_literal(like)}")
        sql = "SELECT tag, descriptor, engunits, pointtypex FROM pipoint..pipoint2"
        if where:
            sql += " WHERE " + " OR ".join(where)
        rows = await self.conn.query(sql)
        tags = []
        self._digitals.clear()
        for name, description, unit, kind in rows:
            if ((include and not any(p.fullmatch(name) for p in include))
                    or any(p.fullmatch(name) for p in exclude)):
                continue
            datatype = _datatype(kind)
            if datatype is not None and (datatype != "string" or self.config.get("strings", True)):
                tags.append(Tag(name, description, unit, datatype))
                if str(kind).lower() == "digital":
                    self._digitals.add(name)
        return tags

    async def _af_tags(self) -> list[Tag]:
        elements = {}
        for alias, (parent, element, attr) in self.attributes.items():
            elements.setdefault((parent, element), []).append((alias, attr))
        tags = []
        ids = {}
        catalog = f"[{self.catalog}]"
        for (parent, element), fields in elements.items():
            path, name = (_literal(value, unicode=True) for value in (parent, element))
            names = ", ".join(_literal(attr, unicode=True) for _, attr in fields)
            rows = await self.conn.query(f"""
                SELECT a.Name, a.ID, a.Description, a.ValueType, u.Name
                FROM {catalog}.Asset.ElementHierarchy e
                INNER JOIN {catalog}.Asset.ElementAttribute a ON a.ElementID = e.ElementID
                LEFT OUTER JOIN [System].UnitOfMeasure.UOM u ON u.ID = a.DefaultUOMID
                WHERE e.Path = {path} AND e.Name = {name} AND a.ParentID IS NULL
                    AND a.Name IN ({names})
                OPTION (FORCE ORDER)
            """)
            for alias, attr in fields:
                matches = [r for r in rows if r[0].casefold() == attr.casefold()]
                if len(matches) != 1:
                    raise HistorianError(f"Атрибут {parent}{element}|{attr} не найден или неоднозначен "
                                         f"в каталоге «{self.catalog}»")
                _, external_id, description, kind, unit = matches[0]
                datatype = _datatype(kind)
                if datatype is None:
                    raise HistorianError(f"Не поддерживается тип {kind!r} атрибута «{alias}»")
                if datatype != "string" or self.config.get("strings", True):
                    tags.append(Tag(alias, description, unit, datatype))
                    try:
                        ids[alias] = str(UUID(str(external_id)))
                    except ValueError as exc:
                        raise HistorianError(f"PI AF вернул неверный идентификатор «{alias}»") from exc
        by_id = {}
        for name, external_id in ids.items():
            by_id.setdefault(external_id, []).append(name)
        self._attributes_by_id = by_id
        return tags

    async def read(self, tags: list[Tag], start: datetime, end: datetime) -> list[Point]:
        if not tags or start >= end:
            return []
        # У Classic значения digital нужно декодировать отдельно от чисел.
        digital = [t for t in tags if t.name in self._digitals]
        other = [t for t in tags if t.name not in self._digitals]
        return (await self._read(other, start, end)) + (await self._read(digital, start, end, digital=True))

    async def _read(self, tags, start, end, *, digital=False) -> list[Point]:
        if not tags:
            return []
        types = {t.name.casefold(): t for t in tags}
        lo, hi = (_literal(_date(t), unicode=self.enterprise) for t in (start, end))
        if self.enterprise:
            groups = {}
            for tag in tags:
                path, element, attr = self.attributes[tag.name]
                groups.setdefault((path, element), []).append(attr)
            filters = []
            for (path, element), attrs in groups.items():
                path, element = (_literal(x, unicode=True) for x in (path, element))
                fields = ", ".join(_literal(a, unicode=True) for a in dict.fromkeys(attrs))
                filters.append(f"(e.Path = {path} AND e.Name = {element} AND a.Name IN ({fields}))")
            catalog = f"[{self.catalog}]"
            sql = (f"SELECT r.ElementAttributeID, r.Time, r.Value, r.IsGood, r.Questionable "
                   f"FROM {catalog}.Asset.ElementHierarchy e "
                   f"INNER JOIN {catalog}.Asset.ElementAttribute a ON a.ElementID = e.ElementID "
                   f"INNER JOIN {catalog}.Data.Archive r ON r.ElementAttributeID = a.ID "
                   f"WHERE ({' OR '.join(filters)}) AND a.ParentID IS NULL "
                   f"AND r.Time > {lo} AND r.Time <= {hi} OPTION (FORCE ORDER)")
        else:
            names = ", ".join(_literal(t.name) for t in tags)
            value = "CASE WHEN status = 0 THEN DIGSTRING(CAST(value AS Int32)) ELSE NULL END" if digital else "value"
            sql = (f"SELECT tag, time, {value}, status, questionable FROM piarchive..picomp2 "
                   f"WHERE tag IN ({names}) AND time > {lo} AND time <= {hi}")
        try:
            rows = await self.conn.query(sql)
        except TooManyRows:
            if len(tags) > 1:
                mid = len(tags) // 2
                return (await self._read(tags[:mid], start, end, digital=digital)
                        + await self._read(tags[mid:], start, end, digital=digital))
            middle = start + (end - start) / 2
            if (end - start).total_seconds() <= 2:
                raise
            return (await self._read(tags, start, middle, digital=digital)
                    + await self._read(tags, middle, end, digital=digital))
        points = []
        for key, stamp, value, status, questionable in rows:
            if self.enterprise:
                names = self._attributes_by_id.get(str(key).lower())
                if names is None:
                    raise HistorianError("Список атрибутов AF изменился. Следующий опрос обновит его")
                good = status is True
            else:
                names = [str(key)]
                good = status == 0
            try:
                moment = datetime.fromisoformat(stamp)
                if moment.tzinfo is None:
                    raise ValueError("без часового пояса")
                moment = moment.astimezone(timezone.utc)
            except (TypeError, ValueError) as exc:
                raise HistorianError(f"PI OLE DB вернул неверную метку времени: {stamp!r}") from exc
            if not start < moment <= end:
                continue
            for name in names:
                tag = types.get(name.casefold())
                if tag is None:
                    continue
                valid = good and not questionable and value is not None
                text = str(value) if valid and tag.datatype == "string" else None
                number = _float(value) if valid and tag.datatype != "string" else None
                points.append(Point(tag.name, moment, number, text,
                                    GOOD if number is not None or text is not None else BAD))
        return points
