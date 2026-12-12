"""Face detection, embedding clustering, and persistent cluster JSON helpers."""

from __future__ import annotations

import io
import json
import math
import urllib.request
from pathlib import Path
from typing import Any, Callable

from photo_organizer.adapters.face_cluster_store import load_face_clusters, update_face_cluster

__all__ = [
    "discover_frequent_faces",
    "extract_top_face_crops",
    "load_face_clusters",
    "update_face_cluster",
]

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]

YUNET_MODEL_NAME = "face_detection_yunet_2023mar.onnx"
SFACE_MODEL_NAME = "face_recognition_sface_2021dec.onnx"
YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
SFACE_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx"
)
_FALLBACK_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xfe\x00\x08face\xff\xd9"


def _crop_box(img: Any, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    shape = getattr(img, "shape", None)
    if shape and len(shape) >= 2:
        return max(0, x), max(0, y), min(int(shape[1]), x + w), min(int(shape[0]), y + h)
    return x, y, x + w, y + h


def _collect_haar_candidates(
    classifier: Any,
    cv2: Any,
    image_paths: list[Path],
) -> list[tuple[int, tuple[int, int, int, int], object]]:
    candidates: list[tuple[int, tuple[int, int, int, int], object]] = []
    for src in image_paths:
        if not src.is_file():
            continue
        img = cv2.imread(str(src))
        if img is None:
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        for box in classifier.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(20, 20)) or ():
            x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
            if w > 0 and h > 0:
                candidates.append((w * h, (x, y, w, h), img))
    return candidates


def extract_top_face_crops(
    image_paths: list[Path],
    out_dir: Path,
    *,
    max_faces: int = 4,
    crop_size: int = 192,
    file_prefix: str = "face",
) -> list[Path]:
    """Detect faces via OpenCV CascadeClassifier and save top crops."""
    try:
        import cv2  # type: ignore[import-not-found]
    except ImportError:
        return []
    if cv2 is None or not hasattr(cv2, "CascadeClassifier"):
        return []
    cascades_dir = getattr(getattr(cv2, "data", None), "haarcascades", "") or ""
    c_path = (
        str(Path(cascades_dir) / "haarcascade_frontalface_default.xml")
        if cascades_dir
        else "haarcascade_frontalface_default.xml"
    )
    classifier = cv2.CascadeClassifier(c_path)
    if classifier is None or (hasattr(classifier, "empty") and classifier.empty()):
        return []

    candidates = _collect_haar_candidates(classifier, cv2, image_paths)
    candidates.sort(key=lambda item: item[0], reverse=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    for idx, (_area, (x, y, w, h), img) in enumerate(candidates[: max(1, max_faces)], start=1):
        x0, y0, x1, y1 = _crop_box(img, x, y, w, h)
        if x1 > x0 and y1 > y0:
            dst = out_dir / f"{file_prefix}_{idx}.jpg"
            if cv2.imwrite(str(dst), cv2.resize(img[y0:y1, x0:x1], (crop_size, crop_size))):
                saved.append(dst)
    return saved


def _ensure_face_models(models_dir: Path, timeout: float = 8.0) -> tuple[Path, Path] | None:
    models_dir.mkdir(parents=True, exist_ok=True)
    yunet_path = models_dir / YUNET_MODEL_NAME
    sface_path = models_dir / SFACE_MODEL_NAME
    for path, url in ((yunet_path, YUNET_MODEL_URL), (sface_path, SFACE_MODEL_URL)):
        if path.is_file() and path.stat().st_size > 0:
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CronoFotos/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                return None
            tmp = path.with_suffix(".onnx.tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except Exception:
            return None
    return (yunet_path, sface_path) if yunet_path.is_file() and sface_path.is_file() else None


def _cosine_similarity(v1: list[float], v2: list[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 <= 0.0 or n2 <= 0.0:
        return 0.0
    return sum(a * b for a, b in zip(v1, v2, strict=False)) / (n1 * n2)


def _fallback_feature_and_crop(src: Path, crop_size: int = 192) -> tuple[list[float], bytes]:
    if Image is not None:
        try:
            with Image.open(src) as img:
                if ImageOps is not None:
                    img = ImageOps.exif_transpose(img)
                rgb = img.convert("RGB")
                w, h = rgb.size
                crop = rgb.crop((int(w * 0.2), int(h * 0.15), int(w * 0.8), int(h * 0.75)))
                thumb = crop.resize((crop_size, crop_size))
                bins = [0.0] * 24
                for r, g, b in thumb.resize((32, 32)).getdata():
                    bins[min(7, r // 32)] += 1.0
                    bins[8 + min(7, g // 32)] += 1.0
                    bins[16 + min(7, b // 32)] += 1.0
                buf = io.BytesIO()
                thumb.save(buf, format="JPEG", quality=82)
                return bins, buf.getvalue()
        except Exception:
            pass
    try:
        raw = src.read_bytes()
    except OSError:
        return [1.0] + [0.0] * 15, _FALLBACK_JPEG
    bins16 = [0.0] * 16
    for byte in (raw[24:] if len(raw) > 24 else raw)[:4096]:
        bins16[byte >> 4] += 1.0
    if sum(bins16) <= 0.0:
        bins16[0] = 1.0
    return bins16, (raw if raw.startswith(b"\xff\xd8") else _FALLBACK_JPEG)


def _init_sface(models_dir: Path) -> tuple[Any, Any, Any]:
    try:
        import cv2 as _cv2  # type: ignore[import-not-found]

        if _cv2 and hasattr(_cv2, "FaceDetectorYN") and hasattr(_cv2, "FaceRecognizerSF"):
            paths = _ensure_face_models(models_dir)
            if paths:
                det = _cv2.FaceDetectorYN.create(str(paths[0]), "", (320, 320), 0.7, 0.3, 5000)
                rec = _cv2.FaceRecognizerSF.create(str(paths[1]), "")
                return _cv2, det, rec
    except Exception:
        pass
    return None, None, None


def _extract_sface_features(
    cv2_mod: Any, detector: Any, recognizer: Any, src: Path, crop_size: int
) -> list[tuple[Any, Any, bytes | None]]:
    img = cv2_mod.imread(str(src))
    if img is None:
        return []
    shape = getattr(img, "shape", None)
    if shape and len(shape) >= 2:
        detector.setInputSize((int(shape[1]), int(shape[0])))
    _ret, faces = detector.detect(img)
    if faces is None or len(faces) == 0:
        return []
    out: list[tuple[Any, Any, bytes | None]] = []
    for fb in sorted(faces, key=lambda b: float(b[2]) * float(b[3]) if len(b) >= 4 else 0.0, reverse=True):
        x, y, w, h = int(fb[0]), int(fb[1]), int(fb[2]), int(fb[3])
        if w <= 0 or h <= 0:
            continue
        aligned = recognizer.alignCrop(img, fb)
        feat = recognizer.feature(aligned)
        x0, y0, x1, y1 = _crop_box(img, x, y, w, h)
        crop_img = img[y0:y1, x0:x1] if x1 > x0 and y1 > y0 else aligned
        out.append((feat, cv2_mod.resize(crop_img, (crop_size, crop_size)), None))
    return out


def _assign_face_to_cluster(
    clusters: list[dict[str, Any]],
    media_id: str,
    feat_or_vec: Any,
    cv_crop: Any,
    raw_bytes: bytes | None,
    *,
    use_sface: bool,
    recognizer: Any,
    cv2_mod: Any,
    threshold: float,
) -> None:
    best_cl = max(
        (
            (
                float(recognizer.match(feat_or_vec, cl["rep_feat"], getattr(cv2_mod, "FR_COSINE", 0)))
                if use_sface
                else _cosine_similarity(feat_or_vec, cl["rep_feat"]),
                cl,
            )
            for cl in clusters
        ),
        key=lambda pair: pair[0],
        default=(-1.0, None),
    )
    if best_cl[1] is not None and best_cl[0] >= threshold:
        if media_id not in best_cl[1]["media_ids"]:
            best_cl[1]["media_ids"].append(media_id)
    else:
        clusters.append(
            {
                "rep_feat": feat_or_vec,
                "cv_crop": cv_crop,
                "raw_crop_bytes": raw_bytes,
                "media_ids": [media_id],
            }
        )


def _persist_face_clusters(face_dir: Path, clusters: list[dict[str, Any]], cv2_mod: Any) -> list[dict[str, Any]]:
    clusters.sort(key=lambda c: len(c["media_ids"]), reverse=True)
    for old_f in face_dir.iterdir():
        if old_f.is_file() and old_f.suffix.lower() in {".json", ".jpg", ".jpeg", ".png"}:
            old_f.unlink(missing_ok=True)
    persisted: list[dict[str, Any]] = []
    for idx, cl in enumerate(clusters, start=1):
        cid = f"fc_{idx:03d}"
        crop_path = face_dir / f"{cid}.jpg"
        if cl["cv_crop"] is not None and cv2_mod is not None:
            cv2_mod.imwrite(str(crop_path), cl["cv_crop"])
        else:
            crop_path.write_bytes(cl["raw_crop_bytes"] or _FALLBACK_JPEG)
        rec = {
            "cluster_id": cid,
            "count": len(cl["media_ids"]),
            "media_ids": list(cl["media_ids"]),
            "label": "",
            "ignored": False,
            "crop_path": str(crop_path),
            "url": f"/api/faces/clusters/{cid}/image",
        }
        (face_dir / f"{cid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        persisted.append(rec)
    return persisted


def discover_frequent_faces(
    media_records: list[dict[str, Any]],
    data_dir: Path,
    *,
    progress_cb: Callable[[int, int, int], None] | None = None,
    cosine_threshold: float = 0.45,
    crop_size: int = 192,
) -> list[dict[str, Any]]:
    """Detect faces, cluster by embedding similarity, and persist top crops."""
    face_dir = data_dir / "face_clusters"
    face_dir.mkdir(parents=True, exist_ok=True)
    cv2_mod, detector, recognizer = _init_sface(data_dir / "models")
    use_sface = cv2_mod is not None and detector is not None and recognizer is not None
    threshold = cosine_threshold if use_sface else 0.90
    clusters: list[dict[str, Any]] = []
    total = len(media_records)

    for idx, item in enumerate(media_records, start=1):
        media_id, src = str(item.get("id") or ""), Path(str(item.get("source_path") or ""))
        if media_id and src.is_file():
            if use_sface:
                extracted = _extract_sface_features(cv2_mod, detector, recognizer, src, crop_size)
            else:
                vec, crop_bytes = _fallback_feature_and_crop(src, crop_size)
                extracted = [(vec, None, crop_bytes)]
            for feat_or_vec, cv_crop, raw_bytes in extracted:
                _assign_face_to_cluster(
                    clusters,
                    media_id,
                    feat_or_vec,
                    cv_crop,
                    raw_bytes,
                    use_sface=use_sface,
                    recognizer=recognizer,
                    cv2_mod=cv2_mod,
                    threshold=threshold,
                )
        if progress_cb is not None:
            progress_cb(idx, total, len(clusters))

    return _persist_face_clusters(face_dir, clusters, cv2_mod)
