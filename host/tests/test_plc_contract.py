from copy import deepcopy
from dataclasses import replace

import pytest

from pallet_host.material_catalog import MaterialCatalog
from pallet_host.plc import codec
from pallet_host.plc.config import PlcConfig
from pallet_host.plc.protocol import simulation_point_map
from pallet_host.plc.simulator import simulation_config


def config():
    return PlcConfig.parse(simulation_config(), simulation_point_map())


@pytest.mark.parametrize('byte_order,word_order', [('big','big'), ('big','little'), ('little','big'), ('little','little')])
def test_codec_orders_and_leading_zero_strings(byte_order, word_order):
    c = replace(config(), byte_order=byte_order, word_order=word_order, encoding='utf-8')
    for name, value in [('host_session', 0x12345678), ('target_length', 123.4), ('safe_adjust', True), ('barcode', '001234纸箱')]:
        point = c.points[name]
        words = codec.encode(value, point, c)
        length = len(value.encode('utf8')) if isinstance(value, str) else None
        assert codec.decode(words, point, c, length=length) == value


@pytest.mark.parametrize('change', ['missing', 'null_address', 'overlap', 'width', 'readonly', 'bit_write', 'bad_order', 'non_loopback'])
def test_invalid_configuration_is_not_silently_accepted(change):
    raw, points = simulation_config(), simulation_point_map()
    if change == 'missing':
        points['points'].pop('permit_cycle')
    elif change == 'null_address':
        points['points']['host_session']['address'] = None
    elif change == 'overlap':
        points['points']['command_id']['address'] = points['points']['host_session']['address']
    elif change == 'width':
        points['points']['command_id']['count'] = 1
    elif change == 'readonly':
        points['points']['command_id']['area'] = 'input'
    elif change == 'bit_write':
        points['points']['command_decision']['bit'] = 1
    elif change == 'bad_order':
        points['byte_order'] = 'native'
    else:
        raw['host'] = '192.0.2.1'
    with pytest.raises(ValueError):
        PlcConfig.parse(raw, points)


@pytest.mark.parametrize('name,value', [('host_session', -1), ('host_session', 2 ** 32),
                                      ('host_session', True), ('target_length', float('nan')),
                                      ('target_length', 0.001), ('barcode', 'X' * 129), ('safe_adjust', 2)])
def test_invalid_payloads_do_not_wrap_or_truncate(name, value):
    c = config()
    with pytest.raises((ValueError, OverflowError)):
        codec.encode(value, c.points[name], c)


def test_barcode_is_identity_not_shape_or_numeric_value():
    c = MaterialCatalog(dict(version=1, materials={'A':['00123', 'ALT-A'], 'B':['123']}))
    assert c.match('A', '00123') and c.match('A', 'ALT-A')
    assert not c.match('B', '00123')
    assert not c.match('A', '123')
    assert not c.match('A', 'unknown')
    with pytest.raises(ValueError):
        c.validate_skus(['C'])
    with pytest.raises(ValueError):
        MaterialCatalog(dict(version=1, materials={'A':['001'], 'B':['001']}))


def test_read_only_configuration_can_monitor_but_not_claim_write_enabled():
    data = simulation_config()
    data['write_enabled'] = False
    assert not PlcConfig.parse(data, simulation_point_map()).write_enabled
