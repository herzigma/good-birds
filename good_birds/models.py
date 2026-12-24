import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass
class PhotoInfo:
    """Represents metadata and the embedded preview for a single RAW photo."""
    path: Path
    timestamp: datetime.datetime
    sub_sec: str
    iso: Optional[int] = None
    shutter_speed: Optional[str] = None  # e.g., "1/1000"
    aperture: Optional[float] = None
    # Where the camera focused: (center x, center y, width, height) as fractions of the frame
    focus_points: Tuple[Tuple[float, float, float, float], ...] = ()
    
    # Store the preview image as a numpy array lazily if needed, 
    # but usually we'll process it immediately to save memory.
    # To avoid holding massive arrays in memory for thousands of photos,
    # we'll read and process the preview on demand.
    
    @property
    def precise_timestamp(self) -> datetime.datetime:
        """
        Capture time including sub-seconds.

        EXIF stores sub-seconds as the digits after the decimal point, so "5" is
        0.5s, "05" is 0.05s and "123" is 0.123s.
        """
        digits = str(self.sub_sec).strip()
        if not (digits.isascii() and digits.isdigit()):
            return self.timestamp
        return self.timestamp + datetime.timedelta(microseconds=int(digits[:6].ljust(6, "0")))


@dataclass
class ScoredPhoto:
    """A photo that has been measured for blur and clipping."""
    info: PhotoInfo
    blur: Optional[float] = None  # pixels, lower is sharper (can be negative); None if there was nothing to measure
    clipping: float = 0.0  # fraction of the measured area that is blown out
    on_bird: bool = False  # False if no bird was found, so the focus point was measured instead
    sharp: bool = False  # True if the blur is too small to see when viewing the whole photo
    scored: bool = False  # False if the image could not be read, so it must not be rated


@dataclass
class Burst:
    """A collection of photos taken in rapid succession."""
    photos: List[ScoredPhoto] = field(default_factory=list)
    best_photo: Optional[ScoredPhoto] = None
    
    @property
    def start_time(self) -> datetime.datetime:
        return self.photos[0].info.timestamp if self.photos else None
        
    @property
    def end_time(self) -> datetime.datetime:
        return self.photos[-1].info.timestamp if self.photos else None
        
    def __len__(self) -> int:
        return len(self.photos)
