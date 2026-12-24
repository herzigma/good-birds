"""Tests that a run never destroys edits or ratings the user already has."""
import json
import subprocess
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from click.testing import CliRunner
from PIL import Image, ImageFilter

from good_birds.cli import main
from good_birds.rating import (
    XMP_RATING, get_exiftool_cmd, read_existing_ratings, write_rrdata_sidecar, write_xmp_sidecar,
)

DARKTABLE_XMP = """<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:darktable="http://darktable.sf.net/"
   xmp:Rating="2"
   darktable:history_end="1">
   <darktable:history>
    <rdf:Seq>
     <rdf:li darktable:num="0" darktable:operation="exposure" darktable:params="00aa11"/>
    </rdf:Seq>
   </darktable:history>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""


def _exiftool_works() -> bool:
    try:
        return subprocess.run(get_exiftool_cmd() + ["-ver"], capture_output=True).returncode == 0
    except (OSError, TypeError):
        return False


needs_exiftool = pytest.mark.skipif(not _exiftool_works(), reason="no working exiftool")


def _photo(path, sharp=True):
    pixels = np.random.default_rng(0).integers(60, 190, (64, 64), dtype=np.uint8)
    if not sharp:
        pixels = np.array(Image.fromarray(pixels).filter(ImageFilter.GaussianBlur(3)))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = "2023:01:01 12:00:00"  # DateTimeOriginal
    Image.fromarray(pixels).save(path, exif=exif)
    return path


def _embedded_rating(path):
    out = subprocess.run(get_exiftool_cmd() + ["-s3", "-XMP:Rating", str(path)], capture_output=True, text=True)
    return out.stdout.strip()


def _run(folder, *args):
    result = CliRunner().invoke(main, [str(folder), *args])
    return result, " ".join(result.output.split())


# --- Sidecar updates ---

def test_xmp_update_changes_only_the_rating(tmp_path):
    sidecar = tmp_path / "a.CR2.xmp"
    # CRLF checks that line endings survive too
    original = DARKTABLE_XMP.replace("\n", "\r\n").encode("utf-8")
    sidecar.write_bytes(original)

    assert write_xmp_sidecar(tmp_path / "a.CR2", 5)
    assert sidecar.read_bytes() == original.replace(b'xmp:Rating="2"', b'xmp:Rating="5"')
    assert [p.name for p in tmp_path.iterdir()] == ["a.CR2.xmp"]


@pytest.mark.parametrize("original", [
    DARKTABLE_XMP.replace('   xmp:Rating="2"\n', ""),
    DARKTABLE_XMP.replace('   xmp:Rating="2"\n', "").replace('    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n', ""),
    DARKTABLE_XMP.replace('   xmp:Rating="2"\n', "").replace(
        "   <darktable:history>", "   <xmp:Rating>2</xmp:Rating>\n   <darktable:history>"),
], ids=["no-rating", "no-namespace", "rating-element"])
def test_xmp_update_handles_other_layouts(tmp_path, original):
    sidecar = tmp_path / "a.CR2.xmp"
    sidecar.write_text(original, encoding="utf-8")

    assert write_xmp_sidecar(tmp_path / "a.CR2", 5)
    updated = sidecar.read_text(encoding="utf-8")
    assert 'darktable:params="00aa11"' in updated
    ratings = [e.text if e.tag == XMP_RATING else e.get(XMP_RATING) for e in ET.fromstring(updated.encode()).iter()]
    assert [r for r in ratings if r is not None] == ["5"]


@pytest.mark.parametrize("content", ["not xml", "<x/>", ""])
def test_unrecognized_sidecars_are_left_untouched(tmp_path, content):
    for suffix, write in ((".xmp", write_xmp_sidecar), (".rrdata", write_rrdata_sidecar)):
        sidecar = tmp_path / f"a.CR2{suffix}"
        sidecar.write_text(content)
        assert write(tmp_path / "a.CR2", 5) is False
        assert sidecar.read_text() == content


def test_rrdata_update_keeps_adjustments(tmp_path):
    sidecar = tmp_path / "a.CR2.rrdata"
    data = {"version": 1, "rating": 2, "adjustments": {"exposure": 0.7}, "tags": ["é"]}
    sidecar.write_text(json.dumps(data), encoding="utf-8")

    assert write_rrdata_sidecar(tmp_path / "a.CR2", 5)
    assert json.loads(sidecar.read_text(encoding="utf-8")) == {**data, "rating": 5}


# --- Whole runs with the real exiftool ---

@needs_exiftool
def test_existing_ratings_are_found(tmp_path):
    paths = {name: _photo(tmp_path / f"{name}.jpg") for name in ("none", "émbedded", "darktable", "adobe", "rapidraw", "broken")}
    subprocess.run(get_exiftool_cmd() + ["-overwrite_original", "-XMP:Rating=3", "-charset", "filename=utf8", "-@", "-"],
                   input=str(paths["émbedded"]), encoding="utf-8", check=True, capture_output=True)
    (tmp_path / "darktable.jpg.xmp").write_text(DARKTABLE_XMP, encoding="utf-8")
    (tmp_path / "adobe.xmp").write_text(DARKTABLE_XMP.replace('Rating="2"', 'Rating="-1"'), encoding="utf-8")
    (tmp_path / "rapidraw.jpg.rrdata").write_text('{"rating": 4}')
    (tmp_path / "broken.jpg.xmp").write_text("not xml")

    found = read_existing_ratings(list(paths.values()))
    assert {p.stem: r for p, r in found.items()} == {
        "none": None, "émbedded": 3, "darktable": 2, "adobe": -1, "rapidraw": 4,
    }


@needs_exiftool
def test_run_rates_photos_and_leaves_existing_ratings_alone(tmp_path):
    sharp, blurry = _photo(tmp_path / "sharp.jpg"), _photo(tmp_path / "blurry.jpg", sharp=False)
    result, _ = _run(tmp_path)
    assert result.exit_code == 0
    assert (_embedded_rating(sharp), _embedded_rating(blurry)) == ("5", "1")

    before = sharp.read_bytes()
    result, output = _run(tmp_path, "--rating-best", "4")
    assert result.exit_code == 0
    assert "Left 2 already-rated photos alone" in output
    assert sharp.read_bytes() == before

    _run(tmp_path, "--rating-best", "4", "--overwrite-ratings")
    assert _embedded_rating(sharp) == "4"


@needs_exiftool
def test_unreadable_photo_is_not_rated(tmp_path):
    good = _photo(tmp_path / "good.jpg")
    bad = tmp_path / "bad.CR2"
    bad.write_bytes(b"not a raw file")

    result, output = _run(tmp_path)
    assert _embedded_rating(good) == "5"
    assert bad.read_bytes() == b"not a raw file"
    assert not (tmp_path / "bad.CR2.xmp").exists()


@needs_exiftool
def test_truncated_photo_is_reported_and_not_rated(tmp_path):
    bad = _photo(tmp_path / "bad.jpg")
    data = bad.read_bytes()[:-1500]
    bad.write_bytes(data)

    result, output = _run(tmp_path)
    assert "Did not rate 1 photos that could not be read" in output
    assert bad.read_bytes() == data
    assert not (tmp_path / "bad.jpg.xmp").exists()
