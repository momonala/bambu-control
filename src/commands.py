"""The fixed set of things the app may ask the printer to do. Nothing else reaches it."""

from enum import StrEnum
from typing import Annotated
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

from src.status import ACTIVE
from src.status import READY
from src.status import State


class Axis(StrEnum):
    X = "X"
    Y = "Y"
    Z = "Z"


class Fan(StrEnum):
    PART = "part"
    AUX = "aux"
    CHAMBER = "chamber"


FAN_NUMBERS = {Fan.PART: 1, Fan.AUX: 2, Fan.CHAMBER: 3}
UNLOAD_TARGET = 255


def print_message(command: str, **fields) -> dict:
    return {"print": {"sequence_id": "0", "command": command, **fields}}


def gcode(*lines: str) -> dict:
    return print_message("gcode_line", param="".join(f"{line}\n" for line in lines))


class Pause(BaseModel):
    kind: Literal["pause"]

    def allowed(self, state: State) -> bool:
        return state in {State.PREPARING, State.PRINTING}

    def message(self) -> dict:
        return print_message("pause")


class Resume(BaseModel):
    kind: Literal["resume"]

    def allowed(self, state: State) -> bool:
        return state == State.PAUSED

    def message(self) -> dict:
        return print_message("resume")


class Stop(BaseModel):
    kind: Literal["stop"]

    def allowed(self, state: State) -> bool:
        return state in ACTIVE

    def message(self) -> dict:
        return print_message("stop")


class Speed(BaseModel):
    kind: Literal["speed"]
    level: Annotated[int, Field(ge=1, le=4)]

    def allowed(self, state: State) -> bool:
        return state in ACTIVE

    def message(self) -> dict:
        return print_message("print_speed", param=str(self.level))


class Light(BaseModel):
    kind: Literal["light"]
    on: bool

    def allowed(self, state: State) -> bool:
        return state != State.OFFLINE

    def message(self) -> dict:
        return {
            "system": {
                "sequence_id": "0",
                "command": "ledctrl",
                "led_node": "chamber_light",
                "led_mode": "on" if self.on else "off",
                "led_on_time": 500,
                "led_off_time": 500,
                "loop_times": 0,
                "interval_time": 0,
            }
        }


class NozzleTemperature(BaseModel):
    kind: Literal["nozzle_temperature"]
    celsius: Annotated[int, Field(ge=0, le=280)]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        return gcode(f"M104 S{self.celsius}")


class BedTemperature(BaseModel):
    kind: Literal["bed_temperature"]
    celsius: Annotated[int, Field(ge=0, le=100)]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        return gcode(f"M140 S{self.celsius}")


class FanSpeed(BaseModel):
    kind: Literal["fan"]
    fan: Fan
    percent: Annotated[int, Field(ge=0, le=100)]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        return gcode(f"M106 P{FAN_NUMBERS[self.fan]} S{round(self.percent * 255 / 100)}")


class Home(BaseModel):
    kind: Literal["home"]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        return gcode("G28")


class Move(BaseModel):
    kind: Literal["move"]
    axis: Axis
    millimetres: Literal[-10, -1, 1, 10]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        feed = 600 if self.axis == Axis.Z else 3000
        # A print leaves the travel limits off, so they are switched on around the move, as Studio does.
        return gcode(
            "M211 S",
            "M211 X1 Y1 Z1",
            "M1002 push_ref_mode",
            "G91",
            f"G1 {self.axis}{self.millimetres} F{feed}",
            "M1002 pop_ref_mode",
            "M211 R",
        )


class Spot(StrEnum):
    LOW = "low"
    MIDDLE = "middle"
    HIGH = "high"


# The 256 mm bed, kept 30 mm in from its sides to clear the frame and the filament cutter.
SPOT_MILLIMETRES = {Spot.LOW: 30, Spot.MIDDLE: 128, Spot.HIGH: 226}


class GoTo(BaseModel):
    """A corner, edge or the centre of the bed. Low is left and front."""

    kind: Literal["go_to"]
    x: Spot
    y: Spot

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        # The bed drops first, and X and Y are homed so that absolute positions are true.
        return gcode(
            "M211 S",
            "M211 X1 Y1 Z1",
            "M1002 push_ref_mode",
            "G91",
            "G1 Z5 F600",
            "G28 X",
            "G90",
            f"G1 X{SPOT_MILLIMETRES[self.x]} Y{SPOT_MILLIMETRES[self.y]} F6000",
            "M1002 pop_ref_mode",
            "M211 R",
        )


class LoadFilament(BaseModel):
    kind: Literal["load"]
    slot: Annotated[int, Field(ge=1, le=4)]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        index = self.slot - 1
        return print_message(
            "ams_change_filament", ams_id=0, slot_id=index, target=index, curr_temp=-1, tar_temp=-1
        )


class UnloadFilament(BaseModel):
    kind: Literal["unload"]

    def allowed(self, state: State) -> bool:
        return state in READY

    def message(self) -> dict:
        return print_message(
            "ams_change_filament",
            ams_id=0,
            slot_id=UNLOAD_TARGET,
            target=UNLOAD_TARGET,
            curr_temp=-1,
            tar_temp=-1,
        )


Command = Annotated[
    Pause
    | Resume
    | Stop
    | Speed
    | Light
    | NozzleTemperature
    | BedTemperature
    | FanSpeed
    | Home
    | Move
    | GoTo
    | LoadFilament
    | UnloadFilament,
    Field(discriminator="kind"),
]
