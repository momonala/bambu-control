"""What a sliced .gcode.3mf says about itself."""

import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
from PIL import ImageChops
from PIL import UnidentifiedImageError
from pydantic import BaseModel

PLATE_GCODE = re.compile(r"Metadata/plate_(\d+)\.gcode")


class Filament(BaseModel):
    id: int
    material: str
    grams: float


class SlicedJob(BaseModel):
    printer_model: str
    nozzle_diameter: float
    nozzle_temperature: int
    bed_type: str
    plates: list[int]
    filaments: list[Filament]
    project_filament_count: int
    minutes: int
    outside_plate: bool
    intact: bool
    warnings: list[str]

    def ams_mapping(self, slot: int) -> list[int]:
        """One entry per filament in the project, -1 for each the plate doesn't use."""
        used = self.filaments[0].id
        return [slot - 1 if number == used else -1 for number in range(1, self.project_filament_count + 1)]


class NotSliced(ValueError):
    pass


def read_render(content: bytes) -> bytes | None:
    """The slicer's picture of the plate as neutral shading, for the app to tint with a filament colour."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            picture = Image.open(io.BytesIO(archive.read("Metadata/plate_1.png"))).convert("RGBA")
    except (zipfile.BadZipFile, KeyError, UnidentifiedImageError):
        return None
    red, green, blue, alpha = picture.split()
    shade = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    brightest = shade.getextrema()[1] or 255
    shade = shade.point(lambda value: min(255, value * 255 // brightest))
    render = io.BytesIO()
    Image.merge("LA", (shade, alpha)).crop(alpha.getbbox()).save(render, "PNG")
    return render.getvalue()


def read_job(content: bytes) -> SlicedJob:
    """Raises NotSliced unless `content` is a sliced job with a first plate."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            settings = json.loads(archive.read("Metadata/project_settings.config"))
            plate = ET.fromstring(archive.read("Metadata/slice_info.config")).find("plate")
            bed_type = json.loads(archive.read("Metadata/plate_1.json"))["bed_type"]
            gcode = archive.read("Metadata/plate_1.gcode")
            checksum = archive.read("Metadata/plate_1.gcode.md5").decode().strip()
        info = {item.get("key"): item.get("value") for item in plate.findall("metadata")}
        filaments = [
            Filament(id=used.get("id"), material=used.get("type"), grams=used.get("used_g"))
            for used in plate.findall("filament")
        ]
        return SlicedJob(
            printer_model=settings["printer_model"],
            nozzle_diameter=settings["nozzle_diameter"][0],
            nozzle_temperature=settings["nozzle_temperature"][filaments[0].id - 1],
            bed_type=bed_type,
            plates=sorted(int(match[1]) for name in names if (match := PLATE_GCODE.fullmatch(name))),
            filaments=filaments,
            project_filament_count=len(settings["filament_type"]),
            minutes=int(info["prediction"]) // 60,
            outside_plate=info["outside"] == "true",
            intact=hashlib.md5(gcode).hexdigest() == checksum.lower(),
            warnings=[warning.get("msg", "") for warning in plate.findall("warning")],
        )
    except (
        zipfile.BadZipFile,
        KeyError,
        ValueError,
        ET.ParseError,
        AttributeError,
        TypeError,
        IndexError,
    ) as error:
        raise NotSliced("not a sliced job") from error
