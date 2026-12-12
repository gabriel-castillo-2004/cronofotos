"""Minimal stdlib multipart/form-data parser without third-party dependencies."""

from __future__ import annotations

from email.parser import BytesParser
from email.policy import default as email_default_policy

from photo_organizer.services.smart_albums_service import ApiError


def parse_multipart_form(
    content_type: str,
    body: bytes,
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Parse a multipart/form-data body into (fields, files)."""
    if "multipart/form-data" not in (content_type or "").lower():
        raise ApiError(400, "Se requiere Content-Type multipart/form-data")
    header_blob = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = BytesParser(policy=email_default_policy).parsebytes(header_blob + body)
    if not msg.is_multipart():
        raise ApiError(400, "Cuerpo multipart inválido")
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        if (filename := part.get_filename()) is not None:
            files[str(name)] = (str(filename), payload)
        else:
            fields[str(name)] = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return fields, files
