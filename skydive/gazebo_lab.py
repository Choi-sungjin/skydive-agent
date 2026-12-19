"""Offline Gazebo Physics 8 / DART projectile sandbox, metres and seconds.

On Apple Silicon with Xcode Command Line Tools, install the optional native
dependencies under this checkout, then compile the short-lived pose runner:

    micromamba create -p "$PWD/.build/gz-lab/env" -c conda-forge --override-channels \
        --no-rc -y libgz-physics8=8.5.1 dartsim-cpp=6.19.5 eigen=5.0.1
    python3 -m skydive.gazebo_lab --build
    python3 -m skydive.gazebo_lab

No ROS, transport service, display or physical hardware is accessed. The fixed
SDF world is compiled into the runner, never supplied by an agent.
"""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

RADIUS = 0.15
ENGINE = "Gazebo Physics 8 / DART"
ROOT = Path(__file__).resolve().parents[1] / ".build/gz-lab"
ENV = ROOT / "env"
PLUGIN = ENV / "lib/libgz-physics8-dartsim-plugin.dylib"
RUNNER = ROOT / "runner"


def available():
    """Check the optional local installation without starting any process."""
    return PLUGIN.is_file() and RUNNER.is_file() and os.access(RUNNER, os.X_OK)


def _bounded(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError("invalid_gazebo_parameters")
    return float(value)


def simulate(
    seconds=4.0, fps=30, *, velocity=4.0, height=1.5, gravity=9.81, vertical_velocity=3.6, x0=-2.0
):
    """Return Gazebo centre poses as t,x,y,z dictionaries, including both endpoints.

    Gravity is a positive downward magnitude. The frame count rounds duration
    times fps to the nearest integer, then adds the initial sample at t=0.
    """
    seconds = _bounded(seconds, 0.001, 60)
    count = max(1, round(seconds * _bounded(fps, 1, 300)))
    params = (
        count,
        seconds,
        _bounded(x0, -100, 100),
        _bounded(height, RADIUS, 100),
        _bounded(velocity, -50, 50),
        _bounded(vertical_velocity, -50, 50),
        _bounded(gravity, 0, 50),
    )
    if not available():
        raise RuntimeError("gazebo_not_installed")
    try:
        with TemporaryDirectory(dir=ROOT) as work:
            proc = subprocess.run(
                [RUNNER],
                cwd=work,
                env={"HOME": work, "PATH": "/usr/bin:/bin"},
                input=(" ".join(map(str, params)) + "\n").encode("ascii"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=35,
                check=True,
            )
        rows = proc.stdout.splitlines()
        if len(rows) != count + 1:
            raise ValueError
        poses = []
        for i, row in enumerate(rows):
            index, x, y, z = row.split()
            xyz = tuple(map(float, (x, y, z)))
            if int(index) != i or not all(math.isfinite(v) for v in xyz):
                raise ValueError
            poses.append(dict(t=seconds * i / count, x=xyz[0], y=xyz[1], z=xyz[2]))
        return poses
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("gazebo_simulation_failed") from None


def build():
    """Build only against this checkout's installed native Gazebo libraries."""
    if not PLUGIN.is_file():
        raise RuntimeError("gazebo_dependencies_missing")
    include = ENV / "include"
    library = ENV / "lib"
    folders = [
        "eigen3",
        "gz/physics8",
        "gz/math8",
        "gz/plugin3",
        "gz/utils3",
        "gz/sdformat15",
        "gz/common6",
        ".",
    ]
    with TemporaryDirectory(dir=ROOT) as work:
        out = Path(work) / "runner"
        subprocess.run(
            [
                "/usr/bin/clang++",
                "-std=c++17",
                "-O1",
                *("-I" + str(include / f) for f in folders),
                "-DPLUGIN_PATH=" + json.dumps(str(PLUGIN), ensure_ascii=False),
                "-x",
                "c++",
                "-",
                "-L" + str(library),
                "-lgz-physics8",
                "-lgz-plugin3-loader",
                "-lgz-plugin3",
                "-lsdformat15",
                "-lgz-math8",
                "-Xlinker",
                "-rpath",
                "-Xlinker",
                str(library),
                "-o",
                str(out),
            ],
            cwd=work,
            input=_SOURCE.encode(),
            check=True,
            timeout=120,
        )
        os.replace(out, RUNNER)


_SOURCE = r"""
#include <chrono>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <gz/plugin/Loader.hh>
#include <gz/physics/FindFeatures.hh>
#include <gz/physics/ForwardStep.hh>
#include <gz/physics/FreeGroup.hh>
#include <gz/physics/GetEntities.hh>
#include <gz/physics/RequestEngine.hh>
#include <gz/physics/sdf/ConstructWorld.hh>
#include <sdf/Root.hh>
#include <sdf/World.hh>

namespace p = gz::physics;
struct Flight : p::FeatureList<p::sdf::ConstructSdfWorld, p::GetModelFromWorld,
    p::FindFreeGroupFeature, p::SetFreeGroupWorldVelocity, p::FreeGroupFrameSemantics,
    p::ForwardStep> {};

int main() {
    int samples;
    double seconds, x0, height, vx, vz, gravity;
    if (!(std::cin >> samples >> seconds >> x0 >> height >> vx >> vz >> gravity)
        || samples < 1 || samples > 18000 || !(seconds > 0 && seconds <= 60)) return 1;
    gz::plugin::Loader loader;
    if (loader.LoadLib(PLUGIN_PATH).empty()) return 2;
    const auto plugins = p::FindFeatures3d<Flight>::From(loader);
    if (plugins.empty()) return 3;
    auto plugin = loader.Instantiate(*plugins.begin());
    auto engine = p::RequestEngine3d<Flight>::From(plugin);
    if (!engine) return 4;
    std::ostringstream xml;
    xml << std::setprecision(17)
        << "<sdf version='1.10'><world name='flight'><gravity>0 0 " << -gravity
        << "</gravity><model name='floor'><static>true</static><pose>0 0 -0.1 0 0 0</pose>"
           "<link name='base'><collision name='ground'><geometry><box><size>10000 10000 0.2</size>"
           "</box></geometry></collision></link></model>"
           "<model name='ball'><pose>" << x0 << " 0 " << height << " 0 0 0</pose>"
           "<link name='sphere'><inertial><mass>1</mass><inertia><ixx>0.009</ixx>"
           "<iyy>0.009</iyy><izz>0.009</izz></inertia></inertial>"
           "<collision name='ball_shape'><geometry><sphere><radius>0.15</radius></sphere>"
           "</geometry></collision></link></model></world></sdf>";
    sdf::Root root;
    if (!root.LoadSdfString(xml.str()).empty() || !root.WorldByIndex(0)) return 5;
    auto world = engine->ConstructWorld(*root.WorldByIndex(0));
    if (!world) return 6;
    auto body = world->GetModel("ball");
    if (!body) return 7;
    auto ball = body->FindFreeGroup();
    if (!ball) return 8;
    ball->SetWorldLinearVelocity(Eigen::Vector3d(vx, 0, vz));
    p::ForwardStep::Input input;
    p::ForwardStep::Output output;
    p::ForwardStep::State state;
    auto &step = input.Get<std::chrono::steady_clock::duration>();
    const int subdivisions = std::max(1, int(std::ceil(seconds * 1000 / samples)));
    step = std::chrono::nanoseconds(std::llround(1e9 * seconds / (samples * subdivisions)));
    std::cout << std::setprecision(15);
    for (int i = 0; i <= samples; ++i) {
        if (i) for (int j = 0; j < subdivisions; ++j) world->Step(output, state, input);
        const Eigen::Vector3d q = ball->FrameDataRelativeToWorld().pose.translation();
        std::cout << i << ' ' << q[0] << ' ' << q[1] << ' ' << q[2] << '\n';
    }
}
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="compile the local helper before running")
    if parser.parse_args().build:
        build()
    poses = simulate()
    print(
        json.dumps(
            dict(
                engine=ENGINE,
                samples=len(poses),
                initial=poses[0],
                at_one_second=poses[30],
                final=poses[-1],
            ),
            allow_nan=False,
        )
    )
