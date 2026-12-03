"""Scripted stand-in for the J2534 PassThru DLL. No hardware, no ctypes DLL load."""

import os
import sys

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

ERR_BUFFER_EMPTY = 0x10


class FakeJ2534:
    """
    Records every written frame in `sent` and answers PassThruReadMsgs from `rx_queue`.
    Queue items are either a list of bytes or a (bytes, rx_status) tuple.
    """

    def __init__(self, rx_frames=None, write_status=0):
        self.rx_queue = list(rx_frames or [])
        self.write_status = write_status
        self.sent = []
        self.disconnected = []

    def queue(self, *frames):
        self.rx_queue.extend(frames)

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        msg = msg_ref._obj
        self.sent.append(list(msg.Data[: msg.DataSize]))
        return self.write_status

    def PassThruReadMsgs(self, ch_id, msg_ref, num_ref, timeout):
        if not self.rx_queue:
            num_ref._obj.value = 0
            return ERR_BUFFER_EMPTY
        item = self.rx_queue.pop(0)
        data, status = item if isinstance(item, tuple) else (item, 0)
        msg = msg_ref._obj
        for i, b in enumerate(data):
            msg.Data[i] = b
        msg.DataSize = len(data)
        msg.RxStatus = status
        num_ref._obj.value = 1
        return 0

    def PassThruIoctl(self, *args):
        return 0

    def PassThruStartMsgFilter(self, *args):
        return 0

    def PassThruDisconnect(self, ch_id):
        self.disconnected.append(getattr(ch_id, "value", ch_id))
        return 0

    def PassThruClose(self, dev_id):
        return 0
