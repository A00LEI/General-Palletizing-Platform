"""Small simulation-only adapter; production admission remains in PlcMasterController."""
from .plc_controller import PlcMasterController


class PlcTestController(PlcMasterController):
    __test__ = False
    selected_test_order = None
    interactive_only = False

    def _start_new_order_locked(self,manual):
        if not manual and self.interactive_only:
            self.auto_new_order_pending = False
            return None
        return super()._start_new_order_locked(manual)

    def _send_submit_locked(self,operation):
        if self.selected_test_order and not operation.get('order_path'):
            operation['order_path'] = self.selected_test_order
        return super()._send_submit_locked(operation)
