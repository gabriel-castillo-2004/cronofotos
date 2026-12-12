"""MediaMetadataService with ExifTool pool and Pillow/piexif/FFmpeg fallbacks."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from photo_organizer.adapters.exiftool_adapter import (
    BinaryHealthCheck,
    ExifToolProcess,
    extract_date_from_filename,
    parse_duration_sec,
    parse_exif_datetime,
    read_video_info_ffmpeg,
)
from photo_organizer.config import VIDEO_EXTENSIONS

try:
    from PIL import ExifTags, Image
except ImportError:  # pragma: no cover
    ExifTags = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]

try:
    import pillow_heif  # type: ignore[import-not-found]

    pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover
    pillow_heif = None  # type: ignore[assignment]

try:
    import piexif  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    piexif = None  # type: ignore[assignment]


def _read_pillow_exif(path: Path, result: dict[str, Any]) -> None:
    if Image is None or path.suffix.lower() in VIDEO_EXTENSIONS:
        return
    try:
        with Image.open(path) as img:
            result["width"], result["height"] = img.size
            exif = img.getexif()
            if not (exif and ExifTags is not None):
                return
            tag_map = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            result["make"] = tag_map.get("Make")
            result["model"] = tag_map.get("Model")
            for dt_key in ("DateTimeOriginal", "DateTimeDigitized", "DateTime"):
                if dt_key in tag_map:
                    parsed = parse_exif_datetime(str(tag_map[dt_key]))
                    if parsed:
                        result["captured_at"] = parsed
                        return
    except Exception:
        return


def _read_metadata_python_fallback(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "SourceFile": str(path),
        "Extractor": "pillow_piexif_fallback",
        "captured_at": None,
        "latitude": None,
        "longitude": None,
        "width": None,
        "height": None,
        "make": None,
        "model": None,
        "duration_sec": None,
    }
    _read_pillow_exif(path, result)
    if not result["captured_at"]:
        result["captured_at"] = extract_date_from_filename(path.name)
    return result


def _build_exiftool_write_args(dest_path: Path, metadata: dict[str, Any]) -> list[str]:
    args = ["-overwrite_original"]
    captured_at = metadata.get("captured_at")
    lat = metadata.get("latitude")
    lon = metadata.get("longitude")
    if captured_at:
        exif_dt = str(captured_at).replace("T", " ").rstrip("Z").replace("-", ":", 2)
        args.extend([f"-DateTimeOriginal={exif_dt}", f"-CreateDate={exif_dt}"])
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        args.extend(
            [
                f"-GPSLatitude={abs(lat)}",
                f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                f"-GPSLongitude={abs(lon)}",
                f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}",
            ]
        )
    args.append(str(dest_path))
    return args


class MediaMetadataService:
    """Thread-confined ExifTool pool with Pillow/pillow-heif/piexif fallback."""

    def __init__(
        self,
        exiftool_bin: str | None = None,
        ffmpeg_bin: str | None = None,
        timeout_sec: float = 15.0,
    ) -> None:
        health = BinaryHealthCheck.check(exiftool_bin, ffmpeg_bin)
        self.exiftool_bin = health.exiftool_path
        self.ffmpeg_bin = health.ffmpeg_path
        self.health_warnings = health.warnings
        self.timeout_sec = timeout_sec
        self._local = threading.local()
        self._processes: list[ExifToolProcess] = []
        self._lock = threading.Lock()

    def _get_exiftool(self) -> ExifToolProcess:
        proc = getattr(self._local, "exiftool", None)
        if proc is None:
            assert self.exiftool_bin is not None
            proc = ExifToolProcess(self.exiftool_bin, timeout_sec=self.timeout_sec)
            self._local.exiftool = proc
            with self._lock:
                self._processes.append(proc)
        return proc

    def _read_via_exiftool(self, path: Path) -> dict[str, Any]:
        raw = self._get_exiftool().read_json(path)
        captured_at = next(
            (
                dt
                for k in ("DateTimeOriginal", "CreateDate", "MediaCreateDate", "ModifyDate")
                if (dt := parse_exif_datetime(raw.get(k)))
            ),
            None,
        )
        duration_sec = parse_duration_sec(raw.get("Duration"))
        if path.suffix.lower() in VIDEO_EXTENSIONS and (not captured_at or duration_sec is None):
            ff_dt, ff_dur = read_video_info_ffmpeg(path, self.ffmpeg_bin)
            captured_at = captured_at or ff_dt
            duration_sec = duration_sec if duration_sec is not None else ff_dur
        lat, lon = raw.get("GPSLatitude"), raw.get("GPSLongitude")
        return {
            "SourceFile": str(path),
            "Extractor": "exiftool",
            "captured_at": captured_at or extract_date_from_filename(path.name),
            "latitude": float(lat) if isinstance(lat, (int, float)) else None,
            "longitude": float(lon) if isinstance(lon, (int, float)) else None,
            "width": raw.get("ImageWidth"),
            "height": raw.get("ImageHeight"),
            "make": raw.get("Make"),
            "model": raw.get("Model"),
            "duration_sec": duration_sec,
        }

    def read_metadata(self, path: Path) -> dict[str, Any]:
        """Extract normalized metadata from an image or video without mutating source."""
        if self.exiftool_bin:
            try:
                return self._read_via_exiftool(path)
            except FileNotFoundError:
                self.exiftool_bin = None
            except Exception:
                pass
        fallback = _read_metadata_python_fallback(path)
        if path.suffix.lower() in VIDEO_EXTENSIONS and self.ffmpeg_bin:
            ff_dt, ff_dur = read_video_info_ffmpeg(path, self.ffmpeg_bin)
            fallback["captured_at"] = ff_dt or fallback["captured_at"]
            if ff_dur is not None:
                fallback["duration_sec"] = ff_dur
        return fallback

    def embed_metadata(self, dest_path: Path, metadata: dict[str, Any]) -> bool:
        """Embed merged captured_at / GPS metadata into the destination copy only."""
        captured_at = metadata.get("captured_at")
        if not captured_at and metadata.get("latitude") is None and metadata.get("longitude") is None:
            return True
        if self.exiftool_bin:
            try:
                self._get_exiftool().execute(*_build_exiftool_write_args(dest_path, metadata))
                return True
            except FileNotFoundError:
                self.exiftool_bin = None
            except Exception:
                return False
        if piexif is not None and dest_path.suffix.lower() in {".jpg", ".jpeg"}:
            try:
                exif_dict = piexif.load(str(dest_path))
                if captured_at:
                    exif_dt = str(captured_at).replace("T", " ").rstrip("Z").replace("-", ":", 2).encode("ascii")
                    exif_dict.setdefault("Exif", {})[piexif.ExifIFD.DateTimeOriginal] = exif_dt
                piexif.insert(piexif.dump(exif_dict), str(dest_path))
                return True
            except Exception:
                return False
        return True

    def close(self) -> None:
        with self._lock:
            for proc in self._processes:
                proc.close()
            self._processes.clear()
