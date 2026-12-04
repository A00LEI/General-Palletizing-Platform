from copy import deepcopy
import json
from pathlib import Path
from PySide6.QtWidgets import QApplication,QMessageBox,QScrollArea,QDialog
from PySide6.QtGui import QFont,QFontDatabase
from pallet_host.light_workbench_ui import LightHostWorkbenchWindow
from pallet_host.rcs_auto_ui import AutoConfigDialog
from .test_abandon_tasks import controller,ROOT
from .test_manual_workbench import wait_gui


def test_auto_form_persists_rules_without_starting_or_sending(tmp_path):
    app=QApplication.instance() or QApplication([]);c=controller(tmp_path)
    window=LightHostWorkbenchWindow(c,c.config,root=ROOT,workdir=tmp_path,auto_prepare=False)
    old_font=app.font();font=Path('C:/Windows/Fonts/msyh.ttc')
    if font.is_file():QFontDatabase.addApplicationFont(str(font));app.setFont(QFont('Microsoft YaHei',10))
    try:
        page=window.rcs_page;dialog=AutoConfigDialog(page)
        fields=dialog.rule_fields['1.source'];fields['map_code'].setText('DD');fields['wait_sites'].setText('WAIT-TEST')
        dialog.fields['stable_samples'].setValue(1);assert not dialog.fields['stable_seconds'].isEnabled()
        dialog.fields['stable_seconds'].setValue(0.)
        fields['arrival_verified'].setChecked(True);fields['wait_verified'].setChecked(True)
        dialog.save();assert dialog.result()==QDialog.DialogCode.Accepted
        assert not c.rcs.auto.active.is_set() and not c.rcs.online.is_set() and c.rcs.queue.empty()
        saved=json.loads((tmp_path/'rcs_config.json').read_text(encoding='utf8'))
        assert saved['automation']['positions']['1.source']['wait_sites']==['WAIT-TEST']
        second=AutoConfigDialog(page);assert second.rule_fields['1.source']['map_code'].text()=='DD'
        second.show();app.processEvents();assert second.grab().save(str(tmp_path/'auto_rules.png'));second.close()
        window.resize(1500,1000);window.tabs.setCurrentWidget(page);window.show();app.processEvents()
        scroll=page.findChild(QScrollArea);scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        app.processEvents();assert page.grab().save(str(tmp_path/'auto_controls.png'))
    finally:window.close();app.setFont(old_font)
