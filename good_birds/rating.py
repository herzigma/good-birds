import json
import logging
import os
import re
import sys
import subprocess
import shutil
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

XMP_NS = "http://ns.adobe.com/xap/1.0/"
XMP_RATING = f"{{{XMP_NS}}}Rating"

# Windows Explorer uses a specific mapping between 1-5 stars and percent values.
# Both XMP:Rating and XMP:RatingPercent must be set for stars to show in
# Windows File Properties and DigiKam.
RATING_TO_PERCENT = {
    0: 0,
    1: 1,
    2: 25,
    3: 50,
    4: 75,
    5: 99,
}

def get_exiftool_cmd() -> list[str] | None:
    """
    Get the command array to run exiftool. 
    Checks the bundled PyInstaller _MEIPASS directory first, then the system PATH.
    """
    # Check if bundled in PyInstaller
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        files_dir = os.path.join(sys._MEIPASS, 'exiftool_files')
        perl_exe = os.path.join(files_dir, 'perl.exe')
        exiftool_pl = os.path.join(files_dir, 'exiftool.pl')
        
        # Bypass exiftool.exe wrapper to avoid environment/PATH bugs.
        if os.path.exists(perl_exe) and os.path.exists(exiftool_pl):
            return [perl_exe, exiftool_pl]
            
    # Check if running from source with a downloaded binary
    local_exiftool = Path(__file__).parent / "exiftool.exe"
    if local_exiftool.exists():
        return [str(local_exiftool)]
            
    # Fallback to system path
    exe_path = shutil.which("exiftool")
    if exe_path:
        return [exe_path]
    return None

def is_exiftool_installed() -> bool:
    """Check if exiftool is available on the system PATH or bundled."""
    return get_exiftool_cmd() is not None

def _write_atomic(path: Path, data: bytes) -> None:
    """Replace a file in one step, so an interrupted write can't leave it half-written."""
    tmp_path = path.with_name(path.name + ".good-birds-tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)

def _parse_rating(value) -> Optional[int]:
    """Return a rating as an int, or None if unrated (missing, blank or 0)."""
    try:
        return int(float(value)) or None
    except (TypeError, ValueError, OverflowError):
        return None

def _read_xmp_rating(xmp: bytes) -> Optional[int]:
    """Read xmp:Rating from an XMP packet, stored as either an attribute or an element."""
    for element in ET.fromstring(xmp).iter():
        value = element.text if element.tag == XMP_RATING else element.get(XMP_RATING)
        if value is not None:
            return _parse_rating(value)
    return None

def _set_xmp_rating(xmp: str, rating: int) -> str:
    """
    Set xmp:Rating in an existing XMP packet, leaving all other text as it is.

    This edits the text rather than re-serializing the XML, because the file belongs to
    another application (e.g. it holds Darktable's edit history).
    """
    declared = re.search(rf"""xmlns:([\w.-]+)\s*=\s*["']{re.escape(XMP_NS)}["']""", xmp)
    if declared:
        name = re.escape(declared.group(1)) + ":Rating"
        for pattern in (rf"""(\s{name}\s*=\s*["'])[^"']*(["'])""", rf"(<{name}\s*>)[^<]*(</{name}\s*>)"):
            updated, count = re.subn(pattern, rf"\g<1>{rating}\g<2>", xmp)
            if count:
                return updated

    # No rating yet: add one to the first rdf:Description. Declaring the namespace on the
    # same tag is only valid if that tag doesn't already declare the prefix.
    tag = re.search(r"<rdf:Description\b[^>]*?(?=\s*/?>)", xmp)
    if not tag:
        raise ValueError("no rdf:Description element")
    attributes = f' xmp:Rating="{rating}"'
    if "xmlns:xmp=" not in tag.group(0):
        attributes = f' xmlns:xmp="{XMP_NS}"' + attributes
    return xmp[:tag.end()] + attributes + xmp[tag.end():]

def write_xmp_sidecar(file_path: Path, rating: int) -> bool:
    """
    Set the star rating in the XMP sidecar file alongside the image.
    
    The sidecar is named <original_filename>.xmp (e.g. IMG_1234.CR2.xmp).
    Darktable, RawTherapee, and RapidRaw read star ratings from it rather than
    from embedded metadata.

    If the sidecar already exists, only its rating is changed. If it can't be
    updated safely, it is left untouched.
    
    Returns True if successful, False otherwise.
    """
    sidecar_path = file_path.parent / f"{file_path.name}.xmp"
    
    try:
        if sidecar_path.exists():
            updated = _set_xmp_rating(sidecar_path.read_bytes().decode("utf-8"), rating).encode("utf-8")
            if _read_xmp_rating(updated) != _parse_rating(rating):
                raise ValueError("could not update the existing rating")
            _write_atomic(sidecar_path, updated)
            return True

        xmp_content = textwrap.dedent(f"""\
            <?xpacket begin='\ufeff' id='W5M0MpCehiHzreSzNTczkc9d'?>
            <x:xmpmeta xmlns:x="adobe:ns:meta/">
             <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
              <rdf:Description rdf:about=""
               xmlns:xmp="{XMP_NS}"
               xmp:Rating="{rating}"/>
             </rdf:RDF>
            </x:xmpmeta>
            <?xpacket end='w'?>
        """)
        sidecar_path.write_text(xmp_content, encoding="utf-8")
        return True
    except Exception as e:
        print(f"Error writing sidecar for {file_path.name}: {e}")
        return False

def write_rrdata_sidecar(file_path: Path, rating: int) -> bool:
    """
    Set the star rating in the RapidRAW sidecar file alongside the image.

    The sidecar is named <original_filename>.rrdata (e.g. IMG_1234.CR2.rrdata).
    If it already exists, only its rating is changed, so RapidRAW adjustments are
    kept. If it isn't valid RapidRAW data, it is left untouched.

    Returns True if successful, False otherwise.
    """
    sidecar_path = file_path.parent / f"{file_path.name}.rrdata"

    try:
        if sidecar_path.exists():
            data = json.loads(sidecar_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a RapidRAW sidecar")
        else:
            data = {"version": 1, "rating": 0, "adjustments": {}, "tags": None}
        data["rating"] = rating
        _write_atomic(sidecar_path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))
        return True
    except Exception as e:
        print(f"Error writing rrdata sidecar for {file_path.name}: {e}")
        return False

def _read_sidecar_rating(file_path: Path) -> Optional[int]:
    """Read a rating from any sidecar of this image. Raises if a sidecar is unreadable."""
    # Darktable and others use IMG_1234.CR2.xmp, Adobe uses IMG_1234.xmp
    for sidecar_path in (file_path.with_name(file_path.name + ".xmp"), file_path.with_suffix(".xmp")):
        if sidecar_path.exists():
            rating = _read_xmp_rating(sidecar_path.read_bytes())
            if rating is not None:
                return rating

    rrdata_path = file_path.with_name(file_path.name + ".rrdata")
    if rrdata_path.exists():
        return _parse_rating(json.loads(rrdata_path.read_text(encoding="utf-8")).get("rating"))
    return None

def read_existing_ratings(file_paths: list[Path]) -> dict[Path, Optional[int]]:
    """
    Read the ratings photos already have, embedded or in a sidecar.

    Maps each path to its rating, or to None if it is unrated. Paths whose rating
    could not be determined are left out, so callers can avoid overwriting them.
    """
    exiftool_cmd = get_exiftool_cmd()
    if not exiftool_cmd or not file_paths:
        return {}

    # Pass paths on stdin, since a large folder would exceed the command line limit
    cmd = exiftool_cmd + ["-charset", "filename=utf8", "-json", "-Rating", "-@", "-"]
    try:
        result = subprocess.run(
            cmd,
            input="\n".join(str(p) for p in file_paths),
            capture_output=True,
            encoding="utf-8",
        )
        embedded = {Path(entry["SourceFile"]): entry for entry in json.loads(result.stdout or "[]")}
    except Exception as e:
        logger.error(f"Could not read existing ratings: {e}")
        return {}

    ratings = {}
    for path in file_paths:
        entry = embedded.get(path)
        if entry is None or "Error" in entry:
            logger.error(f"Could not read the existing rating of {path.name}")
            continue
        try:
            ratings[path] = _parse_rating(entry.get("Rating")) or _read_sidecar_rating(path)
        except Exception as e:
            logger.error(f"Could not read the sidecar of {path.name}: {e}")
    return ratings

def write_rating(file_path: Path, rating: int, dry_run: bool = False, sidecar: bool = True, rr_sidecar: bool = False, write_exif: bool = True) -> bool:
    """
    Write star rating metadata to a file using exiftool and an XMP sidecar.
    
    Sets three embedded tags for maximum compatibility:
      - XMP:Rating        (standard, read by Lightroom/DigiKam/etc.)
      - XMP:RatingPercent (Microsoft-specific, needed for Windows Explorer stars)
      - Rating            (EXIF-level fallback)
    
    Optionally writes an XMP sidecar file (<filename>.xmp) for applications that
    read ratings from sidecar files (Darktable, RawTherapee, RapidRaw).
    Sidecar generation is controlled by the `sidecar` parameter (default: True).

    Optionally writes an rrdata sidecar file (<filename>.rrdata) for RapidRaw.
    Sidecar generation is controlled by the `rr_sidecar` parameter (default: False).

    Optionally skip writing EXIF data to the image.
    Skipping writing EXIF data is controlled by the `write_exif` parameter (default: True).
    
    Returns True if successful, False otherwise.
    """
    if dry_run:
        print(f"[DRY RUN] Would write rating {rating} to {file_path.name}")
        return True
        
    exiftool_cmd = get_exiftool_cmd()
    if not exiftool_cmd:
        print("Error: exiftool is not installed, bundled, or not in PATH.")
        return False
    
    rating_percent = RATING_TO_PERCENT.get(rating, 0)
        
    try:
        if write_exif:
            # Construct exact command array.
            # -overwrite_original prevents creating a _original backup file
            # Three tags for full compatibility with Windows, DigiKam, Lightroom, etc.
            cmd = exiftool_cmd + [
                "-overwrite_original", 
                f"-XMP:Rating={rating}",
                f"-XMP:RatingPercent={rating_percent}",
                f"-Rating={rating}",
                str(file_path)
            ]
            
            # Run silently unless there's an error
            result = subprocess.run(
                cmd, 
                stdout=subprocess.PIPE, 
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
        
        # Also write an XMP sidecar for Darktable/RawTherapee/RapidRaw
        success = True
        if sidecar:
            success = write_xmp_sidecar(file_path, rating)

        # Also write an rrdata sidecar for RapidRaw
        # Only create sidecars for five star ratings, since RapidRaw will ignore
        # unrated files when filtering for ratings. Existing ones are always updated.
        rrdata_exists = (file_path.parent / f"{file_path.name}.rrdata").exists()
        if rr_sidecar and (rating == 5 or rrdata_exists):
            success = write_rrdata_sidecar(file_path, rating) and success
        
        return success
        
    except subprocess.CalledProcessError as e:
        print(f"Error writing to {file_path.name}: {e.stderr}")
        return False
    except Exception as e:
        print(f"Unexpected error writing to {file_path.name}: {e}")
        return False
