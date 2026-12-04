"""Same-login Viewer activation and explicit Host binding, independent of Host imports."""
import json

from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer,QLocalSocket


SERVER_NAME='JiajiaWeilong.PalletizingViewer.HostLink.v1'


def request_binding(path):
    socket=QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if not socket.waitForConnected(2000):
        return '已打开的Viewer尚不支持联动切换，请保存后关闭该窗口，再点击打开联动Viewer。'
    socket.write((json.dumps(dict(host_status=str(path)),ensure_ascii=False)+'\n').encode('utf8'))
    socket.flush()
    if socket.bytesToWrite() and not socket.waitForBytesWritten(2000):
        return 'Viewer联动请求未能发送；原窗口未关闭。'
    data=bytearray()
    while b'\n' not in data:
        if not socket.bytesAvailable() and not socket.waitForReadyRead(3000):
            return 'Viewer未确认联动绑定，请查看原窗口；未强制关闭或重启。'
        data.extend(bytes(socket.readAll()))
    reply=json.loads(bytes(data).decode('utf8'))
    socket.disconnectFromServer()
    return reply.get('error','')


class HostLinkServer(QObject):
    def __init__(self,window):
        super().__init__(window)
        self.window=window
        self.server=QLocalServer(self)
        self.server.newConnection.connect(self.accept)
        self.server.listen(SERVER_NAME)
        self.sockets=[]

    def accept(self):
        while self.server.hasPendingConnections():
            socket=self.server.nextPendingConnection()
            self.sockets.append(socket)
            socket.readyRead.connect(lambda s=socket:self.read(s))
            socket.disconnected.connect(lambda s=socket:self.closed(s))
            self.read(socket)  # A small request may already be buffered before signal hookup.

    def closed(self,socket):
        if socket in self.sockets:
            self.sockets.remove(socket)
        try:
            socket.deleteLater()
        except RuntimeError:
            pass

    def read(self,socket):
        if not socket.canReadLine():
            return
        error=''
        try:
            request=json.loads(bytes(socket.readLine()).decode('utf8'))
            self.window.bind_host(request['host_status'])
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
        except Exception as exc:
            error=str(exc)
        socket.write((json.dumps(dict(error=error),ensure_ascii=False)+'\n').encode('utf8'))
        socket.flush()
