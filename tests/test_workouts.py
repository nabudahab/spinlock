import tempfile
import unittest
from pathlib import Path

from spinlock.workouts import load_workout


class WorkoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def zwo(self, body, metadata=""):
        path = self.root / "join.zwo"
        path.write_text(f'<workout_file><name>JOIN test</name><sportType>bike</sportType>{metadata}<workout>{body}</workout></workout_file>')
        return str(path)

    def fit(self, steps, *, sport="cycling", file_type="workout"):
        from garmin_fit_sdk import Encoder
        encoder = Encoder()
        encoder.write_mesg({"mesg_num": 0, "type": file_type})
        encoder.write_mesg({"mesg_num": 26, "sport": sport, "wkt_name": "JOIN FIT test",
                            "num_valid_steps": len(steps)})
        for index, step in enumerate(steps):
            encoder.write_mesg({"mesg_num": 27, "message_index": index, **step})
        path = self.root / "join.fit"
        path.write_bytes(encoder.close())
        return str(path)

    def test_intervals(self):
        workout = load_workout("intervals", 200)
        self.assertEqual(workout.duration, 1800)
        self.assertEqual(workout.at(-1).watts, 110)
        self.assertEqual(workout.at(300).watts, 190)
        self.assertEqual(workout.at(480).watts, 100)
        self.assertEqual(workout.at(600).index, 3)
        self.assertEqual(workout.at(1800).index, None)
        self.assertEqual(workout.at(1800).watts, None)

    def test_zwo_ramp_intervals_range_and_free_ride(self):
        workout = load_workout(self.zwo("""
            <Warmup Duration="60" PowerLow="0.4" PowerHigh="0.8"/>
            <IntervalsT Repeat="2" OnDuration="30" OffDuration="15" OnPower="1.1" OffPower="0.5">
              <textevent timeoffset="0" message="Push"/>
            </IntervalsT>
            <SteadyState Duration="20" PowerLow="0.75" PowerHigh="0.85"/>
            <FreeRide Duration="20" FlatRoad="1"/>
            <Cooldown Duration="60" PowerLow="0.7" PowerHigh="0.3"/>
        """), 200)
        self.assertEqual(workout.name, "JOIN test")
        self.assertEqual(workout.duration, 250)
        for time, watts, index in [(0, 80, 0), (30, 120, 0), (60, 220, 1),
                                    (90, 100, 2), (105, 220, 3), (150, 160, 5),
                                    (170, None, 6), (190, 140, 7), (220, 100, 7),
                                    (250, None, None)]:
            with self.subTest(time=time):
                step = workout.at(time)
                self.assertEqual(step.watts, watts)
                self.assertEqual(step.index, index)
        self.assertEqual(workout.at(30).remaining, 30)
        self.assertTrue(workout.at(170).flat_road)
        self.assertFalse(workout.at(190).flat_road)

    def test_zwo_free_ride_terrain(self):
        workout = load_workout(self.zwo("""
            <FreeRide Duration="20" FlatRoad="0"/>
            <FreeRide Duration="20"/>
            <FreeRide Duration="20" FlatRoad="1"/>
        """), 200)
        self.assertFalse(workout.at(0).flat_road)
        self.assertFalse(workout.at(20).flat_road)
        self.assertTrue(workout.at(40).flat_road)
        self.assertFalse(workout.at(60).flat_road)

    def test_zwo_ftp_override(self):
        workout = load_workout(self.zwo('<SteadyState Duration="30" Power="1.25"/>',
                                       "<ftpOverride>100</ftpOverride>"), 250)
        self.assertEqual(workout.at(0).watts, 125)
        fallback = load_workout(self.zwo('<SteadyState Duration="30" Power="1.0"/>', "<ftpOverride/>"), 240)
        self.assertEqual(fallback.at(0).watts, 240)
        with self.assertRaises(ValueError):
            load_workout("intervals", True)

    def test_bad_zwo(self):
        for body in ('<SteadyState Duration="30" Zone="3"/>',
                     '<SteadyState Duration="0" Power="1"/>',
                     '<SteadyState Duration="30" Power="nan"/>',
                     '<SteadyState Duration="30" Power="-0.1"/>',
                     '<Unknown Duration="30"/>',
                     '<IntervalsT Repeat="100000000" OnDuration="30" OffDuration="30" OnPower="1" OffPower="1"/>'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                load_workout(self.zwo(body), 200)

    def test_invalid_encoding_and_overflowing_workout_duration(self):
        plan = self.root / "ride.zwo"
        plan.write_bytes(b'<?xml version="1.0" encoding="unknown"?><workout_file/>')
        with self.assertRaisesRegex(ValueError, "Invalid ZWO"):
            load_workout(str(plan), 200)
        with self.assertRaisesRegex(ValueError, "duration"):
            load_workout(self.zwo('<FreeRide Duration="1e308"/>' * 2), 200)

    def test_fit_binary_absolute_relative_repeat_free_ride(self):
        # Raw uint32 duration_value is milliseconds. Absolute watts have +1000.
        warmup = {"duration_type": "time", "duration_value": 60000, "target_type": "power",
                  "target_value": 0, "custom_target_value_low": 1050,
                  "custom_target_value_high": 1150, "intensity": "warmup"}
        work = {**warmup, "duration_value": 20000, "custom_target_value_low": 110,
                "custom_target_value_high": 120, "intensity": "active"}
        recovery = {**warmup, "duration_value": 10000, "custom_target_value_low": 55,
                    "custom_target_value_high": 55, "intensity": "recovery"}
        repeat = {"duration_type": "repeat_until_steps_cmplt", "duration_value": 1,
                  "target_type": "open", "target_value": 3}
        free = {"duration_type": "time", "duration_value": 40000, "target_type": "open"}
        workout = load_workout(self.fit([warmup, work, recovery, repeat, free]), 200)
        self.assertEqual(workout.name, "JOIN FIT test")
        self.assertEqual(workout.duration, 190)
        for t, watts, index in [(0, 100, 0), (60, 230, 1), (80, 110, 2),
                                (90, 230, 3), (110, 110, 4), (120, 230, 5),
                                (140, 110, 6), (150, None, 7), (190, None, None)]:
            with self.subTest(t=t):
                self.assertEqual(workout.at(t).watts, watts)
                self.assertEqual(workout.at(t).index, index)

    def test_fit_heart_rate_guidance_without_erg(self):
        base = {"duration_type": "time", "duration_value": 30000,
                "target_type": "heart_rate", "target_value": 0}
        steps = [
            {**base, "custom_target_value_low": 235, "custom_target_value_high": 250},
            {**base, "custom_target_value_low": 75, "custom_target_value_high": 85},
            {**base, "target_value": 3},
            {**base, "custom_target_value_low": 240, "custom_target_value_high": 240},
        ]
        workout = load_workout(self.fit(steps), 200)
        for t, expected in [(0, "HR 135-150 bpm"), (30, "HR 75-85 % HRmax"),
                            (60, "HR zone 3"), (90, "HR 140 bpm")]:
            with self.subTest(t=t):
                self.assertIn(expected, workout.at(t).label)
                self.assertIsNone(workout.at(t).watts)

    def test_fit_rejects_invalid_heart_rate_targets(self):
        base = {"duration_type": "time", "duration_value": 30000,
                "target_type": "heart_rate", "target_value": 0}
        for step in (base,
                     {**base, "custom_target_value_low": 80, "custom_target_value_high": 250},
                     {**base, "custom_target_value_low": 250, "custom_target_value_high": 240},
                     {**base, "target_value": 3, "custom_target_value_low": 80, "custom_target_value_high": 90},
                     {**base, "target_value": 3, "secondary_target_type": "power"}):
            with self.subTest(step=step), self.assertRaises(ValueError):
                load_workout(self.fit([step]), 200)

    def test_fit_rejects_bad_target_duration_and_file(self):
        base = {"duration_type": "time", "duration_value": 30000,
                "target_type": "power", "target_value": 3}
        for step in (base, {**base, "target_type": "speed"},
                     {**base, "duration_type": "distance"},
                     {**base, "duration_type": "repeat_until_steps_cmplt"}):
            with self.subTest(step=step), self.assertRaises(ValueError):
                load_workout(self.fit([step]), 200)
        free = {"duration_type": "time", "duration_value": 30000, "target_type": "open"}
        with self.assertRaises(ValueError):
            load_workout(self.fit([free], file_type="activity"), 200)
        with self.assertRaises(ValueError):
            load_workout(self.fit([free], sport="running"), 200)
        path = Path(self.fit([free]))
        data = path.read_bytes()
        path.write_bytes(data[:-1])
        with self.assertRaises(ValueError):
            load_workout(str(path), 200)


if __name__ == "__main__":
    unittest.main()
