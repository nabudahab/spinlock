import asyncio
import os
import struct
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from spinlock import bluetooth as bt

# Keep the suite away from the real settings file.
os.environ.setdefault("SPINLOCK_CONFIG_DIR", os.path.join(tempfile.gettempdir(), f"spinlock-tests-{os.getpid()}"))


class MockClient:
    instances = []

    def __init__(self, device, disconnected_callback=None):
        self.device = device
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self.callbacks = {}
        self.writes = []
        self.response_code = 1
        self.ignore_reply = False
        self.features = (1 << 3) | (1 << 13)
        self.services = self
        self.instances.append(self)

    def get_characteristic(self, uuid):
        uuids = (bt.BIKE_DATA, bt.FEATURE, bt.POWER_RANGE, bt.STATUS, bt.CONTROL)
        return uuid in (uuids if self.device.name == "Bike" else (bt.HR_DATA,))

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        if self.disconnected_callback:
            self.disconnected_callback(self)

    async def start_notify(self, uuid, callback):
        self.callbacks[uuid] = callback

    async def read_gatt_char(self, uuid):
        if uuid == bt.FEATURE:
            return struct.pack("<II", 0, self.features)
        if uuid == bt.POWER_RANGE:
            return struct.pack("<hhH", 10, 500, 5)
        raise AssertionError(uuid)

    async def write_gatt_char(self, uuid, data, response):
        assert uuid == bt.CONTROL and response
        self.writes.append(data)
        if not self.ignore_reply:
            callback = self.callbacks[uuid]
            callback(None, bytes((0x80, data[0] ^ 0x01, 1)))
            callback(None, bytes((0x80, data[0], self.response_code)))


class MockScanner:
    @classmethod
    async def discover(cls, **kwargs):
        return dict(
            AA=(SimpleNamespace(name="Bike", address="AA"),
                SimpleNamespace(local_name="Bike", service_uuids=[bt.FTMS])),
            BB=(SimpleNamespace(name="Strap", address="BB"),
                SimpleNamespace(local_name="Strap", service_uuids=[bt.HEART_RATE])),
        )


class ParseTests(unittest.TestCase):
    def test_bike_optional_fields_signed_power_and_half_rpm(self):
        flags = sum(1 << bit for bit in range(1, 13))
        packet = (struct.pack("<HHHHH", flags, 100, 101, 161, 162)
                  + bytes(3) + struct.pack("<hhh", 2, -123, 45)
                  + bytes(5) + bytes([142, 2]) + bytes(4))
        self.assertEqual(bt.parse_bike_data(packet),
                         {"cadence": 80.5, "power": -123, "hr": 142})

    def test_split_and_truncated_records(self):
        packet = struct.pack("<Hh", 0x41, 201)
        self.assertEqual(bt.parse_bike_data(packet), {"power": 201})
        with self.assertRaises(ValueError):
            bt.parse_bike_data(packet[:-1])
        with self.assertRaises(ValueError):
            bt.parse_bike_data(b"\x00\x00")
        with self.assertRaises(ValueError):
            bt.parse_bike_data(b"\x00")

    def test_hr_8_16_bit_and_contact(self):
        self.assertEqual(bt.parse_heart_rate(b"\x00\x8f"), 143)
        self.assertEqual(bt.parse_heart_rate(b"\x01\x2c\x01"), 300)
        self.assertIsNone(bt.parse_heart_rate(b"\x04\x8f"))
        with self.assertRaises(ValueError):
            bt.parse_heart_rate(b"\x01\x2c")


class TrainerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patch = patch.object(bt, "_bleak", return_value=(MockClient, MockScanner))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        MockClient.instances.clear()

    async def test_discovery_and_device_selection_and_stale_values(self):
        devices = await bt.scan_devices()
        self.assertEqual([(d.address, d.roles) for d in devices],
                         [("AA", ("trainer",)), ("BB", ("heart-rate",))])
        async with bt.Trainer("aa", "Strap") as trainer:
            bike, strap = MockClient.instances
            self.assertEqual(trainer.telemetry(), (None, None, None))
            bike.callbacks[bt.BIKE_DATA](None, struct.pack("<HHHhB", 0x244, 0, 160, 178, 146))
            strap.callbacks[bt.HR_DATA](None, b"\x00\x96")
            self.assertEqual(trainer.telemetry(), (178, 80, 150))
            with patch.object(bt.time, "monotonic", return_value=time.monotonic() + 6):
                self.assertEqual(trainer.telemetry(), (None, None, None))
            await strap.disconnect()
            self.assertEqual(trainer.telemetry(), (178, 80, None))
            await bike.disconnect()
            self.assertFalse(trainer.connected)
            self.assertEqual(trainer.telemetry(), (None, None, None))

    async def test_control_lifecycle_and_range(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            self.assertTrue(trainer.can_erg)
            self.assertTrue(trainer.can_simulate)
            self.assertEqual(bike.writes, [])
            self.assertEqual(trainer.supported_power(121.5), 120)
            self.assertEqual(trainer.supported_power(124), 125)
            self.assertEqual(trainer.supported_power(500), 500)
            with self.assertRaises(bt.TrainerError):
                trainer.supported_power(501)
            for value in (0, 502, 121.5, 121):
                with self.assertRaises(bt.TrainerError):
                    await trainer.set_power(value)
            self.assertEqual(bike.writes, [])
            await trainer.set_power(150)
            self.assertEqual(bike.writes, [b"\x00", struct.pack("<Bh", 5, 150), b"\x07"])
            await trainer.pause()
            await trainer.resume()
            self.assertEqual(bike.writes[-2:], [b"\x08\x02", b"\x07"])
            await trainer.set_grade(-0.025)
            self.assertEqual(bike.writes[-1], struct.pack("<BhhBB", 0x11, 0, -250, 40, 51))
        self.assertEqual(bike.writes[-2:], [struct.pack("<BhhBB", 0x11, 0, 0, 0, 0), b"\x08\x01"])
        self.assertFalse(bike.is_connected)

    async def test_stop_on_freeride(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            await trainer.set_power(250)
            await trainer.free_ride()
            self.assertEqual(bike.writes[-2:], [struct.pack("<Bh", 5, 10), b"\x08\x01"])
            self.assertTrue(trainer.connected)
            await trainer.resume()
            self.assertEqual(bike.writes[-1], b"\x08\x01")
            await trainer.set_power(145)
            self.assertEqual(bike.writes[-2:], [struct.pack("<Bh", 5, 145), b"\x07"])

    async def test_unsupported_control_telemetry_only(self):
        original = MockClient.read_gatt_char

        async def read(client, uuid):
            if uuid == bt.FEATURE:
                return bytes(8)
            return await original(client, uuid)

        with patch.object(MockClient, "read_gatt_char", read):
            async with bt.Trainer("Bike") as trainer:
                self.assertFalse(trainer.can_erg)
                self.assertFalse(trainer.can_simulate)
                self.assertTrue(trainer.control_issue)
                with self.assertRaises(bt.TrainerError):
                    await trainer.set_power(150)
                with self.assertRaises(bt.TrainerError):
                    await trainer.set_grade(0)
                self.assertEqual(MockClient.instances[0].writes, [])

    async def test_control_rejection_or_timeout_not_accepted(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            bike.response_code = 5
            with self.assertRaisesRegex(bt.TrainerError, "control not permitted"):
                await trainer.set_power(150)
            bike.ignore_reply = True
            with patch.object(bt, "IO_TIMEOUT", 0.01):
                with self.assertRaisesRegex(bt.TrainerError, "no confirmation"):
                    await trainer.set_grade(0)

    async def test_control_permission_lost_during_steady_erg(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            await trainer.set_power(150)
            self.assertFalse(trainer.control_lost)
            bike.callbacks[bt.STATUS](None, b"\xff")
            self.assertTrue(trainer.control_lost)
            with self.assertRaisesRegex(bt.TrainerError, "permission lost"):
                await trainer.set_power(155)

    async def test_permission_loss_after_acknowledgement_stops_the_command(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            await trainer.set_power(150)
            write = MockClient.write_gatt_char

            async def lose_control(client, uuid, data, response):
                await write(client, uuid, data, response)
                client.callbacks[bt.STATUS](None, b"\xff")

            with patch.object(MockClient, "write_gatt_char", lose_control):
                with self.assertRaisesRegex(bt.TrainerError, "permission lost"):
                    await trainer.set_power(155)
            self.assertTrue(trainer.control_lost)

    async def test_disconnect_during_command(self):
        async with bt.Trainer("Bike") as trainer:
            bike, = MockClient.instances
            bike.ignore_reply = True
            task = asyncio.create_task(trainer.set_power(150))
            await asyncio.sleep(0.01)
            await bike.disconnect()
            with self.assertRaisesRegex(bt.TrainerError, "disconnected"):
                await task

    async def test_exception_inside_context_still_stops_trainer(self):
        with self.assertRaisesRegex(ValueError, "test error"):
            async with bt.Trainer("Bike") as trainer:
                await trainer.set_power(150)
                raise ValueError("test error")
        bike, = MockClient.instances
        self.assertFalse(bike.is_connected)
        self.assertEqual(bike.writes[-1], b"\x08\x01")


class LiveWorkoutFlow(unittest.IsolatedAsyncioTestCase):
    async def test_import_sends_actual_ftms_packets_and_records_strap(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from xml.etree import ElementTree as ET
        from spinlock.__main__ import options, run

        class SensorClient(MockClient):
            async def start_notify(self, uuid, callback):
                await super().start_notify(uuid, callback)
                if uuid == bt.BIKE_DATA:
                    callback(None, struct.pack("<HHHh", 0x44, 0, 168, 167))
                elif uuid == bt.HR_DATA:
                    callback(None, bytes((0, 141)))

        with TemporaryDirectory() as root:
            path = Path(root)
            plan, activity = path / "join.zwo", path / "recorded.gpx"
            plan.write_text('<workout_file><workout>'
                            '<IntervalsT Repeat="2" OnPower="1.01" OffPower="0.51" '
                            'OnDuration=".05" OffDuration=".05"/>'
                            '<FreeRide Duration=".05" FlatRoad="1"/>'
                            '</workout></workout_file>')
            args = options().parse_args(["--trainer", "Bike", "--hr", "Strap", "--ftp", "200",
                                         "--workout", str(plan), "--output", str(activity)])
            SensorClient.instances.clear()
            with patch.object(bt, "_bleak", return_value=(SensorClient, MockScanner)), redirect_stdout(StringIO()):
                await run(args)
            bike, strap = SensorClient.instances
            self.assertFalse(bike.is_connected or strap.is_connected)
            loads = [struct.unpack("<Bh", p)[1] for p in bike.writes if p[0] == 0x05]
            self.assertEqual(loads, [200, 100, 200, 100])
            self.assertIn(struct.pack("<BhhBB", 0x11, 0, 0, 40, 51), bike.writes)
            self.assertEqual(bike.writes[-1], b"\x08\x01")
            doc = ET.parse(activity)
            self.assertEqual(doc.findtext(".//{*}power"), "167")
            self.assertEqual(doc.findtext(".//{*}hr"), "141")
            self.assertEqual(doc.findtext(".//{*}cad"), "84")


if __name__ == "__main__":
    unittest.main()
