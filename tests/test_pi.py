from datetime import datetime, timedelta, timezone

import pytest
from conftest import admin_client

from app.historian import BAD, GOOD, HistorianError, make_historian, normalize
from app.main import create_app
from app.pi import PIHistorian, TooManyRows, af_attributes

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
T1 = T0 + timedelta(seconds=10)
GUID = 'a544fb0c-85bc-4c10-af79-3bdcc7681b34'


class QueryStub:
    def __init__(self, respond):
        self.respond = respond
        self.sql = []
        self.connection = None

    async def open(self, *args):
        self.connection = args

    async def query(self, sql):
        self.sql.append(sql)
        return self.respond(sql)

    async def close(self):
        pass


def test_source_config_preserves_existing_aveva_and_checks_af_aliases():
    assert normalize({})['kind'] == 'aveva'
    assert normalize({'kind': 'pi', 'password': 'other'})['password'] == ''
    assert af_attributes(r"Сигнал = \Группа\Объект|Значение A") == {
        'Сигнал': ('\\Группа\\', 'Объект', 'Значение A')}
    with pytest.raises(HistorianError, match='Повторяется'):
        af_attributes('a = \\Объект|Сигнал\nA = \\Объект|Сигнал2')


async def test_classic_copies_stored_points_and_keeps_bad_quality():
    def data(sql):
        if 'pipoint2' in sql:
            return [["Signal_A", 'Сигнал', 'ед.', 'Float32'], ["SignalXA", None, None, 'Float32'],
                    ["Signal_C", None, None, 'Digital']]
        if 'DIGSTRING' in sql:
            return [["Signal_C", T1.isoformat(), 'Ready', 0, False]]
        return [["SIGNAL_A", T0.isoformat(), 100, 0, False],
                ["SIGNAL_A", T1.isoformat(), 50, 0, False],
                ["SIGNAL_A", T1.isoformat(), 'No Data', -1, False],
                ["SIGNAL_A", T1.isoformat(), 33, 0, True]]

    stub = QueryStub(data)
    pi = PIHistorian(normalize({'kind': 'pi', 'server': 'archive', 'include': 'Signal_*'}),
                     connection=stub)
    await pi.open()
    tags = await pi.list_tags()
    assert stub.connection == ('PIOLEDB', 'archive', '')
    assert [(t.name, t.datatype) for t in tags] == [('Signal_A', 'float64'), ('Signal_C', 'string')]
    events = await pi.read(tags, T0, T1)
    assert [(p.name, p.value, p.text, p.quality) for p in events] == [
        ('Signal_A', 50, None, GOOD), ('Signal_A', None, None, BAD),
        ('Signal_A', None, None, BAD), ('Signal_C', None, 'Ready', GOOD)]


async def test_enterprise_reads_only_selected_af_attributes_and_uses_utc():
    def data(sql):
        if '.Data.Archive' in sql:
            return [[GUID, '2026-11-30T13:00:10+03:00', 50.5, True, False]]
        return [['Сигнал', GUID, 'Значение A', 'System.Double', 'ед.']]

    stub = QueryStub(data)
    pi = PIHistorian(normalize({'kind': 'pi_af', 'server': 'af', 'database': 'Группа 2',
                               'pi_attributes': r"Signal_A = \Группа\Объект О'Брайен|Сигнал"}),
                     connection=stub)
    await pi.open()
    tags = await pi.list_tags()
    points = await pi.read(tags, T0, T1)
    assert stub.connection == ('PIOLEDBENT', 'af', 'Группа 2')
    assert "N'Объект О''Брайен'" in stub.sql[0] and "N'Объект О''Брайен'" in stub.sql[1]
    assert '[Группа 2].Data.Archive' in stub.sql[1]
    assert "2026-11-30 10:00:10.000000" in stub.sql[1]
    assert (points[0].name, points[0].ts, points[0].value) == ('Signal_A', T1, 50.5)


async def test_overfull_archive_window_is_retried_in_smaller_ranges():
    def data(sql):
        if 'pipoint2' in sql:
            return [['Signal_A', 'Сигнал', 'ед.', 'Float32']]
        if '10:00:00.000000' in sql and '10:00:10.000000' in sql:
            raise TooManyRows('overflow')
        stamp = T0 + timedelta(seconds=5) if "<= '2026-11-30 10:00:05.000000'" in sql else T1
        return [['Signal_A', stamp.isoformat(), 50, 0, False]]

    stub = QueryStub(data)
    pi = PIHistorian(normalize({'kind': 'pi', 'server': 'archive'}), connection=stub)
    tags = await pi.list_tags()
    assert [p.ts for p in await pi.read(tags, T0, T1)] == [T0 + timedelta(seconds=5), T1]
    assert len(stub.sql) == 4


def test_api_can_configure_pi_af_next_to_existing_aveva_source(test_settings, monkeypatch):
    def make_bridge():
        def data(sql):
            if '.Data.Archive' in sql:
                return []
            return [['Сигнал', GUID, 'Значение A', 'Double', 'ед.']]
        return QueryStub(data)

    monkeypatch.setattr('app.pi.OleDb', make_bridge)
    with admin_client(create_app(test_settings)) as client:
        assert client.get('/api/settings').json()['kind'] == 'aveva'
        assert client.post('/api/sources', json={'id': 'factorytalk', 'kind': 'pi_af'}).status_code == 201
        url = '?source=factorytalk'
        assert client.put('/api/settings' + url, json={'kind': 'pi'}).status_code == 400
        assert client.post('/api/test' + url, json={'server': 'af'}).status_code == 400
        settings = {'server': 'af', 'database': 'Group', 'pi_attributes': r'Signal_A = \Line|Сигнал'}
        assert client.put('/api/settings' + url, json=settings).status_code == 200
        result = client.post('/api/test' + url, json={}).json()
        assert result['ok'] and 'Enterprise' in result['steps'][0]['title']
        assert isinstance(make_historian(client.get('/api/settings' + url).json()), PIHistorian)
