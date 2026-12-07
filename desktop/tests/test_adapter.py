"""J2534Adapter RxStatus filtering and the AUTO CAN liveness gate."""

import ctypes
import unittest
from unittest import mock

from fake_j2534 import FakeJ2534

from toyota_adapter import (
    ADAPTER_LABELS, ADAPTER_PANDA, ADAPTER_XHORSE,
    ISO15765, ISO9141, START_OF_MESSAGE, TX_INDICATION, TX_MSG_TYPE,
    J2534Adapter, adapter_type_from_label, is_xhorse_cable_connected,
)

ID_7E8 = [0x00, 0x00, 0x07, 0xE8]
ID_7E9 = [0x00, 0x00, 0x07, 0xE9]


def make_adapter(fake, proto=ISO15765):
    adapter = J2534Adapter(dll_path="unused.dll")
    adapter.j2534 = fake
    adapter.ch_id = ctypes.c_ulong(1)
    adapter.connected = True
    adapter.active_protocol = proto
    return adapter


class RecvFilterTests(unittest.TestCase):
    def test_indications_and_header_only_frames_are_skipped(self):
        fake = FakeJ2534([
            (ID_7E8 + [0x01, 0x00], TX_MSG_TYPE),
            (ID_7E8, START_OF_MESSAGE),
            (ID_7E8, TX_INDICATION),
            ID_7E8,
            ID_7E8 + [0x41, 0x00, 0xBE],
        ])
        self.assertEqual(make_adapter(fake).recv_with_id(timeout_ms=200), (0x7E8, bytes([0x41, 0x00, 0xBE])))

    def test_rx_id_filter(self):
        fake = FakeJ2534([ID_7E9 + [0x41, 0x00], ID_7E8 + [0x41, 0x0C]])
        self.assertEqual(make_adapter(fake).recv_with_id(timeout_ms=200, rx_id=0x7E8), (0x7E8, bytes([0x41, 0x0C])))

    def test_only_indications_returns_none(self):
        fake = FakeJ2534([(ID_7E8, START_OF_MESSAGE)])
        self.assertIsNone(make_adapter(fake).recv_with_id(timeout_ms=30))

    def test_kline_frames_pass_through_unframed(self):
        frame = [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]
        fake = FakeJ2534([(frame, TX_MSG_TYPE), frame])
        self.assertEqual(make_adapter(fake, ISO9141).recv_with_id(timeout_ms=200), (0, bytes(frame)))


class ConnectFake(FakeJ2534):
    """Fake DLL that also answers Open/Connect and a CAN Mode 01 00 ping when `can_alive`."""

    def __init__(self, can_alive):
        super().__init__()
        self.can_alive = can_alive
        self.connects = []

    def PassThruOpen(self, name, dev_ref):
        dev_ref._obj.value = 1
        return 0

    def PassThruConnect(self, dev_id, proto, flags, baud, ch_ref):
        self.connects.append(proto)
        ch_ref._obj.value = len(self.connects)
        return 0

    def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
        rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
        if self.can_alive and self.sent[-1][:4] == [0x00, 0x00, 0x07, 0xE0]:
            self.rx_queue = [(self.sent[-1], TX_MSG_TYPE), ID_7E8 + [0x41, 0x00, 0xBE, 0x1F, 0xA8, 0x13]]
        return rc


def connect_with(fake, mode):
    adapter = J2534Adapter(dll_path="unused.dll")
    adapter.j2534 = fake
    ok, _msg = adapter.connect(mode)
    return adapter, ok


class AutoConnectTests(unittest.TestCase):
    def test_auto_keeps_can_when_engine_ecu_answers(self):
        fake = ConnectFake(can_alive=True)
        adapter, ok = connect_with(fake, "AUTO")
        self.assertTrue(ok)
        self.assertEqual(adapter.active_protocol, ISO15765)
        self.assertEqual(fake.connects, [ISO15765])

    def test_auto_falls_back_to_kline_when_can_is_silent(self):
        fake = ConnectFake(can_alive=False)
        adapter, ok = connect_with(fake, "AUTO")
        self.assertTrue(ok)
        self.assertEqual(adapter.active_protocol, ISO9141)
        self.assertEqual(fake.connects, [ISO15765, ISO9141])
        self.assertEqual(fake.disconnected, [1])

    def test_can_fallback_requires_a_real_ecu_reply(self):
        fake = ConnectFake(can_alive=False)
        adapter = J2534Adapter(dll_path="unused.dll")
        adapter.j2534 = fake
        ok, _msg = adapter.connect("CAN", require_ecu_reply=True)
        self.assertFalse(ok)
        self.assertFalse(adapter.connected)
        self.assertEqual(fake.connects, [ISO15765])

        fake = ConnectFake(can_alive=True)
        adapter = J2534Adapter(dll_path="unused.dll")
        adapter.j2534 = fake
        self.assertTrue(adapter.connect("CAN", require_ecu_reply=True)[0])

    def test_explicit_can_skips_the_ping(self):
        fake = ConnectFake(can_alive=False)
        adapter, ok = connect_with(fake, "CAN")
        self.assertTrue(ok)
        self.assertEqual(adapter.active_protocol, ISO15765)
        self.assertEqual(fake.sent, [])


class AdapterLabelTests(unittest.TestCase):
    def test_labels_and_lookup(self):
        self.assertEqual(ADAPTER_LABELS[ADAPTER_XHORSE], "OBD")
        self.assertEqual(ADAPTER_LABELS[ADAPTER_PANDA], "OBD/CAN")
        self.assertEqual(adapter_type_from_label("OBD"), ADAPTER_XHORSE)
        self.assertEqual(adapter_type_from_label("OBD/CAN"), ADAPTER_PANDA)
        self.assertEqual(adapter_type_from_label("Comma Panda"), ADAPTER_PANDA)
        self.assertEqual(adapter_type_from_label(""), ADAPTER_XHORSE)

    def test_is_xhorse_cable_connected_registry_check(self):
        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_enum(_key, idx):
            entries = [
                ("\\Device\\VCP0", "COM4", 1),
                ("\\Device\\Serial0", "COM1", 1),
            ]
            if idx < len(entries):
                return entries[idx]
            raise OSError("no more items")

        def fake_enum_key(_key, idx):
            if idx == 0:
                return "XHorse - MVCI"
            raise OSError("no more items")

        with mock.patch("winreg.OpenKey", return_value=_FakeKey()), \
             mock.patch("winreg.EnumKey", side_effect=fake_enum_key), \
             mock.patch("winreg.EnumValue", side_effect=fake_enum):
            self.assertTrue(is_xhorse_cable_connected())

        # A generic FTDI port without the Xhorse J2534 registration must not count.
        def no_xhorse_key(_key, idx):
            raise OSError("no more items")

        with mock.patch("winreg.OpenKey", return_value=_FakeKey()), \
             mock.patch("winreg.EnumKey", side_effect=no_xhorse_key), \
             mock.patch("winreg.EnumValue", side_effect=fake_enum):
            self.assertFalse(is_xhorse_cable_connected())

        with mock.patch("winreg.OpenKey", side_effect=OSError("missing key")):
            self.assertFalse(is_xhorse_cable_connected())


if __name__ == "__main__":
    unittest.main()
