"""No GUI or hardware. Run real DART integration tests if the optional helper is built."""

import subprocess
from unittest import TestCase, skipUnless
from unittest.mock import patch

from skydive import gazebo_lab as lab


class GazeboBoundaryTests(TestCase):
    def test_invalid_values_never_start_solver(self):
        invalid = [
            dict(seconds=0),
            dict(seconds=61),
            dict(fps=True),
            dict(fps=0),
            dict(fps=301),
            dict(height=lab.RADIUS - 0.01),
            dict(gravity=-1),
            dict(vertical_velocity=float("inf")),
            dict(velocity=float("nan")),
            dict(velocity="4"),
            dict(x0=None),
        ]
        with patch.object(lab.subprocess, "run") as run:
            for options in invalid:
                with (
                    self.subTest(options=options),
                    self.assertRaisesRegex(ValueError, "invalid_gazebo_parameters"),
                ):
                    lab.simulate(**options)
            run.assert_not_called()

    def test_missing_engine_never_falls_back(self):
        with patch.object(lab, "available", return_value=False), patch.object(lab.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "gazebo_not_installed"):
                lab.simulate()
            run.assert_not_called()

    def test_rejects_corrupt_or_incomplete_streams(self):
        initial = b"0 -2 0 1.5\n"
        with patch.object(lab, "available", return_value=True), patch.object(lab.subprocess, "run") as run:
            for data in (
                initial,
                initial + b"1 nan 0 0\n",
                initial + b"2 2 0 1.5\n",
                initial + b"1 2 0 1.5 extra\n",
            ):
                run.return_value = subprocess.CompletedProcess([], 0, stdout=data)
                with self.assertRaisesRegex(RuntimeError, "gazebo_simulation_failed"):
                    lab.simulate(seconds=1, fps=1)
            run.side_effect = subprocess.TimeoutExpired("runner", 1)
            with self.assertRaisesRegex(RuntimeError, "gazebo_simulation_failed"):
                lab.simulate()


@skipUnless(lab.available(), "build the optional Gazebo Physics 8 runner")
class GazeboDynamicsTests(TestCase):
    def test_real_ball_flight_contact_and_roll(self):
        poses = lab.simulate(seconds=2, fps=60)
        self.assertEqual(len(poses), 121)
        self.assertEqual(poses[0], dict(t=0, x=-2, y=0, z=1.5))
        self.assertEqual(poses[-1]["t"], 2)
        self.assertAlmostEqual(poses[30]["z"], 1.5 + 3.6 * 0.5 - 9.81 * 0.5**2 / 2, delta=0.004)
        self.assertAlmostEqual(poses[60]["x"], 2.0, delta=0.0001)
        self.assertTrue(all(a["t"] < b["t"] for a, b in zip(poses, poses[1:])))
        self.assertGreater(max(p["z"] for p in poses), 2.15)
        self.assertGreater(min(p["z"] for p in poses), lab.RADIUS - 0.01)
        self.assertAlmostEqual(poses[-1]["z"], lab.RADIUS, delta=0.005)
        # Friction at contact reduces the horizontal speed of the rolling sphere.
        self.assertGreater(poses[-1]["x"], 2.0)
        self.assertLess(poses[-1]["x"], 6.0)

    def test_real_zero_gravity_and_nondefault_initial_state(self):
        poses = lab.simulate(
            seconds=0.5, fps=40, height=3, velocity=-2, x0=1, gravity=0, vertical_velocity=0
        )
        self.assertEqual(len(poses), 21)
        for point in poses:
            self.assertAlmostEqual(point["x"], 1 - 2 * point["t"], delta=0.0001)
            self.assertAlmostEqual(point["z"], 3.0, places=6)
