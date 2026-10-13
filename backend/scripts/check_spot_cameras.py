"""Diagnostyka kamer Spota: jakie źródła obrazu są dostępne i co faktycznie zwracają.

Samodzielny skrypt (jeden plik). Łączy się z robotem tak jak backend (dane logowania z .env),
ale NIE bierze lease, NIE rejestruje E-Stopu i NIE włącza zasilania — wyłącznie odczyt:

  1. informacje o robocie + lista usług (directory),
  2. każda usługa obrazu (ImageService, także Spot CAM i payloady): źródła z kalibracją
     (model kamery, rozmiar, FOV, depth_scale, obsługiwane formaty),
  3. próbne zdjęcie z każdego źródła (format domyślny + próba PIXEL_FORMAT_RGB_U8),
     zapis plików, statystyki głębi, poza sensora względem odom/body, wysokość nad ziemią,
  4. pary depth_in_visual_frame <-> obraz wizualny: czy są wyrównane piksel w piksel,
  5. usługa Ray Cast: każdy typ przecięcia osobno, w ramkach body / odom / kamery.

Uruchomienie (z katalogu backend/, w środowisku z bosdyn-client):
    python scripts/check_spot_cameras.py
    python scripts/check_spot_cameras.py --hostname 192.168.80.3 --username user --password ...

Wynik: podsumowanie w konsoli + katalog spot_camera_check/<czas>/ ze zdjęciami, plikami
<źródło>.response.pb (pełny ImageResponse: kalibracja + transforms_snapshot — do testów
projekcji offline) oraz report.json.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
import struct
import sys
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

import bosdyn.client
from bosdyn.api import image_pb2, ray_cast_pb2, robot_state_pb2
from bosdyn.client.frame_helpers import (
    BODY_FRAME_NAME,
    GROUND_PLANE_FRAME_NAME,
    ODOM_FRAME_NAME,
    get_a_tform_b,
)
from bosdyn.client.image import ImageClient, build_image_request
from bosdyn.client.ray_cast import RayCastClient
from bosdyn.client.robot_state import RobotStateClient

BACKEND_DIR = Path(__file__).resolve().parents[1]

PixelFormat = image_pb2.Image.PixelFormat
ImageFormat = image_pb2.Image.Format

# Typ danych i liczba kanałów dla obrazów w formacie RAW.
_RAW_LAYOUT = {
    PixelFormat.Value("PIXEL_FORMAT_GREYSCALE_U8"): (np.uint8, 1),
    PixelFormat.Value("PIXEL_FORMAT_RGB_U8"): (np.uint8, 3),
    PixelFormat.Value("PIXEL_FORMAT_RGBA_U8"): (np.uint8, 4),
    PixelFormat.Value("PIXEL_FORMAT_DEPTH_U16"): (np.uint16, 1),
    PixelFormat.Value("PIXEL_FORMAT_GREYSCALE_U16"): (np.uint16, 1),
}

# Zakres głębi na podglądzie PNG (bliżej = jaśniej).
_PREVIEW_MAX_DEPTH_M = 5.0


# --- Konfiguracja / połączenie ---


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_credentials(args: argparse.Namespace) -> tuple[str, str, str]:
    """Priorytet jak w backendzie: argumenty CLI > zmienne środowiskowe > plik .env."""
    file_values = _read_env_file(BACKEND_DIR / ".env")
    file_values.update(_read_env_file(Path.cwd() / ".env"))

    def pick(cli_value: Optional[str], key: str) -> str:
        return cli_value or os.environ.get(key) or file_values.get(key, "")

    return (
        pick(args.hostname, "SPOT_HOSTNAME"),
        pick(args.username, "SPOT_USERNAME"),
        pick(args.password, "SPOT_PASSWORD"),
    )


def connect(hostname: str, username: str, password: str):
    sdk = bosdyn.client.create_standard_sdk("SpotCameraCheck")
    robot = sdk.create_robot(hostname)
    robot.authenticate(username, password)
    try:
        robot.time_sync.wait_for_sync()
    except Exception as exc:  # noqa: BLE001 - obrazy działają bez time sync
        print(f"  ! time sync failed ({_err(exc)}), continuing")
    return robot


# --- Pomocnicze ---


def _err(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    first = lines[0] if lines else ""
    # Błędy bosdyn mają już nazwę typu w treści ("... (UnknownFrameError): ...").
    if type(exc).__name__ in first:
        return first[:200]
    return f"{type(exc).__name__}: {first}"[:200]


def _enum_name(enum: Any, value: int) -> str:
    try:
        return enum.Name(value)
    except ValueError:
        return str(value)


def _short(name: Optional[str]) -> str:
    if not name:
        return "-"
    return name.replace("PIXEL_FORMAT_", "").replace("FORMAT_", "").replace("IMAGE_TYPE_", "")


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def _tform(snapshot: Any, frame_a: str, frame_b: str):
    try:
        return get_a_tform_b(snapshot, frame_a, frame_b)
    except Exception:  # noqa: BLE001 - brak ramki = brak transformacji
        return None


def _pose_dict(pose: Any) -> dict:
    return {
        "x": round(pose.x, 4),
        "y": round(pose.y, 4),
        "z": round(pose.z, 4),
        "roll_deg": round(math.degrees(pose.rot.to_roll()), 2),
        "pitch_deg": round(math.degrees(pose.rot.to_pitch()), 2),
        "yaw_deg": round(math.degrees(pose.rot.to_yaw()), 2),
    }


# --- Zapis obrazów (PNG bez OpenCV/PIL) ---


def write_png(path: Path, array: np.ndarray) -> None:
    """Minimalny zapis PNG: 8/16 bit, skala szarości lub RGB."""
    array = np.ascontiguousarray(array)
    height, width = array.shape[:2]
    channels = 1 if array.ndim == 2 else array.shape[2]
    color_type = {1: 0, 3: 2}[channels]
    bit_depth = 16 if array.dtype == np.uint16 else 8
    rows = array.astype(">u2" if bit_depth == 16 else np.uint8).reshape(height, -1)
    raw = b"".join(b"\x00" + row.tobytes() for row in rows)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def raw_array(response: Any) -> Optional[np.ndarray]:
    image = response.shot.image
    if image.format != ImageFormat.Value("FORMAT_RAW"):
        return None
    dtype, channels = _RAW_LAYOUT.get(image.pixel_format, (None, 0))
    if dtype is None:
        return None
    array = np.frombuffer(image.data, dtype=dtype)
    if array.size != image.rows * image.cols * channels:
        return None
    if channels == 1:
        return array.reshape(image.rows, image.cols)
    return array.reshape(image.rows, image.cols, channels)


def _depth_preview(array: np.ndarray, depth_scale: float) -> np.ndarray:
    valid = (array > 0) & (array < np.iinfo(np.uint16).max)
    if depth_scale > 0:
        meters = array.astype(np.float32) / depth_scale
        brightness = 1.0 - np.clip(meters / _PREVIEW_MAX_DEPTH_M, 0.0, 1.0)
    else:
        brightness = array.astype(np.float32) / max(1.0, float(array.max()))
    return np.where(valid, 30 + 225 * brightness, 0).astype(np.uint8)


def save_image(response: Any, out_dir: Path, stem: str) -> list[str]:
    image = response.shot.image
    if image.format == ImageFormat.Value("FORMAT_JPEG"):
        name = f"{stem}.jpg"
        (out_dir / name).write_bytes(image.data)
        return [name]

    array = raw_array(response)
    if array is None:
        name = f"{stem}.bin"
        (out_dir / name).write_bytes(image.data)
        return [name]

    if array.dtype == np.uint16:
        # Surowe wartości 16-bit (bezstratnie) + podgląd 8-bit do obejrzenia.
        write_png(out_dir / f"{stem}.png", array)
        write_png(out_dir / f"{stem}_preview.png", _depth_preview(array, response.source.depth_scale))
        return [f"{stem}.png", f"{stem}_preview.png"]

    if array.ndim == 3 and array.shape[2] == 4:
        array = array[:, :, :3]
    write_png(out_dir / f"{stem}.png", array)
    return [f"{stem}.png"]


def depth_stats(response: Any) -> Optional[dict]:
    array = raw_array(response)
    if array is None or array.dtype != np.uint16:
        return None
    scale = float(response.source.depth_scale) or 1000.0
    valid = (array > 0) & (array < np.iinfo(np.uint16).max)
    stats: dict[str, Any] = {"depth_scale": scale, "valid_fraction": round(float(valid.mean()), 3)}
    if valid.any():
        meters = array[valid].astype(np.float64) / scale
        stats.update(
            min_m=round(float(meters.min()), 3),
            median_m=round(float(np.median(meters)), 3),
            p95_m=round(float(np.percentile(meters, 95)), 3),
            max_m=round(float(meters.max()), 3),
        )
    return stats


# --- Źródła obrazu ---


def _camera_model_name(source: Any) -> Optional[str]:
    try:
        return source.WhichOneof("camera_models")
    except ValueError:
        # Starsze protokoły bez oneof camera_models.
        return "pinhole" if source.HasField("pinhole") else None


def _intrinsics(source: Any, model: Optional[str]) -> Optional[dict]:
    extra: dict[str, float] = {}
    if model == "pinhole":
        base = source.pinhole.intrinsics
    elif model == "pinhole_brown_conrady":
        intr = source.pinhole_brown_conrady.intrinsics
        base = intr.pinhole_intrinsics
        extra = {k: round(getattr(intr, k), 6) for k in ("k1", "k2", "p1", "p2", "k3")}
    elif model == "kannala_brandt":
        intr = source.kannala_brandt.intrinsics
        base = intr.pinhole_intrinsics
        extra = {k: round(getattr(intr, k), 6) for k in ("k1", "k2", "k3", "k4")}
    else:
        return None

    result = {
        "fx": round(base.focal_length.x, 3),
        "fy": round(base.focal_length.y, 3),
        "cx": round(base.principal_point.x, 3),
        "cy": round(base.principal_point.y, 3),
        "skew_x": round(base.skew.x, 6),
        "skew_y": round(base.skew.y, 6),
        **extra,
    }
    if base.focal_length.x > 0 and base.focal_length.y > 0 and source.cols and source.rows:
        # Przybliżony FOV z modelu pinhole (dla kannala_brandt rzeczywisty FOV jest większy).
        result["hfov_deg"] = round(math.degrees(2 * math.atan(source.cols / (2 * base.focal_length.x))), 1)
        result["vfov_deg"] = round(math.degrees(2 * math.atan(source.rows / (2 * base.focal_length.y))), 1)
    return result


def describe_source(source: Any) -> dict:
    model = _camera_model_name(source)
    try:
        has_custom_params = source.HasField("custom_params")
    except ValueError:
        has_custom_params = False
    return {
        "name": source.name,
        "image_type": _enum_name(image_pb2.ImageSource.ImageType, source.image_type),
        "rows": source.rows,
        "cols": source.cols,
        "depth_scale": source.depth_scale or None,
        "camera_model": model,
        "intrinsics": _intrinsics(source, model),
        "pixel_formats": [_enum_name(PixelFormat, f) for f in source.pixel_formats],
        "image_formats": [_enum_name(ImageFormat, f) for f in source.image_formats],
        "has_custom_params": has_custom_params,
    }


def sensor_geometry(shot: Any, ground_tform_body: Any) -> dict:
    snapshot = shot.transforms_snapshot
    sensor = shot.frame_name_image_sensor
    geometry: dict[str, Any] = {
        "frames_in_snapshot": sorted(snapshot.child_to_parent_edge_map.keys()),
    }
    odom_tform_sensor = _tform(snapshot, ODOM_FRAME_NAME, sensor)
    body_tform_sensor = _tform(snapshot, BODY_FRAME_NAME, sensor)
    geometry["odom_tform_sensor"] = _pose_dict(odom_tform_sensor) if odom_tform_sensor else None
    geometry["body_tform_sensor"] = _pose_dict(body_tform_sensor) if body_tform_sensor else None

    if body_tform_sensor is not None:
        # Oś optyczna (z kamery) wyrażona w body: azymut 0 = przód, +90 = lewo; elewacja < 0 = w dół.
        ax, ay, az = body_tform_sensor.rot.transform_point(0.0, 0.0, 1.0)
        geometry["optical_axis_in_body"] = {
            "azimuth_deg": round(math.degrees(math.atan2(ay, ax)), 1),
            "elevation_deg": round(math.degrees(math.atan2(az, math.hypot(ax, ay))), 1),
        }
        if ground_tform_body is not None:
            geometry["sensor_height_above_ground_m"] = round((ground_tform_body * body_tform_sensor).z, 3)
    return geometry


def capture(
    client: ImageClient,
    service: str,
    source_name: str,
    out_dir: Path,
    timeout: float,
    ground_tform_body: Any,
    pixel_format: Optional[int] = None,
    tag: str = "",
) -> dict:
    request = build_image_request(source_name, quality_percent=90, pixel_format=pixel_format)
    started = time.perf_counter()
    try:
        response = client.get_image([request], timeout=timeout)[0]
    except Exception as exc:  # noqa: BLE001 - raportujemy błąd źródła i idziemy dalej
        return {"ok": False, "error": _err(exc)}

    shot = response.shot
    image = shot.image
    result: dict[str, Any] = {
        "ok": True,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "format": _enum_name(ImageFormat, image.format),
        "pixel_format": _enum_name(PixelFormat, image.pixel_format),
        "rows": image.rows,
        "cols": image.cols,
        "bytes": len(image.data),
        "acquisition_time": shot.acquisition_time.ToJsonString(),
        "frame_name_image_sensor": shot.frame_name_image_sensor,
    }
    result.update(sensor_geometry(shot, ground_tform_body))

    # Pliki z domyślnej usługi "image" bez prefiksu; inne usługi (np. spot-cam-image) z prefiksem.
    prefix = "" if service == ImageClient.default_service_name else f"{service}__"
    stem = _safe(f"{prefix}{source_name}{tag}")
    (out_dir / f"{stem}.response.pb").write_bytes(response.SerializeToString())
    try:
        result["files"] = [f"{stem}.response.pb", *save_image(response, out_dir, stem)]
    except Exception as exc:  # noqa: BLE001 - zapis podglądu nie może przerwać diagnostyki
        result["files"] = [f"{stem}.response.pb"]
        result["save_error"] = _err(exc)
    result["depth"] = depth_stats(response)
    return result


# --- Pary głębia <-> obraz wizualny ---


def _visual_for_depth(depth_name: str) -> Optional[str]:
    if depth_name.endswith("_depth_in_visual_frame"):
        return depth_name[: -len("_depth_in_visual_frame")] + "_fisheye_image"
    if depth_name == "hand_depth_in_hand_color_frame":
        return "hand_color_image"
    return None


def check_pairs(sources: list[dict], clients: dict[str, ImageClient], timeout: float) -> list[dict]:
    by_key = {(entry["service"], entry["name"]): entry for entry in sources}
    results = []
    for (service, depth_name), depth_entry in sorted(by_key.items()):
        visual_name = _visual_for_depth(depth_name)
        if visual_name is None or (service, visual_name) not in by_key:
            continue
        visual_entry = by_key[(service, visual_name)]

        same_size = (visual_entry["rows"], visual_entry["cols"]) == (depth_entry["rows"], depth_entry["cols"])
        vi, di = visual_entry["intrinsics"], depth_entry["intrinsics"]
        intrinsics_diff = (
            max(abs(vi[k] - di[k]) for k in ("fx", "fy", "cx", "cy")) if vi and di else None
        )
        result: dict[str, Any] = {
            "service": service,
            "visual": visual_name,
            "depth": depth_name,
            "same_size": same_size,
            "intrinsics_max_diff_px": round(intrinsics_diff, 4) if intrinsics_diff is not None else None,
        }

        # Oba obrazy w jednym żądaniu — tak będzie działał docelowy pipeline projekcji.
        visual_format = (
            PixelFormat.Value("PIXEL_FORMAT_RGB_U8")
            if "PIXEL_FORMAT_RGB_U8" in visual_entry["pixel_formats"]
            else None
        )
        try:
            visual_resp, depth_resp = clients[service].get_image(
                [
                    build_image_request(visual_name, quality_percent=90, pixel_format=visual_format),
                    build_image_request(depth_name),
                ],
                timeout=timeout,
            )
            dt_ns = abs(
                visual_resp.shot.acquisition_time.ToNanoseconds()
                - depth_resp.shot.acquisition_time.ToNanoseconds()
            )
            result["joint_capture_dt_ms"] = round(dt_ns / 1e6, 2)
            result["sensor_frames"] = [
                visual_resp.shot.frame_name_image_sensor,
                depth_resp.shot.frame_name_image_sensor,
            ]
            result["same_sensor_frame"] = len(set(result["sensor_frames"])) == 1
        except Exception as exc:  # noqa: BLE001
            result["joint_capture_error"] = _err(exc)

        result["aligned"] = bool(same_size and intrinsics_diff is not None and intrinsics_diff < 1.0)
        results.append(result)
    return results


# --- Ray Cast ---


def check_ray_cast(robot: Any, state_client: RobotStateClient, camera_frame: Optional[str], timeout: float) -> dict:
    try:
        client = robot.ensure_client(RayCastClient.default_service_name)
        snapshot = state_client.get_robot_state().kinematic_state.transforms_snapshot
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "error": _err(exc)}

    # Promień z korpusu: do przodu i w dół pod 45° (jak w przykładzie SDK cast_single_ray).
    tests: list[tuple[str, tuple, tuple]] = [("body", (0.0, 0.0, 0.0), (1.0, 0.0, -1.0))]
    odom_tform_body = _tform(snapshot, ODOM_FRAME_NAME, BODY_FRAME_NAME)
    if odom_tform_body is not None:
        direction = odom_tform_body.rot.transform_point(1.0, 0.0, -1.0)
        tests.append(("odom", (odom_tform_body.x, odom_tform_body.y, odom_tform_body.z), tuple(direction)))
    if camera_frame:
        # Wzdłuż osi optycznej kamery — czy usługa zna ramki kamer?
        tests.append((camera_frame, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0)))

    intersection_types = [
        (name, value)
        for name, value in ray_cast_pb2.RayIntersection.Type.items()
        if name != "TYPE_UNKNOWN"
    ]
    results: dict[str, Any] = {"available": True, "tests": []}
    for frame, origin, direction in tests:
        test: dict[str, Any] = {"frame": frame, "origin": origin, "direction": direction, "types": {}}
        for type_name, type_value in intersection_types:
            try:
                response = client.raycast(
                    [float(v) for v in origin],
                    [float(v) for v in direction],
                    [type_value],
                    frame_name=frame,
                    timeout=timeout,
                )
            except Exception as exc:  # noqa: BLE001
                test["types"][type_name] = {"ok": False, "error": _err(exc)}
                continue
            test["types"][type_name] = {
                "ok": True,
                "hit_frame": response.hit_frame_name,
                "hits": [
                    {
                        "type": _enum_name(ray_cast_pb2.RayIntersection.Type, hit.type),
                        "distance_m": round(hit.distance_meters, 3),
                        "position": [
                            round(hit.hit_position_in_hit_frame.x, 3),
                            round(hit.hit_position_in_hit_frame.y, 3),
                            round(hit.hit_position_in_hit_frame.z, 3),
                        ],
                    }
                    for hit in response.hits
                ],
            }
        results["tests"].append(test)
    return results


# --- Robot ---


def robot_info(robot: Any, state_client: RobotStateClient) -> tuple[dict, Any]:
    info: dict[str, Any] = {"bosdyn_client_version": importlib.metadata.version("bosdyn-client")}
    try:
        robot_id = robot.get_id()
        version = robot_id.software_release.version
        info.update(
            serial_number=robot_id.serial_number,
            nickname=robot_id.nickname,
            species=robot_id.species,
            software_version=f"{version.major_version}.{version.minor_version}.{version.patch_level}",
        )
    except Exception as exc:  # noqa: BLE001
        info["id_error"] = _err(exc)
    try:
        info["has_arm"] = bool(robot.has_arm())
    except Exception as exc:  # noqa: BLE001
        info["has_arm_error"] = _err(exc)

    ground_tform_body = None
    try:
        state = state_client.get_robot_state()
        info["motor_power_state"] = _enum_name(
            robot_state_pb2.PowerState.MotorPowerState, state.power_state.motor_power_state
        )
        snapshot = state.kinematic_state.transforms_snapshot
        ground_tform_body = _tform(snapshot, GROUND_PLANE_FRAME_NAME, BODY_FRAME_NAME)
        info["body_height_above_ground_m"] = round(ground_tform_body.z, 3) if ground_tform_body else None
    except Exception as exc:  # noqa: BLE001
        info["robot_state_error"] = _err(exc)
    return info, ground_tform_body


# --- Wypisywanie ---


def print_source(entry: dict) -> None:
    intr = entry["intrinsics"] or {}
    fov = f" fov~{intr['hfov_deg']}x{intr['vfov_deg']} deg" if "hfov_deg" in intr else ""
    print(
        f"  - {entry['name']}  [{_short(entry['image_type'])}] {entry['cols']}x{entry['rows']}"
        f"  model={entry['camera_model']}{fov}"
    )
    if intr:
        print(f"      fx={intr['fx']} fy={intr['fy']} cx={intr['cx']} cy={intr['cy']}")
    print(f"      pixel formats: {', '.join(_short(f) for f in entry['pixel_formats']) or '-'}"
          f" | image formats: {', '.join(_short(f) for f in entry['image_formats']) or '-'}")

    for key, label in (("capture_default", "default"), ("capture_rgb", "RGB_U8")):
        cap = entry.get(key)
        if cap is None:
            continue
        if not cap["ok"]:
            print(f"      {label:<8} capture: FAILED  {cap['error']}")
            continue
        line = (
            f"      {label:<8} capture: {_short(cap['format'])}/{_short(cap['pixel_format'])}"
            f" {cap['cols']}x{cap['rows']} {cap['bytes'] // 1024} KB {cap['latency_ms']} ms"
            f" frame={cap['frame_name_image_sensor'] or '-'}"
        )
        print(line)
        axis = cap.get("optical_axis_in_body")
        if axis:
            height = cap.get("sensor_height_above_ground_m")
            height_txt = f", height {height} m" if height is not None else ""
            print(f"               looks az={axis['azimuth_deg']} el={axis['elevation_deg']} deg{height_txt}"
                  f", odom tf: {'yes' if cap['odom_tform_sensor'] else 'NO'}")
        depth = cap.get("depth")
        if depth:
            if "median_m" in depth:
                print(f"               depth valid {depth['valid_fraction']:.0%}, min {depth['min_m']} m,"
                      f" median {depth['median_m']} m, p95 {depth['p95_m']} m, max {depth['max_m']} m")
            else:
                print("               depth: no valid pixels")


def _rgb_status(entry: dict) -> str:
    if entry["image_type"] != "IMAGE_TYPE_VISUAL":
        return "-"
    default_pf = (entry.get("capture_default") or {}).get("pixel_format")
    if default_pf in ("PIXEL_FORMAT_RGB_U8", "PIXEL_FORMAT_RGBA_U8"):
        return "yes"
    cap = entry.get("capture_rgb")
    if cap is None:
        return "?"
    if cap["ok"] and cap["pixel_format"] in ("PIXEL_FORMAT_RGB_U8", "PIXEL_FORMAT_RGBA_U8"):
        return "yes"
    return "no"


def print_summary(report: dict, out_dir: Path) -> None:
    print("\n" + "=" * 100)
    print("SUMMARY")
    print("=" * 100)
    robot = report["robot"]
    print(
        f"Robot: {robot.get('nickname') or '-'} (serial {robot.get('serial_number', '-')}),"
        f" software {robot.get('software_version', '?')}, SDK {robot['bosdyn_client_version']},"
        f" arm: {robot.get('has_arm', '?')}, motors: {robot.get('motor_power_state', '?')}"
    )

    print(f"\n{'service':<16} {'source':<38} {'type':<6} {'size':>9} {'model':<22}"
          f" {'default capture':<20} {'RGB':<4} {'odom tf'}")
    for entry in report["sources"]:
        cap = entry.get("capture_default") or {}
        if not cap:
            default_txt = "(skipped)"
        elif cap["ok"]:
            default_txt = f"{_short(cap['format'])}/{_short(cap['pixel_format'])}"
        else:
            default_txt = "FAILED"
        odom_txt = "-" if not cap.get("ok") else ("yes" if cap.get("odom_tform_sensor") else "NO")
        print(
            f"{entry['service']:<16} {entry['name']:<38} {_short(entry['image_type']):<6}"
            f" {entry['cols']:>4}x{entry['rows']:<4} {entry['camera_model'] or '-':<22}"
            f" {default_txt:<20} {_rgb_status(entry):<4} {odom_txt}"
        )

    colour = [f"{e['service']}/{e['name']}" for e in report["sources"] if _rgb_status(e) == "yes"]
    print(f"\nColour sources: {', '.join(colour) if colour else 'NONE (greyscale only)'}")

    non_pinhole = [e["name"] for e in report["sources"] if e["camera_model"] not in ("pinhole", None)]
    if non_pinhole:
        print(f"Non-pinhole camera models (need distortion handling): {', '.join(non_pinhole)}")

    if report["aligned_pairs"]:
        print("\nDepth <-> visual pairs:")
        for pair in report["aligned_pairs"]:
            status = "ALIGNED" if pair["aligned"] else "NOT aligned"
            extra = f", joint capture dt {pair['joint_capture_dt_ms']} ms" if "joint_capture_dt_ms" in pair else ""
            print(f"  {pair['visual']} + {pair['depth']}: {status}"
                  f" (same size {pair['same_size']}, intrinsics diff {pair['intrinsics_max_diff_px']} px{extra})")

    ray_cast = report.get("ray_cast")
    if ray_cast is not None:
        print("\nRay cast:")
        if not ray_cast.get("available"):
            print(f"  not available: {ray_cast.get('error')}")
        for test in ray_cast.get("tests", []):
            parts = []
            for type_name, res in test["types"].items():
                short_type = type_name.replace("TYPE_", "")
                if not res["ok"]:
                    parts.append(f"{short_type}=error")
                elif res["hits"]:
                    parts.append(f"{short_type}={res['hits'][0]['distance_m']}m")
                else:
                    parts.append(f"{short_type}=no hit")
            print(f"  frame '{test['frame']}': {', '.join(parts)}")

    print(f"\nFiles and report.json: {out_dir}")


# --- Main ---


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hostname", help="IP robota (domyślnie SPOT_HOSTNAME z env/.env)")
    parser.add_argument("--username", help="domyślnie SPOT_USERNAME z env/.env")
    parser.add_argument("--password", help="domyślnie SPOT_PASSWORD z env/.env")
    parser.add_argument("--out", default=str(Path.cwd() / "spot_camera_check"), help="katalog wyników")
    parser.add_argument("--timeout", type=float, default=15.0, help="timeout pojedynczego RPC [s]")
    parser.add_argument("--no-capture", action="store_true", help="tylko lista źródeł, bez zdjęć")
    parser.add_argument("--no-raycast", action="store_true", help="pomiń test Ray Cast")
    return parser.parse_args()


def main() -> int:
    # Konsola/potok Windows (cp1252) nie zakoduje polskich znaków z --help ani nazw z robota.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except AttributeError:
            pass
    args = parse_args()
    hostname, username, password = resolve_credentials(args)
    if not (hostname and username and password):
        print("Missing credentials: set SPOT_HOSTNAME/SPOT_USERNAME/SPOT_PASSWORD in backend/.env or pass"
              " --hostname/--username/--password.", file=sys.stderr)
        return 2

    out_dir = Path(args.out) / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Connecting to {hostname} as {username} (read-only: no lease, no E-Stop, no power on)...")
    try:
        robot = connect(hostname, username, password)
    except Exception as exc:  # noqa: BLE001 - czytelny komunikat zamiast tracebacku
        print(f"Connection failed: {_err(exc)}", file=sys.stderr)
        print("Check SPOT_HOSTNAME / SPOT_USERNAME / SPOT_PASSWORD (python -m bosdyn.client <IP> id"
              " verifies the IP without logging in).", file=sys.stderr)
        return 1
    state_client = robot.ensure_client(RobotStateClient.default_service_name)
    info, ground_tform_body = robot_info(robot, state_client)
    print(f"Connected. Software {info.get('software_version', '?')}, arm: {info.get('has_arm', '?')},"
          f" motors: {info.get('motor_power_state', '?')}")

    services = robot.sync_with_directory()
    image_services = sorted(
        (name for name, service_type in services.items() if service_type == ImageClient.service_type),
        key=lambda name: (name != ImageClient.default_service_name, name),
    )
    print(f"Directory: {len(services)} services; image services: {', '.join(image_services) or 'NONE'};"
          f" ray-cast: {'yes' if RayCastClient.default_service_name in services else 'no'}")

    report: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "hostname": hostname,
        "robot": info,
        "services": dict(sorted(services.items())),
        "image_services": {},
        "sources": [],
    }

    clients: dict[str, ImageClient] = {}
    for service in image_services:
        print(f"\n[{service}]")
        try:
            client = robot.ensure_client(service)
            image_sources = client.list_image_sources(timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! cannot list sources: {_err(exc)}")
            report["image_services"][service] = {"error": _err(exc)}
            continue
        clients[service] = client
        report["image_services"][service] = {"source_count": len(image_sources)}

        for source in sorted(image_sources, key=lambda s: s.name):
            entry = {"service": service, **describe_source(source)}
            if not args.no_capture:
                entry["capture_default"] = capture(
                    client, service, source.name, out_dir, args.timeout, ground_tform_body
                )
                if source.image_type == image_pb2.ImageSource.IMAGE_TYPE_VISUAL:
                    entry["capture_rgb"] = capture(
                        client,
                        service,
                        source.name,
                        out_dir,
                        args.timeout,
                        ground_tform_body,
                        pixel_format=PixelFormat.Value("PIXEL_FORMAT_RGB_U8"),
                        tag="__rgb",
                    )
            report["sources"].append(entry)
            print_source(entry)

    report["aligned_pairs"] = [] if args.no_capture else check_pairs(report["sources"], clients, args.timeout)

    if not args.no_raycast and RayCastClient.default_service_name in services:
        camera_frame = next(
            (
                e["capture_default"]["frame_name_image_sensor"]
                for e in report["sources"]
                if e["service"] == ImageClient.default_service_name
                and e["name"] == "frontleft_fisheye_image"
                and (e.get("capture_default") or {}).get("ok")
            ),
            None,
        )
        report["ray_cast"] = check_ray_cast(robot, state_client, camera_frame, args.timeout)

    (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print_summary(report, out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
