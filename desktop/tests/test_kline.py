"""K-Line framing, NRC handling, DTC parsing and Mode 30 response validation."""

import unittest
from unittest import mock

from fake_j2534 import FakeJ2534

import toyota_active_tests
import toyota_dtc
import toyota_enhanced
import toyota_logger
import toyota_probe
from toyota_logger import extract_kline_payload, kline_nrc, match_kline_response

ISO9141 = 3
ISO14230 = 4
ECHO = 0x01  # RxStatus TX_MSG_TYPE
SOM = 0x02   # RxStatus START_OF_MESSAGE indication (first byte only)


class FramingTests(unittest.TestCase):
    def test_iso9141_header_is_stripped(self):
        self.assertEqual(extract_kline_payload([0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]), [0x41, 0x0C, 0x1A, 0xF8])

    def test_kwp_length_in_format_byte_drops_trailing_checksum(self):
        self.assertEqual(extract_kline_payload([0x83, 0xF1, 0x10, 0x61, 0x01, 0xAA, 0x99]), [0x61, 0x01, 0xAA])

    def test_kwp_extended_length_header(self):
        self.assertEqual(extract_kline_payload([0x80, 0xF1, 0x10, 0x02, 0x61, 0x01, 0x99]), [0x61, 0x01])

    def test_empty_and_short_frames(self):
        self.assertEqual(extract_kline_payload([]), [])
        self.assertEqual(extract_kline_payload(None), [])
        self.assertEqual(extract_kline_payload([0x41, 0x0C]), [0x41, 0x0C])

    def test_sid_must_be_first_payload_byte(self):
        # 0x48 header byte and 0x70 inside the data must never count as a positive response
        self.assertIsNone(match_kline_response([0x48, 0x6B, 0x10, 0x7F, 0x30, 0x12], 0x48))
        self.assertIsNone(match_kline_response([0x48, 0x6B, 0x10, 0x41, 0x70, 0x08], 0x70, 0x08))

    def test_sub_bytes_match(self):
        frame = [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]
        self.assertEqual(match_kline_response(frame, 0x41, 0x0C), [0x1A, 0xF8])
        self.assertEqual(match_kline_response(frame, 0x41, [0x0C]), [0x1A, 0xF8])
        self.assertEqual(match_kline_response(frame, 0x41), [0x0C, 0x1A, 0xF8])
        self.assertIsNone(match_kline_response(frame, 0x41, 0x0D))

    def test_nrc_only_for_the_requested_service(self):
        frame = [0x83, 0xF1, 0x10, 0x7F, 0x21, 0x11]
        self.assertEqual(kline_nrc(frame, 0x21), 0x11)
        self.assertIsNone(kline_nrc(frame, 0x30))
        self.assertIsNone(kline_nrc([0x48, 0x6B, 0x10, 0x41, 0x0C, 0x00, 0x00], 0x01))


class QueryPidTests(unittest.TestCase):
    REQ = [0x68, 0x6A, 0xF1, 0x01, 0x0C]

    def test_skips_echo_and_returns_data(self):
        j = FakeJ2534([self.REQ, [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]])
        self.assertEqual(toyota_logger.query_pid(j, 1, 0x0C), [0x1A, 0xF8])
        self.assertEqual(j.sent, [self.REQ])

    def test_skips_frames_flagged_as_tx_loopback(self):
        j = FakeJ2534([([0x48, 0x6B, 0x10, 0x41, 0x0C, 0xFF, 0xFF], ECHO), [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]])
        self.assertEqual(toyota_logger.query_pid(j, 1, 0x0C), [0x1A, 0xF8])

    def test_waits_through_response_pending(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x7F, 0x01, 0x78], [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]])
        self.assertEqual(toyota_logger.query_pid(j, 1, 0x0C), [0x1A, 0xF8])

    def test_start_of_message_indications_do_not_use_up_the_answer(self):
        # Sequence seen on a real Xhorse cable: indication + echo, then indication + answer
        j = FakeJ2534([
            ([0x68], SOM | ECHO), (self.REQ, ECHO),
            ([0x48], SOM), [0x48, 0x6B, 0x10, 0x7F, 0x01, 0x78],
            ([0x48], SOM), [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8],
        ])
        self.assertEqual(toyota_logger.query_pid(j, 1, 0x0C), [0x1A, 0xF8])

    def test_trace_returns_every_frame_unfiltered(self):
        j = FakeJ2534([(self.REQ, ECHO), ([0x48], SOM), [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8]])
        w_stat, frames = toyota_logger.trace_kline_exchange(j, 1, self.REQ)
        self.assertEqual(w_stat, 0)
        self.assertEqual([st for st, _ in frames], [ECHO, SOM, 0])
        self.assertEqual(frames[-1][1], [0x48, 0x6B, 0x10, 0x41, 0x0C, 0x1A, 0xF8])

    def test_negative_response_and_other_pid_return_none(self):
        self.assertIsNone(toyota_logger.query_pid(FakeJ2534([[0x48, 0x6B, 0x10, 0x7F, 0x01, 0x12]]), 1, 0x0C))
        self.assertIsNone(toyota_logger.query_pid(FakeJ2534([[0x48, 0x6B, 0x10, 0x41, 0x0D, 0x50]]), 1, 0x0C))
        self.assertIsNone(toyota_logger.query_pid(FakeJ2534(), 1, 0x0C))

    def test_mode21_voltage(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x61, 0x60, 0x35, 0xE8]])
        self.assertEqual(toyota_logger.query_mode21_volt(j, 1), 13.8)

    def test_mode21_voltage_out_of_range_is_rejected(self):
        self.assertEqual(toyota_logger.query_mode21_volt(FakeJ2534([[0x48, 0x6B, 0x10, 0x61, 0x60, 0x00, 0x10]]), 1), "")


class DtcParserTests(unittest.TestCase):
    def test_decode_dtc(self):
        self.assertEqual(toyota_dtc.decode_dtc(0x01, 0x71), "P0171")
        self.assertEqual(toyota_dtc.decode_dtc(0x55, 0x71), "C1571")
        self.assertEqual(toyota_dtc.decode_dtc(0xA7, 0x99), "B2799")
        self.assertIsNone(toyota_dtc.decode_dtc(0x00, 0x00))

    def test_mode03_pairs_with_padding(self):
        self.assertEqual(toyota_dtc.parse_mode03_dtcs([0x01, 0x71, 0x04, 0x20, 0x00, 0x00]), ["P0171", "P0420"])
        self.assertEqual(toyota_dtc.parse_dtc_bytes([0x01, 0x71]), ["P0171"])
        self.assertEqual(toyota_dtc.parse_mode03_dtcs(None), [])

    def test_kwp13_count_byte_is_not_half_a_code(self):
        self.assertEqual(toyota_dtc.parse_kwp13_dtcs([0x02, 0x01, 0x71, 0x04, 0x20]), ["P0171", "P0420"])
        self.assertEqual(toyota_dtc.parse_kwp13_dtcs([0x00]), [])

    def test_kwp13_count_limits_trailing_bytes(self):
        self.assertEqual(toyota_dtc.parse_kwp13_dtcs([0x01, 0x01, 0x71, 0x04, 0x20]), ["P0171"])

    def test_kwp18_status_byte_is_skipped(self):
        self.assertEqual(
            toyota_dtc.parse_kwp18_dtcs([0x02, 0x01, 0x71, 0x61, 0x55, 0x71, 0x20]), ["P0171", "C1571"]
        )

    def test_kwp18_truncated_record_is_dropped(self):
        self.assertEqual(toyota_dtc.parse_kwp18_dtcs([0x02, 0x01, 0x71, 0x61, 0x55, 0x71]), ["P0171"])


class SendRawCommandTests(unittest.TestCase):
    CMD = [0x68, 0x40, 0xF1, 0x13, 0x00]

    def test_returns_payload_after_sid(self):
        j = FakeJ2534([self.CMD, [0x48, 0x6B, 0x40, 0x53, 0x01, 0x55, 0x71]])
        self.assertEqual(toyota_dtc.send_raw_command(j, 1, self.CMD, [0x53]), [0x01, 0x55, 0x71])

    def test_negative_response_returns_none(self):
        j = FakeJ2534([self.CMD, [0x48, 0x6B, 0x40, 0x7F, 0x13, 0x11]])
        self.assertIsNone(toyota_dtc.send_raw_command(j, 1, self.CMD, [0x53]))

    def test_response_pending_then_answer(self):
        j = FakeJ2534([[0x48, 0x6B, 0x40, 0x7F, 0x13, 0x78], [0x48, 0x6B, 0x40, 0x53, 0x00]])
        self.assertEqual(toyota_dtc.send_raw_command(j, 1, self.CMD, [0x53], retries=1), [0x00])

    def test_write_failure_and_no_expected_header(self):
        self.assertIsNone(toyota_dtc.send_raw_command(FakeJ2534(write_status=7), 1, self.CMD, [0x53]))
        self.assertEqual(toyota_dtc.send_raw_command(FakeJ2534(), 1, self.CMD), [])

    def test_sid_inside_data_is_not_a_match(self):
        j = FakeJ2534([[0x48, 0x6B, 0x40, 0x43, 0x53, 0x01]])
        self.assertIsNone(toyota_dtc.send_raw_command(j, 1, self.CMD, [0x53]))


class ScanSingleEcuTests(unittest.TestCase):
    def test_each_service_uses_its_own_parser(self):
        j = FakeJ2534([
            [0x48, 0x6B, 0x40, 0x53, 0x01, 0x55, 0x71],              # 0x13: count + 1 DTC
            [0x48, 0x6B, 0x40, 0x43, 0x01, 0x71, 0x00, 0x00],        # 0x03: pairs
            [0x48, 0x6B, 0x40, 0x58, 0x01, 0x04, 0x20, 0x61],        # 0x18: count + DTC + status
        ])
        with mock.patch("builtins.print"):
            result = toyota_dtc.scan_single_ecu(j, 1, "EMPS", [0x40])
        codes = result[1] if isinstance(result, tuple) else result
        self.assertEqual(sorted(codes), ["C1571", "P0171", "P0420"])


class ActuatorCommandTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(toyota_active_tests, "log_test_result")
        self.log_result = patcher.start()
        self.addCleanup(patcher.stop)
        printer = mock.patch("builtins.print")
        printer.start()
        self.addCleanup(printer.stop)

    def test_positive_response_iso9141(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x70, 0x08, 0x01]])
        self.assertTrue(toyota_active_tests.send_actuator_cmd(j, 1, 0x10, 0x08, 0x01))
        self.assertEqual(j.sent[0][-3:], [0x30, 0x08, 0x01])

    def test_positive_response_kwp2000(self):
        j = FakeJ2534([[0x83, 0xF1, 0x10, 0x70, 0x08, 0x01]])
        self.assertTrue(toyota_active_tests.send_actuator_cmd(j, 1, 0x10, 0x08, 0x01, protocol_id=ISO14230))

    def test_iso9141_header_byte_0x48_is_not_success(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x7F, 0x30, 0x12]])
        self.assertFalse(toyota_active_tests.send_actuator_cmd(j, 1, 0x10, 0x08, 0x01))
        self.log_result.assert_called_once()

    def test_wrong_test_id_is_not_success(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x70, 0x09, 0x01]])
        self.assertFalse(toyota_active_tests.send_actuator_cmd(j, 1, 0x10, 0x08, 0x01))

    def test_response_pending_then_positive(self):
        j = FakeJ2534([[0x48, 0x6B, 0x10, 0x7F, 0x30, 0x78], [0x48, 0x6B, 0x10, 0x70, 0x08, 0x01]])
        self.assertTrue(toyota_active_tests.send_actuator_cmd(j, 1, 0x10, 0x08, 0x01))

    def test_silence_is_failure(self):
        self.assertFalse(toyota_active_tests.send_actuator_cmd(FakeJ2534(), 1, 0x10, 0x08, 0x01))


class EnhancedRawQueryTests(unittest.TestCase):
    REQ = [0x82, 0x10, 0xF1, 0x21, 0x01]

    def test_match_and_nrc(self):
        j = FakeJ2534([self.REQ, [0x83, 0xF1, 0x10, 0x61, 0x01, 0xAA]])
        self.assertEqual(toyota_enhanced.raw_query(j, 1, self.REQ, 0x61, 0x01), [0xAA])
        j = FakeJ2534([[0x83, 0xF1, 0x10, 0x7F, 0x21, 0x12]])
        self.assertIsNone(toyota_enhanced.raw_query(j, 1, self.REQ, 0x61, 0x01))

    def test_other_local_id_is_ignored(self):
        j = FakeJ2534([[0x83, 0xF1, 0x10, 0x61, 0x02, 0xAA]])
        self.assertIsNone(toyota_enhanced.raw_query(j, 1, self.REQ, 0x61, 0x01))


class ProbeTests(unittest.TestCase):
    def test_mode30_probe_sends_bare_sid_only(self):
        for proto in (ISO9141, ISO14230):
            with self.subTest(proto=proto):
                j = FakeJ2534()
                toyota_probe._check_mode21_and_30(j, 1, proto, 0x10)
                header_len = len(toyota_probe.build_kline_header(proto, 0x10, 1))
                mode30 = [f for f in j.sent if f[header_len:header_len + 1] == [0x30]]
                self.assertEqual(len(mode30), 1)
                # Nothing after the SID: no test id, no control parameter
                self.assertEqual(mode30[0][header_len:], [0x30])

    def test_mode21_and_mode30_detection(self):
        class Ecu(FakeJ2534):
            def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
                rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
                payload = extract_kline_payload(self.sent[-1])
                if payload[0] == 0x21:
                    self.rx_queue = [[0x83, 0xF1, 0x10, 0x61, payload[1], 0x00]]
                else:
                    self.rx_queue = [[0x83, 0xF1, 0x10, 0x7F, 0x30, 0x12]]
                return rc

        self.assertEqual(toyota_probe._check_mode21_and_30(Ecu(), 1, ISO14230, 0x10), (True, True))

    def test_capture_from_vehicle_2026_11_27(self):
        """Real log: the bare 0x30 probe got a 1-byte indication, then `48 6B 10 70` on the next read."""
        class Ecu(FakeJ2534):
            def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
                rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
                if extract_kline_payload(self.sent[-1])[0] == 0x30:
                    self.rx_queue = [(self.sent[-1], ECHO), ([0x48], SOM), [0x48, 0x6B, 0x10, 0x70]]
                else:
                    self.rx_queue = [(self.sent[-1], ECHO)]
                return rc

        self.assertEqual(toyota_probe._check_mode21_and_30(Ecu(), 1, ISO9141, 0x6A), (False, True))

    def test_short_fragment_without_status_flag_is_not_an_answer(self):
        j = FakeJ2534([[0x48], [0x48, 0x6B, 0x10, 0x70]])
        self.assertEqual(toyota_probe._kwp_tx_rx(j, 1, ISO9141, [0x68, 0x6A, 0xF1, 0x30]), [0x48, 0x6B, 0x10, 0x70])

    def test_stale_answer_is_cleared_before_the_next_request(self):
        class Ecu(FakeJ2534):
            def PassThruIoctl(self, ch_id, ioctl_id, *args):
                if ioctl_id == toyota_probe.CLEAR_RX_BUFFER:
                    self.rx_queue = []
                return 0

        j = Ecu([[0x48, 0x6B, 0x10, 0x70]])   # late answer to an earlier request
        self.assertIsNone(toyota_probe._kwp_tx_rx(j, 1, ISO9141, [0x68, 0x10, 0xF1, 0x21, 0x01]))

    def test_service_not_supported_means_no_mode30(self):
        class Ecu(FakeJ2534):
            def PassThruWriteMsgs(self, ch_id, msg_ref, num_ref, timeout):
                rc = super().PassThruWriteMsgs(ch_id, msg_ref, num_ref, timeout)
                sid = extract_kline_payload(self.sent[-1])[0]
                self.rx_queue = [[0x83, 0xF1, 0x10, 0x7F, sid, 0x11]]
                return rc

        self.assertEqual(toyota_probe._check_mode21_and_30(Ecu(), 1, ISO14230, 0x10), (False, False))


if __name__ == "__main__":
    unittest.main()
