import io
import mimetypes
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from .auth import (
    create_access_token,
    get_current_user,
    hash_password,
    normalize_identifier,
    verify_password,
)
from .config import BASE_DIR, QUOTA_BYTES
from .db import db_cursor, init_db
from .otp import issue_otp, verify_otp
from .storage import (
    StorageTarget,
    delete_object,
    get_local_path,
    get_presigned_get_url,
    resolve_storage_target,
    test_s3_connection,
    upload_bytes,
    upload_stream,
)

STATIC_DIR = BASE_DIR / "static"

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".avif", ".bmp"}
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".3gp"}

app = FastAPI(title="Lumina Photos", version="1.0.0")


@app.on_event("startup")
def on_startup() -> None:
    init_db()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_filename(name: str) -> str:
    base = Path(name or "untitled").name
    cleaned = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip()
    return cleaned or "untitled"


def _classify_media(filename: str, content_type: Optional[str]) -> tuple[str, str]:
    ext = Path(filename).suffix.lower()
    mime = (content_type or "").lower().split(";")[0].strip()
    if not mime or mime == "application/octet-stream":
        guessed, _ = mimetypes.guess_type(filename)
        mime = guessed or "application/octet-stream"

    if mime.startswith("image/") or ext in ALLOWED_IMAGE_EXTS:
        if not mime.startswith("image/"):
            mime = "image/jpeg"
        return "photo", mime

    if mime.startswith("video/") or ext in ALLOWED_VIDEO_EXTS:
        if not mime.startswith("video/"):
            mime = "video/mp4"
        return "video", mime

    raise HTTPException(
        status_code=400,
        detail=f"Unsupported file type '{filename}'. Only photos and videos are allowed.",
    )


def _generate_image_thumbnail(raw_bytes: bytes) -> tuple[Optional[bytes], Optional[int], Optional[int]]:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            width, height = img.size
            thumb = img.copy()
            thumb.thumbnail((520, 520))
            if thumb.mode not in ("RGB", "RGBA"):
                thumb = thumb.convert("RGB")
            out = io.BytesIO()
            thumb.save(out, format="WEBP", quality=80)
            return out.getvalue(), width, height
    except Exception:
        return None, None, None


def _user_payload(user: dict) -> dict:
    target = resolve_storage_target(user["id"])
    return {
        "id": user["id"],
        "name": user["name"],
        "email": user["email"],
        "phone": user["phone"],
        "storage_used_bytes": user["storage_used_bytes"],
        "quota_bytes": user["quota_bytes"],
        "storage_backend": target.backend,
        "storage_provider": target.provider_name,
        "storage_bucket": target.bucket,
    }


# ---------- Auth ----------

class OtpRequest(BaseModel):
    identifier: str
    purpose: str = "login"  # "register" or "login"


class RegisterRequest(BaseModel):
    name: str
    identifier: str
    password: str
    otp_code: str


class LoginRequest(BaseModel):
    identifier: str
    password: Optional[str] = None
    otp_code: Optional[str] = None


@app.post("/api/auth/request-otp")
def request_otp(body: OtpRequest):
    if body.purpose not in ("register", "login"):
        raise HTTPException(status_code=400, detail="Invalid OTP purpose.")
    kind, normalized = normalize_identifier(body.identifier)

    with db_cursor() as cur:
        cur.execute(f"SELECT id FROM users WHERE {kind} = ?", (normalized,))
        existing = cur.fetchone()

    if body.purpose == "register" and existing:
        raise HTTPException(
            status_code=409,
            detail=f"An account with this {kind} already exists. Please sign in.",
        )
    if body.purpose == "login" and not existing:
        raise HTTPException(
            status_code=404,
            detail="No account found with this email or phone number.",
        )

    channel = issue_otp(kind, normalized, body.purpose)
    return {
        "ok": True,
        "delivery": channel,
        "message": (
            f"OTP sent to your {kind}."
            if channel in ("email", "sms")
            else "OTP generated in server console (configure SMTP/Twilio env vars for live Email/SMS)."
        ),
    }


@app.post("/api/auth/register")
def register(body: RegisterRequest):
    name = body.name.strip()
    if not name or len(name) > 80:
        raise HTTPException(status_code=400, detail="Please enter a valid name (1-80 characters).")

    kind, normalized = normalize_identifier(body.identifier)
    pw_hash = hash_password(body.password)

    with db_cursor() as cur:
        cur.execute(f"SELECT id FROM users WHERE {kind} = ?", (normalized,))
        if cur.fetchone():
            raise HTTPException(
                status_code=409,
                detail=f"An account with this {kind} already exists. Please sign in.",
            )

    verify_otp(normalized, "register", body.otp_code)

    user_id = uuid.uuid4().hex
    now = _utc_now()
    email = normalized if kind == "email" else None
    phone = normalized if kind == "phone" else None

    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (id, name, email, phone, password_hash, is_verified, storage_used_bytes, quota_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)
            """,
            (user_id, name, email, phone, pw_hash, QUOTA_BYTES, now),
        )
        cur.execute(
            "SELECT id, name, email, phone, storage_used_bytes, quota_bytes, created_at FROM users WHERE id = ?",
            (user_id,),
        )
        user = dict(cur.fetchone())

    return {"token": create_access_token(user_id), "user": _user_payload(user)}


@app.post("/api/auth/login")
def login(body: LoginRequest):
    kind, normalized = normalize_identifier(body.identifier)
    with db_cursor() as cur:
        cur.execute(
            f"SELECT id, name, email, phone, password_hash, is_verified, storage_used_bytes, quota_bytes, created_at "
            f"FROM users WHERE {kind} = ?",
            (normalized,),
        )
        row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    if body.otp_code:
        verify_otp(normalized, "login", body.otp_code)
    elif body.password:
        if not verify_password(body.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials.")
    else:
        raise HTTPException(status_code=400, detail="Enter your password or a 6-digit OTP code.")

    user = dict(row)
    user.pop("password_hash", None)
    return {"token": create_access_token(user["id"]), "user": _user_payload(user)}


@app.get("/api/auth/me")
def me(current_user: dict = Depends(get_current_user)):
    return {"user": _user_payload(current_user)}


# ---------- Per-user Cloud Storage Configuration ----------

class CloudConfigRequest(BaseModel):
    provider_name: str
    endpoint_url: str = ""
    bucket: str
    region: str = "auto"
    access_key_id: str
    secret_access_key: str


@app.get("/api/cloud-config")
def get_cloud_config(current_user: dict = Depends(get_current_user)):
    target = resolve_storage_target(current_user["id"])
    with db_cursor() as cur:
        cur.execute(
            "SELECT provider_name, endpoint_url, bucket, region, access_key_id, updated_at "
            "FROM cloud_configs WHERE user_id = ?",
            (current_user["id"],),
        )
        row = cur.fetchone()
    return {
        "active_backend": target.backend,
        "active_provider": target.provider_name,
        "user_config": dict(row) if row else None,
    }


@app.put("/api/cloud-config")
def save_cloud_config(body: CloudConfigRequest, current_user: dict = Depends(get_current_user)):
    target = StorageTarget(
        backend="s3",
        provider_name=body.provider_name.strip() or "Custom S3 Cloud",
        endpoint_url=body.endpoint_url.strip(),
        bucket=body.bucket.strip(),
        region=body.region.strip() or "auto",
        access_key_id=body.access_key_id.strip(),
        secret_access_key=body.secret_access_key.strip(),
    )
    if not target.bucket or not target.access_key_id or not target.secret_access_key:
        raise HTTPException(status_code=400, detail="Bucket, Access Key ID, and Secret Access Key are required.")

    try:
        test_s3_connection(target)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Could not connect to cloud bucket: {exc}",
        ) from exc

    now = _utc_now()
    with db_cursor() as cur:
        cur.execute(
            """
            INSERT INTO cloud_configs (user_id, provider_name, endpoint_url, bucket, region, access_key_id, secret_access_key, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                provider_name = excluded.provider_name,
                endpoint_url = excluded.endpoint_url,
                bucket = excluded.bucket,
                region = excluded.region,
                access_key_id = excluded.access_key_id,
                secret_access_key = excluded.secret_access_key,
                updated_at = excluded.updated_at
            """,
            (
                current_user["id"],
                target.provider_name,
                target.endpoint_url,
                target.bucket,
                target.region,
                target.access_key_id,
                target.secret_access_key,
                now,
            ),
        )
    return {"ok": True, "user": _user_payload(current_user)}


@app.delete("/api/cloud-config")
def clear_cloud_config(current_user: dict = Depends(get_current_user)):
    with db_cursor() as cur:
        cur.execute("DELETE FROM cloud_configs WHERE user_id = ?", (current_user["id"],))
    return {"ok": True, "user": _user_payload(current_user)}


# ---------- Media Upload & Library ----------

@app.post("/api/media/upload")
async def upload_media(
    files: List[UploadFile] = File(...),
    taken_at: Optional[str] = Form(default=None),
    current_user: dict = Depends(get_current_user),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files provided.")

    target = resolve_storage_target(current_user["id"])
    created_items = []
    used_bytes = current_user["storage_used_bytes"]
    quota_bytes = current_user["quota_bytes"]

    for upload in files:
        safe_name = _sanitize_filename(upload.filename or "upload")
        media_type, mime_type = _classify_media(safe_name, upload.content_type)

        # Measure size without writing to local disk
        upload.file.seek(0, os.SEEK_END)
        size_bytes = upload.file.tell()
        upload.file.seek(0)

        if size_bytes <= 0:
            raise HTTPException(status_code=400, detail=f"File '{safe_name}' is empty.")

        if used_bytes + size_bytes > quota_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="50 GB storage quota exceeded. Delete items from Trash to free space.",
            )

        media_id = uuid.uuid4().hex
        ext = Path(safe_name).suffix.lower() or (".jpg" if media_type == "photo" else ".mp4")
        object_key = f"users/{current_user['id']}/media/{media_id}{ext}"
        thumb_key = None
        width = None
        height = None

        if media_type == "photo" and size_bytes <= 40 * 1024 * 1024:
            raw_bytes = await upload.read()
            thumb_bytes, width, height = _generate_image_thumbnail(raw_bytes)
            upload_bytes(target, object_key, raw_bytes, mime_type)
            if thumb_bytes:
                thumb_key = f"users/{current_user['id']}/thumbs/{media_id}.webp"
                upload_bytes(target, thumb_key, thumb_bytes, "image/webp")
        else:
            upload_stream(target, object_key, upload.file, mime_type)

        now = _utc_now()
        item_taken_at = taken_at or now
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO media (
                    id, user_id, filename, mime_type, media_type, size_bytes,
                    width, height, storage_backend, object_key, thumb_key,
                    is_favorite, is_trashed, taken_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (
                    media_id,
                    current_user["id"],
                    safe_name,
                    mime_type,
                    media_type,
                    size_bytes,
                    width,
                    height,
                    target.backend,
                    object_key,
                    thumb_key,
                    item_taken_at,
                    now,
                ),
            )
            cur.execute(
                "UPDATE users SET storage_used_bytes = storage_used_bytes + ? WHERE id = ?",
                (size_bytes, current_user["id"]),
            )
            used_bytes += size_bytes
            cur.execute("SELECT * FROM media WHERE id = ?", (media_id,))
            created_items.append(dict(cur.fetchone()))

    with db_cursor() as cur:
        cur.execute(
            "SELECT id, name, email, phone, storage_used_bytes, quota_bytes, created_at FROM users WHERE id = ?",
            (current_user["id"],),
        )
        updated_user = dict(cur.fetchone())

    return {"items": created_items, "user": _user_payload(updated_user)}


@app.get("/api/media")
def list_media(
    view: str = "photos",
    album_id: Optional[str] = None,
    q: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
):
    clauses = ["m.user_id = ?"]
    params: list = [current_user["id"]]

    if view == "trash":
        clauses.append("m.is_trashed = 1")
    else:
        clauses.append("m.is_trashed = 0")
        if view == "favorites":
            clauses.append("m.is_favorite = 1")
        elif view == "videos":
            clauses.append("m.media_type = 'video'")

    if q:
        clauses.append("LOWER(m.filename) LIKE ?")
        params.append(f"%{q.strip().lower()}%")

    if album_id:
        sql = (
            "SELECT m.* FROM media m "
            "INNER JOIN album_items ai ON ai.media_id = m.id "
            "INNER JOIN albums a ON a.id = ai.album_id "
            f"WHERE {' AND '.join(clauses)} AND a.id = ? AND a.user_id = ? "
            "ORDER BY m.taken_at DESC, m.created_at DESC"
        )
        params.extend([album_id, current_user["id"]])
    else:
        sql = (
            f"SELECT m.* FROM media m WHERE {' AND '.join(clauses)} "
            "ORDER BY m.taken_at DESC, m.created_at DESC"
        )

    with db_cursor() as cur:
        cur.execute(sql, tuple(params))
        rows = [dict(r) for r in cur.fetchall()]
    return {"items": rows}


def _get_owned_media(media_id: str, user_id: str) -> dict:
    with db_cursor() as cur:
        cur.execute("SELECT * FROM media WHERE id = ? AND user_id = ?", (media_id, user_id))
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Media item not found.")
    return dict(row)


def _serve_local_with_range(path: Path, mime_type: str, request: Request, download_name: Optional[str] = None):
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored file not found.")

    file_size = path.stat().st_size
    range_header = request.headers.get("range")
    headers = {"Accept-Ranges": "bytes"}
    if download_name:
        headers["Content-Disposition"] = f'attachment; filename="{download_name}"'

    if not range_header:
        return FileResponse(path, media_type=mime_type, headers=headers)

    match = re.match(r"bytes=(\d+)-(\d*)", range_header)
    if not match:
        return FileResponse(path, media_type=mime_type, headers=headers)

    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else file_size - 1
    end = min(end, file_size - 1)
    if start > end or start >= file_size:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})

    chunk_len = end - start + 1

    def iterfile():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = chunk_len
            while remaining > 0:
                data = f.read(min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    headers["Content-Length"] = str(chunk_len)
    return StreamingResponse(iterfile(), status_code=206, media_type=mime_type, headers=headers)


@app.get("/api/media/{media_id}/file")
def get_media_file(
    media_id: str,
    request: Request,
    download: bool = False,
    current_user: dict = Depends(get_current_user),
):
    item = _get_owned_media(media_id, current_user["id"])
    if item["storage_backend"] == "s3":
        target = resolve_storage_target(current_user["id"])
        url = get_presigned_get_url(target, item["object_key"])
        if url:
            return RedirectResponse(url=url, status_code=307)

    path = get_local_path(item["object_key"])
    return _serve_local_with_range(
        path,
        item["mime_type"],
        request,
        download_name=item["filename"] if download else None,
    )


@app.get("/api/media/{media_id}/thumb")
def get_media_thumb(
    media_id: str,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    item = _get_owned_media(media_id, current_user["id"])
    key = item["thumb_key"] or item["object_key"]
    mime = "image/webp" if item["thumb_key"] else item["mime_type"]
    if item["storage_backend"] == "s3":
        target = resolve_storage_target(current_user["id"])
        url = get_presigned_get_url(target, key)
        if url:
            return RedirectResponse(url=url, status_code=307)

    path = get_local_path(key)
    return _serve_local_with_range(path, mime, request)


class MediaPatchRequest(BaseModel):
    is_favorite: Optional[bool] = None
    is_trashed: Optional[bool] = None


@app.patch("/api/media/{media_id}")
def patch_media(media_id: str, body: MediaPatchRequest, current_user: dict = Depends(get_current_user)):
    _get_owned_media(media_id, current_user["id"])
    updates = []
    params: list = []

    if body.is_favorite is not None:
        updates.append("is_favorite = ?")
        params.append(1 if body.is_favorite else 0)

    if body.is_trashed is not None:
        updates.append("is_trashed = ?")
        params.append(1 if body.is_trashed else 0)
        updates.append("trashed_at = ?")
        params.append(_utc_now() if body.is_trashed else None)

    if not updates:
        raise HTTPException(status_code=400, detail="No updates provided.")

    params.extend([media_id, current_user["id"]])
    with db_cursor() as cur:
        cur.execute(
            f"UPDATE media SET {', '.join(updates)} WHERE id = ? AND user_id = ?",
            tuple(params),
        )
        cur.execute("SELECT * FROM media WHERE id = ?", (media_id,))
        updated = dict(cur.fetchone())
    return {"item": updated}


@app.delete("/api/media/{media_id}")
def delete_media_forever(media_id: str, current_user: dict = Depends(get_current_user)):
    item = _get_owned_media(media_id, current_user["id"])
    target = resolve_storage_target(current_user["id"])
    delete_object(target, item["object_key"])
    delete_object(target, item["thumb_key"])

    with db_cursor() as cur:
        cur.execute("DELETE FROM media WHERE id = ? AND user_id = ?", (media_id, current_user["id"]))
        cur.execute(
            "UPDATE users SET storage_used_bytes = MAX(0, storage_used_bytes - ?) WHERE id = ?",
            (item["size_bytes"], current_user["id"]),
        )
        cur.execute(
            "SELECT id, name, email, phone, storage_used_bytes, quota_bytes, created_at FROM users WHERE id = ?",
            (current_user["id"],),
        )
        user = dict(cur.fetchone())

    return {"ok": True, "user": _user_payload(user)}


@app.post("/api/media/empty-trash")
def empty_trash(current_user: dict = Depends(get_current_user)):
    target = resolve_storage_target(current_user["id"])
    with db_cursor() as cur:
        cur.execute(
            "SELECT id, object_key, thumb_key, size_bytes FROM media WHERE user_id = ? AND is_trashed = 1",
            (current_user["id"],),
        )
        trashed = cur.fetchall()

    freed = 0
    for row in trashed:
        delete_object(target, row["object_key"])
        delete_object(target, row["thumb_key"])
        freed += row["size_bytes"]

    with db_cursor() as cur:
        cur.execute("DELETE FROM media WHERE user_id = ? AND is_trashed = 1", (current_user["id"],))
        cur.execute(
            "UPDATE users SET storage_used_bytes = MAX(0, storage_used_bytes - ?) WHERE id = ?",
            (freed, current_user["id"]),
        )
        cur.execute(
            "SELECT id, name, email, phone, storage_used_bytes, quota_bytes, created_at FROM users WHERE id = ?",
            (current_user["id"],),
        )
        user = dict(cur.fetchone())

    return {"ok": True, "freed_bytes": freed, "user": _user_payload(user)}


# ---------- Albums ----------

class AlbumCreateRequest(BaseModel):
    title: str


class AlbumItemRequest(BaseModel):
    media_id: str


@app.get("/api/albums")
def list_albums(current_user: dict = Depends(get_current_user)):
    with db_cursor() as cur:
        cur.execute(
            """
            SELECT a.*,
                   COUNT(m.id) AS item_count,
                   (SELECT m2.id FROM album_items ai2
                    JOIN media m2 ON m2.id = ai2.media_id
                    WHERE ai2.album_id = a.id AND m2.is_trashed = 0
                    ORDER BY ai2.added_at DESC LIMIT 1) AS cover_media_id
            FROM albums a
            LEFT JOIN album_items ai ON ai.album_id = a.id
            LEFT JOIN media m ON m.id = ai.media_id AND m.is_trashed = 0
            WHERE a.user_id = ?
            GROUP BY a.id
            ORDER BY a.created_at DESC
            """,
            (current_user["id"],),
        )
        albums = [dict(r) for r in cur.fetchall()]
    return {"albums": albums}


@app.post("/api/albums")
def create_album(body: AlbumCreateRequest, current_user: dict = Depends(get_current_user)):
    title = body.title.strip()
    if not title or len(title) > 100:
        raise HTTPException(status_code=400, detail="Album title must be 1-100 characters.")
    album_id = uuid.uuid4().hex
    now = _utc_now()
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO albums (id, user_id, title, created_at) VALUES (?, ?, ?, ?)",
            (album_id, current_user["id"], title, now),
        )
        cur.execute("SELECT * FROM albums WHERE id = ?", (album_id,))
        album = dict(cur.fetchone())
    return {"album": album}


@app.delete("/api/albums/{album_id}")
def delete_album(album_id: str, current_user: dict = Depends(get_current_user)):
    with db_cursor() as cur:
        cur.execute("DELETE FROM albums WHERE id = ? AND user_id = ?", (album_id, current_user["id"]))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Album not found.")
    return {"ok": True}


@app.post("/api/albums/{album_id}/items")
def add_to_album(album_id: str, body: AlbumItemRequest, current_user: dict = Depends(get_current_user)):
    _get_owned_media(body.media_id, current_user["id"])
    with db_cursor() as cur:
        cur.execute("SELECT id FROM albums WHERE id = ? AND user_id = ?", (album_id, current_user["id"]))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Album not found.")
        cur.execute(
            "INSERT OR IGNORE INTO album_items (album_id, media_id, added_at) VALUES (?, ?, ?)",
            (album_id, body.media_id, _utc_now()),
        )
    return {"ok": True}


# ---------- Static SPA ----------
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
