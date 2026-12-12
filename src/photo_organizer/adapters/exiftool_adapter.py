"""ExifTool '-stay_open' process wrapper, FFmpeg video probe, and binary health check."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from photo_organizer.config import resolve_cli_binary

_FILENAME_DATE_TIME_RE = re.compile(
    r"(?:^|[^0-9])(19\d{2}|20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[-_](\d{2})(\d{2})(\d{2})(?:$|[^0-9])"
)
_FILENAME_DATE_ONLY_RE = re.compile(r"(?:^|[^0-9])(19\d{2}|20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:$|[^0-9])")
_FFMPEG_CREATION_TIME_RE = re.compile(r"creation_time\s*:\s*(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")
_FFMPEG_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


@dataclass
class BinaryHealthStatus:
    """Health check result for external exiftool and ffmpeg binaries."""

    exiftool_path: str | None
    ffmpeg_path: str | None
    exiftool_available: bool
    ffmpeg_available: bool
    warnings: list[str] = field(default_factory=list)


class BinaryHealthCheck:
    """Detect exiftool and ffmpeg in PATH or custom Windows locations."""

    @staticmethod
    def resolve_binary(name: str, custom_path: str | None = None) -> str | None:
        return resolve_cli_binary(name, custom_path)

    @classmethod
    def check(
        cls,
        exiftool_custom: str | None = None,
        ffmpeg_custom: str | None = None,
    ) -> BinaryHealthStatus:
        exif = cls.resolve_binary("exiftool", exiftool_custom)
        ffmp = cls.resolve_binary("ffmpeg", ffmpeg_custom)
        warnings: list[str] = []
        if not exif:
            warnings.append("exiftool binary missing; using Pillow/piexif fallback")
        if not ffmp:
            warnings.append("ffmpeg binary missing; video metadata/thumbnail fallback active")
        return BinaryHealthStatus(
            exiftool_path=exif,
            ffmpeg_path=ffmp,
            exiftool_available=exif is not None,
            ffmpeg_available=ffmp is not None,
            warnings=warnings,
        )


class ExifToolProcess:
    """Single thread-confined ExifTool '-stay_open True -@ -' process."""

    MAX_FILES_PER_PROCESS = 1000

    def __init__(self, binary_path: str, timeout_sec: float = 15.0) -> None:
        self.binary_path = binary_path
        self.timeout_sec = timeout_sec
        self.thread_id = threading.get_ident()
        self._proc: subprocess.Popen[str] | None = None
        self._processed_count = 0

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            if self._processed_count < self.MAX_FILES_PER_PROCESS:
                return self._proc
            self.close()

        resolved_bin = resolve_cli_binary(self.binary_path)
        if not resolved_bin:
            raise FileNotFoundError(f"ExifTool executable not found: {self.binary_path}")
        self._proc = subprocess.Popen(
            [resolved_bin, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self._processed_count = 0
        return self._proc

    def execute(self, *args: str) -> str:
        """Run one command against the stay_open process using {ready} sentinel framing."""
        proc = self._ensure_started()
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("\n".join([*args, "-execute\n"]))
        proc.stdin.flush()

        lines: list[str] = []
        result_holder: list[str] = []
        err_holder: list[BaseException] = []

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    if line.strip() == "{ready}":
                        result_holder.append("".join(lines))
                        return
                    lines.append(line)
            except BaseException as exc:  # pragma: no cover
                err_holder.append(exc)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=self.timeout_sec)
        if t.is_alive():
            self.close()
            raise TimeoutError(f"ExifTool timed out after {self.timeout_sec}s")
        if err_holder:
            self.close()
            raise err_holder[0]

        self._processed_count += 1
        return result_holder[0] if result_holder else ""

    def read_json(self, path: Path) -> dict[str, Any]:
        raw = self.execute("-j", "-n", "-charset", "filename=UTF8", str(path))
        if not raw.strip():
            return {}
        parsed = json.loads(raw)
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
            return parsed[0]
        return {}

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.write("-stay_open\nFalse\n")
                self._proc.stdin.flush()
        except OSError:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=3.0)
        except (OSError, subprocess.TimeoutExpired):
            self._proc.kill()
        finally:
            self._proc = None
            self._processed_count = 0


def parse_exif_datetime(raw: Any) -> str | None:
    """Parse common EXIF datetime strings into ISO-8601 UTC."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().split("+")[0].split(".")[0]
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    return None


def parse_duration_sec(raw: Any) -> float | None:
    """Parse ExifTool numeric or HH:MM:SS duration values."""
    if isinstance(raw, (int, float)):
        return float(raw) if raw >= 0 else None
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower().rstrip("s")
    try:
        return float(s)
    except ValueError:
        pass
    parts = s.split(":")
    if len(parts) == 3:
        try:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        except ValueError:
            return None
    return None


def extract_date_from_filename(filename: str) -> str | None:
    """Extract ISO-8601 UTC timestamp from common IMG/Screenshot/VID/PXL filename patterns."""
    m_dt = _FILENAME_DATE_TIME_RE.search(filename)
    if m_dt:
        y, mo, d, hh, mm, ss = (int(g) for g in m_dt.groups())
        try:
            return datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    m_d = _FILENAME_DATE_ONLY_RE.search(filename)
    if m_d:
        y, mo, d = (int(g) for g in m_d.groups())
        try:
            return datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return None


def read_video_info_ffmpeg(path: Path, ffmpeg_bin: str | None) -> tuple[str | None, float | None]:
    """Extract creation_time and duration_sec from video metadata via ffmpeg when available."""
    resolved = resolve_cli_binary(ffmpeg_bin) if ffmpeg_bin else None
    if not resolved:
        return None, None
    try:
        proc = subprocess.run([resolved, "-i", str(path)], capture_output=True, text=True, timeout=5.0, check=False)
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        match = _FFMPEG_CREATION_TIME_RE.search(output)
        dt_val = parse_exif_datetime(match.group(1)) if match else None
        dur_m = _FFMPEG_DURATION_RE.search(output)
        dur_val = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3)) if dur_m else None
        return dt_val, dur_val
    except Exception:
        return None, None
