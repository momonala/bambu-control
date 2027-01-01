"""The printer's merged MQTT report, reduced to what the app shows."""

from enum import StrEnum

from pydantic import BaseModel


class State(StrEnum):
    OFFLINE = "offline"
    IDLE = "idle"
    PREPARING = "preparing"
    PRINTING = "printing"
    PAUSED = "paused"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"


READY = {State.IDLE, State.FINISHED, State.FAILED, State.CANCELLED}
ACTIVE = {State.PREPARING, State.PRINTING, State.PAUSED}

GCODE_STATES = {
    "IDLE": State.IDLE,
    "PREPARE": State.PREPARING,
    "SLICING": State.PREPARING,
    "RUNNING": State.PRINTING,
    "PAUSE": State.PAUSED,
    "FINISH": State.FINISHED,
    "FAILED": State.FAILED,
}

# "The task was canceled" and "Job was cancelled": the printer calls both a failure.
CANCEL_CODES = {0x0300400C, 0x0500400E}


class Spool(BaseModel):
    slot: int
    material: str
    product: str
    color: str
    remaining: int | None
    weight: int = 0
    temperatures: tuple[int, int] | None = None
    profile_id: str = ""


class Status(BaseModel):
    state: State = State.OFFLINE
    job: str = ""
    percent: int = 0
    layer: int = 0
    total_layers: int = 0
    minutes_left: int = 0
    nozzle: float = 0
    nozzle_target: float = 0
    bed: float = 0
    bed_target: float = 0
    chamber: float = 0
    speed: int = 2
    light: bool = False
    part_fan: int = 0
    aux_fan: int = 0
    chamber_fan: int = 0
    error_codes: list[str] = []
    active_slot: int | None = None
    spools: list[Spool] = []
    ams_humidity: int | None = None
    ams_temperature: float | None = None
    nozzle_diameter: float = 0
    nozzle_type: str = ""
    wifi: str = ""
    usb_drive: bool = False


def merge(report: dict, update: dict) -> dict:
    """The P2S sends only changed fields after the first full report. Lists are sent whole."""
    merged = dict(report)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def format_code(number: int) -> str:
    digits = f"{number:08X}"
    return f"{digits[:4]}-{digits[4:]}"


def error_codes(report: dict) -> list[str]:
    codes = []
    if report.get("print_error") and report["print_error"] not in CANCEL_CODES:
        codes.append(format_code(report["print_error"]))
    for entry in report.get("hms", []):
        digits = f"{entry['attr']:08X}{entry['code']:08X}"
        codes.append("-".join(digits[start : start + 4] for start in range(0, 16, 4)))
    return codes


def printer_state(report: dict) -> State:
    state = GCODE_STATES.get(report.get("gcode_state"), State.OFFLINE)
    # The P2S reports RUNNING while it heats and levels, before the first layer.
    if state == State.PRINTING and not report.get("layer_num"):
        return State.PREPARING
    reasons = {int(report.get("fail_reason") or 0), report.get("print_error")}
    return State.CANCELLED if state == State.FAILED and reasons & CANCEL_CODES else state


def fan_percent(value: str | int | None) -> int:
    """Fans are reported in 15 steps."""
    return round(int(value or 0) / 15 * 100)


def colour(rgba: str) -> str:
    """RRGGBB, or empty for filament the printer reports as fully transparent."""
    return "" if rgba[6:] == "00" else rgba[:6]


def temperature_range(tray: dict) -> tuple[int, int] | None:
    low, high = int(tray.get("nozzle_temp_min") or 0), int(tray.get("nozzle_temp_max") or 0)
    return (low, high) if high else None


def chamber_temperature(report: dict) -> float:
    packed = report.get("device", {}).get("ctc", {}).get("info", {}).get("temp")
    # The low 16 bits are the reading, the high 16 the target.
    return report.get("chamber_temper", 0) if packed is None else packed & 0xFFFF


def summarise(report: dict) -> Status:
    if not report:
        return Status()
    ams = report.get("ams", {})
    unit = (ams.get("ams") or [{}])[0]
    spools = [
        Spool(
            slot=int(tray["id"]) + 1,
            material=tray.get("tray_type", ""),
            product=tray.get("tray_sub_brands", ""),
            color=colour(tray.get("tray_color", "")),
            remaining=tray["remain"] if tray.get("remain", -1) >= 0 else None,
            weight=int(tray.get("tray_weight") or 0),
            temperatures=temperature_range(tray),
            profile_id=tray.get("tray_info_idx", ""),
        )
        for tray in unit.get("tray", [])
        if not tray.keys() <= {"id", "state"}
    ]
    current = int(ams.get("tray_now", 255))
    lights = {light["node"]: light["mode"] for light in report.get("lights_report", [])}
    return Status(
        state=printer_state(report),
        job=report.get("subtask_name", ""),
        percent=report.get("mc_percent", 0),
        layer=report.get("layer_num", 0),
        total_layers=report.get("total_layer_num", 0),
        minutes_left=report.get("mc_remaining_time", 0),
        nozzle=report.get("nozzle_temper", 0),
        nozzle_target=report.get("nozzle_target_temper", 0),
        bed=report.get("bed_temper", 0),
        bed_target=report.get("bed_target_temper", 0),
        chamber=chamber_temperature(report),
        speed=report.get("spd_lvl", 2),
        light=lights.get("chamber_light") == "on",
        part_fan=fan_percent(report.get("cooling_fan_speed")),
        aux_fan=fan_percent(report.get("big_fan1_speed")),
        chamber_fan=fan_percent(report.get("big_fan2_speed")),
        error_codes=error_codes(report),
        active_slot=current + 1 if current < 4 else None,
        spools=spools,
        ams_humidity=int(unit["humidity_raw"]) if "humidity_raw" in unit else None,
        ams_temperature=float(unit["temp"]) if "temp" in unit else None,
        nozzle_diameter=float(report.get("nozzle_diameter", 0)),
        nozzle_type=report.get("nozzle_type", ""),
        wifi=report.get("wifi_signal", ""),
        usb_drive=bool(report.get("sdcard")),
    )
