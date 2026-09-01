"""Minimalny wariant przykładu external/spot-sdk/python/examples/hello_spot.

Backend uruchamia go headless: bez wyświetlania/zapisywania obrazu, z logowaniem przez .env,
software E-Stop i zwolnieniem lease po zakończeniu.
"""

from __future__ import annotations

import logging
import threading
import time

import bosdyn.client
import bosdyn.client.lease
import bosdyn.client.util
import bosdyn.geometry
from bosdyn.api import trajectory_pb2
from bosdyn.api.spot import robot_command_pb2 as spot_command_pb2
from bosdyn.client import math_helpers
from bosdyn.client.frame_helpers import GRAV_ALIGNED_BODY_FRAME_NAME, ODOM_FRAME_NAME, get_a_tform_b
from bosdyn.client.image import ImageClient
from bosdyn.client.lease import LeaseClient, LeaseKeepAlive
from bosdyn.client.robot_command import RobotCommandBuilder, RobotCommandClient, blocking_stand
from bosdyn.client.robot_state import RobotStateClient
from bosdyn.util import seconds_to_duration

from services.autonomous_exploration.spot_client import connect_robot, register_estop

LOGGER = logging.getLogger(__name__)

_HELLO_SPOT_LOCK = threading.Lock()


class HelloSpotAlreadyRunningError(RuntimeError):
    """Próba uruchomienia hello spot, gdy poprzednie wywołanie nadal trwa."""


def run_hello_spot(
    hostname: str,
    username: str,
    password: str,
    estop_name: str,
    estop_timeout_sec: float,
    verbose: bool = False,
) -> dict:
    """Uruchamia krótki scenariusz hello_spot i zwraca podsumowanie."""
    if not (hostname and username and password):
        raise RuntimeError("Brak danych logowania do Spota (SPOT_HOSTNAME/SPOT_USERNAME/SPOT_PASSWORD).")

    if not _HELLO_SPOT_LOCK.acquire(blocking=False):
        raise HelloSpotAlreadyRunningError("Hello Spot już trwa.")

    estop_keep_alive = None
    try:
        bosdyn.client.util.setup_logging(verbose)

        robot = connect_robot(hostname, username, password)
        estop_keep_alive = register_estop(robot, name=estop_name, timeout_sec=estop_timeout_sec)

        robot_state_client = robot.ensure_client(RobotStateClient.default_service_name)
        lease_client = robot.ensure_client(LeaseClient.default_service_name)
        command_client = robot.ensure_client(RobotCommandClient.default_service_name)

        with LeaseKeepAlive(lease_client, must_acquire=True, return_at_exit=True):
            LOGGER.info("Hello Spot: power on.")
            robot.power_on(timeout_sec=20)
            if not robot.is_powered_on():
                raise RuntimeError("Robot power on failed.")

            LOGGER.info("Hello Spot: stand.")
            blocking_stand(command_client, timeout_sec=10)
            time.sleep(1.0)

            robot_state = robot_state_client.get_robot_state()

            footprint_R_body = bosdyn.geometry.EulerZXY(yaw=0.4, roll=0.0, pitch=0.0)
            command_client.robot_command(
                RobotCommandBuilder.synchro_stand_command(footprint_R_body=footprint_R_body)
            )
            time.sleep(2.0)

            odom_T_flat_body = get_a_tform_b(
                robot_state.kinematic_state.transforms_snapshot,
                ODOM_FRAME_NAME,
                GRAV_ALIGNED_BODY_FRAME_NAME,
            )
            if odom_T_flat_body is None:
                raise RuntimeError("Brak transformacji odom<-flat_body.")

            traj = trajectory_pb2.SE3Trajectory(
                points=[
                    trajectory_pb2.SE3TrajectoryPoint(
                        pose=(odom_T_flat_body * math_helpers.SE3Pose(
                            x=0.075, y=0.0, z=0.0, rot=math_helpers.Quat()
                        )).to_proto(),
                        time_since_reference=seconds_to_duration(2.0),
                    ),
                    trajectory_pb2.SE3TrajectoryPoint(
                        pose=(odom_T_flat_body * math_helpers.SE3Pose(
                            x=0.0,
                            y=0.0,
                            z=0.0,
                            rot=math_helpers.Quat(w=0.9848, x=0.0, y=0.1736, z=0.0),
                        )).to_proto(),
                        time_since_reference=seconds_to_duration(4.0),
                    ),
                    trajectory_pb2.SE3TrajectoryPoint(
                        pose=(odom_T_flat_body * math_helpers.SE3Pose(
                            x=0.0, y=0.0, z=0.0, rot=math_helpers.Quat()
                        )).to_proto(),
                        time_since_reference=seconds_to_duration(6.0),
                    ),
                ]
            )
            body_control = spot_command_pb2.BodyControlParams(
                body_pose=spot_command_pb2.BodyControlParams.BodyPose(
                    root_frame_name=ODOM_FRAME_NAME,
                    base_offset_rt_root=traj,
                )
            )
            blocking_stand(
                command_client,
                timeout_sec=10,
                params=spot_command_pb2.MobilityParams(body_control=body_control),
            )

            image_client = robot.ensure_client(ImageClient.default_service_name)
            sources = [source.name for source in image_client.list_image_sources()]
            image_response = image_client.get_image_from_sources(["frontleft_fisheye_image"])

            comment = "HelloSpot from Inzynierka backend."
            robot.operator_comment(comment)

            LOGGER.info("Hello Spot: safe power off.")
            robot.power_off(cut_immediately=False, timeout_sec=20)
            if robot.is_powered_on():
                raise RuntimeError("Robot power off failed.")

        return {
            "ok": True,
            "message": "Hello Spot wykonany.",
            "image_sources_count": len(sources),
            "captured_image_bytes": len(image_response[0].shot.image.data) if image_response else 0,
        }
    finally:
        if estop_keep_alive is not None:
            estop_keep_alive.shutdown()
        _HELLO_SPOT_LOCK.release()
