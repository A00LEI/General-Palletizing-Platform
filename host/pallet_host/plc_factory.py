"""Build PLC-required or explicit legacy controllers without starting I/O."""
from pathlib import Path

from .async_controller import AsyncMasterController
from .material_catalog import MaterialCatalog
from .plc.config import PlcConfig, read_json
from .plc.protocol import simulation_point_map
from .plc_interlock import ToolModel
from .plc_controller import PlcMasterController


def create_controller(config, store, agv, *, base_directory, viewer_status_path=None, controller_class=PlcMasterController):
    options = config.get('plc', {})
    if not isinstance(options, dict):
        raise ValueError('plc配置必须为对象')
    mode = options.get('mode', 'disabled')
    kwargs = dict(viewer_status_path=viewer_status_path) if viewer_status_path is not None else {}
    if mode == 'disabled':
        return AsyncMasterController(config, store, agv, **kwargs)
    plc_config = catalog = tool = None
    error = ''
    try:
        def load(name):
            value = options.get(name)
            if not isinstance(value, str) or not value:
                raise ValueError(name + '未配置')
            return read_json((Path(base_directory) / value).resolve())
        map_name = options.get('point_map')
        if map_name == 'simulation_v1' and mode == 'simulation':
            mapping = simulation_point_map()
        else:
            mapping = load('point_map')
        plc_config = PlcConfig.parse(options, mapping)
        if plc_config.write_enabled:
            catalog = MaterialCatalog(load('material_catalog'))
            tool = ToolModel(options.get('tool'), mode)
            for codes in catalog.materials.values():
                for code in codes:
                    if len(code.encode(plc_config.encoding)) > plc_config.points['barcode'].count * 2:
                        raise ValueError('物料条码超过PLC点表字节容量')
    except (ValueError, OSError, TypeError) as exc:
        error = str(exc)
        plc_config = None  # No partial/invalid configuration may connect or write.
    if controller_class is not PlcMasterController and mode!='simulation':
        raise ValueError('自定义测试控制器只能用于本机仿真')
    return controller_class(config, store, agv, plc_config=plc_config, catalog=catalog,
                               tool=tool, configuration_error=error, **kwargs)
