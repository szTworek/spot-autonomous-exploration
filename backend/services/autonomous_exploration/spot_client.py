"""Połączenie ze Spotem: autentykacja, E-Stop, lease, power, stand, prędkość (body)."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import bosdyn.client
import bosdyn.client.lease
from bosdyn.client.estop import EstopClient, EstopEndpoint, EstopKeepAlive, MotorsOnError
from bosdyn.client.robot_command import RobotCommandBuilder, RobotCommandClient, blocking_stand

if TYPE_CHECKING:
    from bosdyn.client.robot import Robot

LOGGER = logging.getLogger(__name__)

VELOCITY_CMD_HORIZON_S = 0.6


def connect_robot(hostname: str, username: str, password: str) -> "Robot":
    """Tworzy obiekt robota, loguje danymi z konfiguracji (bez interaktywnego promptu)."""
    sdk = bosdyn.client.create_standard_sdk("AutonomousExplorationBackend")
    robot = sdk.create_robot(hostname)
    robot.authenticate(username, password)
    # Domyślne 3 s nie wystarcza przez hotspot Wi-Fi (duże opóźnienia).
    robot.time_sync.wait_for_sync(timeout_sec=15)
    return robot


def register_estop(
    robot: "Robot",
    name: str = "InzynierkaBackendEstop",
    timeout_sec: float = 5.0,
) -> EstopKeepAlive:
    """Rejestruje pojedynczy software'owy E-Stop endpoint i zwalnia go (allow).

    W trybie headless backend sam pełni rolę klienta E-Stop (brak zewnętrznego GUI).
    Zwrócony obiekt trzeba zamknąć (shutdown) przy zakończeniu sesji.
    """
    estop_client = robot.ensure_client(EstopClient.default_service_name)
    endpoint = EstopEndpoint(estop_client, name, timeout_sec)
    try:
        endpoint.force_simple_setup()
    except MotorsOnError:
        # Silniki są jeszcze włączone po poprzedniej sesji — konfiguracji E-Stopu nie wolno
        # wtedy zmieniać, więc podłączamy się do już aktywnej (ma nasz endpoint z tej samej nazwy).
        active_config = estop_client.get_config()
        endpoint.register(active_config.unique_id)
        LOGGER.info("E-Stop: silniki włączone — rejestracja w aktywnej konfiguracji.")
    keep_alive = EstopKeepAlive(endpoint)
    keep_alive.allow()
    LOGGER.info("E-Stop endpoint zarejestrowany (timeout=%.1fs).", timeout_sec)
    return keep_alive


def power_on_and_stand(robot: "Robot", command_client: RobotCommandClient, timeout_stand: float = 10.0) -> None:
    LOGGER.info('Włączanie zasilania…')
    robot.power_on(timeout_sec=20)
    if not robot.is_powered_on():
        raise RuntimeError('Nie udało się włączyć zasilania robota.')
    LOGGER.info('Komenda stand…')
    blocking_stand(command_client, timeout_sec=timeout_stand)
    LOGGER.info('Robot stoi.')


def send_velocity_body(
    command_client: RobotCommandClient,
    v_x: float,
    v_y: float,
    v_rot: float,
) -> int:
    cmd = RobotCommandBuilder.synchro_velocity_command(v_x=v_x, v_y=v_y, v_rot=v_rot)
    return command_client.robot_command(cmd, end_time_secs=time.time() + VELOCITY_CMD_HORIZON_S)


def velocity_feedback_status(command_client: RobotCommandClient, cmd_id: int) -> str:
    """Status komendy prędkości wg robota (diagnostyka, np. STATUS_PROCESSING / STATUS_COMMAND_TIMED_OUT)."""
    from bosdyn.api import basic_command_pb2

    fb = command_client.robot_command_feedback(cmd_id)
    mob = fb.feedback.synchronized_feedback.mobility_command_feedback
    return basic_command_pb2.RobotCommandFeedbackStatus.Status.Name(mob.status)


def stop_robot(command_client: RobotCommandClient) -> None:
    command_client.robot_command(RobotCommandBuilder.stop_command())
