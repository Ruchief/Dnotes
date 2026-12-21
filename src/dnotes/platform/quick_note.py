"""Forward a quick-note request over a current-user Windows named pipe."""

from hashlib import sha256
from os.path import normcase
from pathlib import Path
from time import monotonic, sleep

from PySide6.QtNetwork import QLocalServer, QLocalSocket

from dnotes.domain.errors import DnotesError


def _pipe_name(root: Path) -> str:
    directory = normcase(str(root.resolve()))
    return f"dnotes-quick-note-{sha256(directory.encode()).hexdigest()}"


class QuickNoteServer(QLocalServer):
    def __init__(self, root: Path, create_note) -> None:
        super().__init__()
        self._create_note = create_note
        self.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.newConnection.connect(self._accept)
        self.listen(_pipe_name(root))

    def _accept(self) -> None:
        while self.hasPendingConnections():
            client = self.nextPendingConnection()
            client.disconnected.connect(client.deleteLater)
            client.readyRead.connect(lambda socket=client: self._respond(socket))
            if client.bytesAvailable():
                self._respond(client)

    def _respond(self, client: QLocalSocket) -> None:
        client.readyRead.disconnect()
        reply = b"0"
        if client.readAll().data() == b"N":
            try:
                self._create_note()
            except DnotesError:
                pass
            else:
                reply = b"1"
        client.write(reply)
        client.flush()
        client.disconnectFromServer()


def request_quick_note(root: Path) -> bool | None:
    """Return None if no connection was made, or whether creation was acknowledged."""
    client = QLocalSocket()
    name = _pipe_name(root)
    deadline = monotonic() + 4
    while monotonic() < deadline:
        client.connectToServer(name)
        if client.waitForConnected(200):
            break
        client.abort()
        sleep(0.05)
    else:
        return None

    # Never resend after connecting, since the first request may already have created a note.
    if client.write(b"N") != 1:
        return False
    client.flush()
    if not client.bytesAvailable():
        client.waitForReadyRead(4000)
    return client.read(1) == b"1"
