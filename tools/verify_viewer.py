"""Native Direct3D evidence, using only anonymous, already computed results."""
import json
import os
from pathlib import Path
import time
import faulthandler

ROOT=Path(__file__).resolve().parents[1]
os.environ['PALLETIZING_PLATFORM_ROOT']=str(ROOT)
os.environ['QT_QPA_PLATFORM']='windows'
os.environ['QSG_RHI_BACKEND']='d3d11'
os.environ['QML_DISK_CACHE_PATH']=str(ROOT/'runtime/cache/qml')
os.environ['QSG_RHI_DISABLE_DISK_CACHE']='1'
os.environ['QT_DISABLE_SHADER_DISK_CACHE']='1'


def main():
    faulthandler.dump_traceback_later(25, repeat=True)
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt,QPoint,QTimer,QEventLoop
    from PySide6.QtGui import QImage,QPainter,QColor
    from palletizing_algorithm import load_result
    from palletizing_viewer.qt_app import WorkbenchWindow
    app=QApplication([])
    def wait(ms):
        loop=QEventLoop()
        QTimer.singleShot(ms,loop.quit)
        loop.exec()
    print('Application created', flush=True)
    window=WorkbenchWindow(manage_service=False)
    print('Window constructed', flush=True)
    window.show()
    print('show returned', flush=True)
    window.activateWindow();wait(600)
    print('Native window shown', flush=True)
    out=ROOT/'runtime/visual-final';out.mkdir(parents=True,exist_ok=True)
    images=[]
    evidence=[]
    try:
        for index in range(1,9):
            case=f'case_{index:02d}'
            path=ROOT/'runtime/qualification'/f'{case}_candidate_1/result.json'
            if not path.exists():path=ROOT/'tests/fixtures/accepted'/case/'accepted.json'
            result=load_result(path)
            print('Rendering '+case, flush=True)
            window._on_completed(result)
            for pallet in range(len(result.pallets)):
                window.pallet_selector.setCurrentIndex(pallet)
                window.playback_slider.setValue(len(result.pallets[pallet].placements))
                wait(160)
                image=window.canvas.grab_image()
                assert not image.isNull()
                assert window.canvas.renderer_name=='Direct3D 11'
                colors={image.pixelColor(x,y).rgba() for x in range(0,image.width(),max(1,image.width()//35))
                    for y in range(0,image.height(),max(1,image.height()//35))}
                assert len(colors)>10
                image.save(str(out/f'{case}_p{pallet+1}.png'))
                images.append((f'{case} / pallet {pallet+1}',image))
            window.playback_slider.setValue(1)
            QTest.mouseClick(window.playback_slider,Qt.LeftButton,pos=QPoint(20,5))
            window.playback_slider.setValue(1)
            QTest.keyClick(window.playback_slider,Qt.Key_Right)
            assert window.playback_slider.value()==2
            QTest.mouseClick(window.canvas.quick_view,Qt.LeftButton,pos=QPoint(30,30))
            wait(50)
            QTest.keyClick(window.canvas.quick_view,Qt.Key_Left)
            assert window.playback_slider.value()==1
            evidence.append(dict(case=case,pallets=len(result.pallets),renderer=window.canvas.renderer_name,
                keyboard=True,images_nonempty=True))
        window.playback_slider.setValue(5);wait(150)
        # Keep only scene-owned frame captures; no desktop or other-window capture.
        width=1200;tile_w=400;tile_h=210;rows=(len(images)+2)//3
        sheet=QImage(width,rows*tile_h,QImage.Format_RGB32);sheet.fill(QColor('white'))
        painter=QPainter(sheet)
        for index,(label,img) in enumerate(images):
            x=(index%3)*tile_w;y=(index//3)*tile_h
            painter.setPen(QColor('#182233'));painter.drawText(x+12,y+22,label)
            painter.drawImage(x,y+30,img.scaled(tile_w,tile_h-30,Qt.KeepAspectRatio,Qt.SmoothTransformation))
        painter.end();sheet.save(str(out/'all_pallets.png'))
        (out/'verification.json').write_text(json.dumps(evidence,indent=2),encoding='utf8')
        print(out)
    finally:
        window.close();app.processEvents()
        faulthandler.cancel_dump_traceback_later()

if __name__=='__main__':main()
