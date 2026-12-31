import hashlib
import io
import json
import zipfile

import pytest
import trimesh
from shapely.geometry import Point

from src.checks import Level
from src.checks import blockers
from src.checks import check
from src.job import NotSliced
from src.job import read_job
from src.status import Spool
from src.status import State
from src.status import Status
from src.walls import thin_region

GCODE = b"G28\n"


def sliced(
    printer="Bambu Lab P2S",
    nozzle="0.8",
    material="PLA",
    grams="4.0",
    bed="textured_plate",
    plates=(1,),
    checksum=None,
    outside="false",
    filaments=1,
    first_filament=1,
) -> bytes:
    used = "".join(
        f'<filament id="{number}" type="{material}" used_g="{grams}"/>'
        for number in range(first_filament, first_filament + filaments)
    )
    info = f'<config><plate><metadata key="prediction" value="600"/><metadata key="outside" value="{outside}"/><metadata key="support_used" value="false"/>{used}</plate></config>'
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        settings = {
            "printer_model": printer,
            "nozzle_diameter": [nozzle],
            "filament_type": [material] * 3,
            "nozzle_temperature": ["200", "220", "240"],
        }
        archive.writestr("Metadata/project_settings.config", json.dumps(settings))
        archive.writestr("Metadata/slice_info.config", info)
        archive.writestr("Metadata/plate_1.json", json.dumps({"bed_type": bed}))
        for plate in plates:
            archive.writestr(f"Metadata/plate_{plate}.gcode", GCODE)
        archive.writestr("Metadata/plate_1.gcode.md5", checksum or hashlib.md5(GCODE).hexdigest().upper())
    return content.getvalue()


def printer(**changes) -> Status:
    spool = Spool(
        slot=2,
        material="PLA",
        product="PLA Basic",
        color="",
        remaining=50,
        weight=1000,
        temperatures=(190, 230),
    )
    loaded = {"state": State.IDLE, "usb_drive": True, "nozzle_diameter": 0.8, "spools": [spool]}
    return Status(**loaded | changes)


def test_a_matching_job_has_nothing_to_report():
    assert check(read_job(sliced()), printer(), slot=2) == []


@pytest.mark.parametrize(
    ("job", "status", "slot", "reason"),
    [
        ({}, {"state": State.PRINTING}, 2, "Printer is printing"),
        ({}, {"usb_drive": False}, 2, "No USB drive"),
        ({"printer": "Bambu Lab A1"}, {}, 2, "Sliced for Bambu Lab A1"),
        ({"nozzle": "0.4"}, {}, 2, "Sliced for 0.4 mm"),
        ({"plates": (1, 2)}, {}, 2, "single plate"),
        ({"filaments": 2}, {}, 2, "Uses 2 filaments"),
        ({"checksum": "0" * 32}, {}, 2, "checksum"),
        ({"outside": "true"}, {}, 2, "outside the plate"),
        ({"material": "PETG"}, {}, 2, "slot 2 holds PLA"),
        ({}, {}, 3, "Slot 3 has no known filament"),
    ],
)
def test_what_stops_a_print(job, status, slot, reason):
    (blocked,) = blockers(check(read_job(sliced(**job)), printer(**status), slot))
    assert reason in blocked


@pytest.mark.parametrize(
    ("job", "status", "reason"),
    [
        ({"grams": "900"}, {}, "Needs 900 g"),
        ({"bed": "cool_plate"}, {}, "cool_plate"),
        ({}, {"error_codes": ["0500-803C"]}, "0500-803C"),
    ],
)
def test_what_is_only_a_warning(job, status, reason):
    (problem,) = check(read_job(sliced(**job)), printer(**status), slot=2)
    assert (problem.level, reason in problem.message) == (Level.WARN, True)


def test_the_slot_is_mapped_to_the_filament_the_plate_uses():
    job = read_job(sliced(first_filament=2))
    assert (job.ams_mapping(slot=4), job.nozzle_temperature) == ([-1, 3, -1], 220)


def test_an_unsliced_file_is_refused():
    with pytest.raises(NotSliced):
        read_job(b"solid model")


@pytest.mark.parametrize(("wall", "is_thin"), [(0.5, True), (1.6, False)])
def test_thin_walls_are_found(wall, is_thin):
    tube = trimesh.creation.annulus(r_min=10, r_max=10 + wall, height=4, sections=96)
    assert (thin_region(tube, width=0.8, layer_height=0.4) is not None) is is_thin


def test_one_thin_side_of_an_off_centre_ring_is_found():
    ring = Point(0, 0).buffer(15.5, quad_segs=64).difference(Point(0.75, 0).buffer(14, quad_segs=64))
    collar = trimesh.creation.extrude_polygon(ring, height=4)
    assert thin_region(collar, width=0.8, layer_height=0.4) is not None
