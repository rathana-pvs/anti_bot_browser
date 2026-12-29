import os
import shutil
import uuid
from pathlib import Path
from fastapi import APIRouter, Body, HTTPException, UploadFile, File
from backend.config import SHARED_MEDIA_DIR

router = APIRouter(prefix="/api/media", tags=["media"])

VIDEO_EXTS = {".mp4", ".mov", ".webm"}

@router.post("/upload")
def upload_media(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    SHARED_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    uploaded = []

    for file in files:
        ext = Path(file.filename or "").suffix.lower()
        is_video = ext in VIDEO_EXTS
        original_name = Path((file.filename or "media").replace("\\", "/")).name
        clean_filename = f"{uuid.uuid4().hex}_{original_name}"
        dest_path = SHARED_MEDIA_DIR / clean_filename

        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        size = dest_path.stat().st_size
        uploaded.append({
            "filename": clean_filename,
            "original_name": file.filename,
            "size_bytes": size,
            "type": "reel" if is_video else "photo",
            "url": f"/shared_media/{clean_filename}",
            "path": str(dest_path),
        })

    return {"success": True, "count": len(uploaded), "files": uploaded}


MAX_FOLDER_VIDEOS = 500


@router.post("/import-folder")
def import_folder(payload: dict = Body(...)):
    """Copy the videos directly inside a folder the person picked into shared media, in name order.
    Other files and subfolders are left alone; `skipped` counts the other files."""
    folder = Path(str(payload.get("folder") or "").strip()).expanduser()
    if not str(payload.get("folder") or "").strip() or not folder.is_dir():
        raise HTTPException(status_code=400, detail="Folder not found.")
    try:
        entries = sorted((item for item in folder.iterdir() if item.is_file() and not item.name.startswith(".")),
                         key=lambda item: item.name.lower())
    except OSError:
        raise HTTPException(status_code=400, detail="The folder could not be read.") from None
    videos = [item for item in entries if item.suffix.lower() in VIDEO_EXTS and item.stat().st_size > 0]
    if not videos:
        raise HTTPException(status_code=400, detail="No MP4, MOV or WebM videos in that folder.")
    if len(videos) > MAX_FOLDER_VIDEOS:
        raise HTTPException(status_code=400, detail=f"That folder has {len(videos)} videos; use a folder with at most {MAX_FOLDER_VIDEOS}.")
    SHARED_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    imported = []
    for video in videos:
        clean_filename = f"{uuid.uuid4().hex}_{video.name}"
        dest_path = SHARED_MEDIA_DIR / clean_filename
        try:
            shutil.copyfile(video, dest_path)
        except OSError:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"{video.name} could not be copied.") from None
        imported.append({
            "filename": clean_filename,
            "original_name": video.name,
            "size_bytes": dest_path.stat().st_size,
            "type": "reel",
            "url": f"/shared_media/{clean_filename}",
            "path": str(dest_path),
        })
    return {"success": True, "count": len(imported), "files": imported, "skipped": len(entries) - len(videos)}


@router.get("/list")
def list_media():
    if not SHARED_MEDIA_DIR.exists():
        return []

    result = []
    for item in SHARED_MEDIA_DIR.iterdir():
        if item.is_file() and not item.name.startswith("."):
            ext = item.suffix.lower()
            is_video = ext in VIDEO_EXTS
            stat = item.stat()
            result.append({
                "filename": item.name,
                "size_bytes": stat.st_size,
                "created_at": stat.st_ctime,
                "type": "reel" if is_video else "photo",
            })

    result.sort(key=lambda x: x["created_at"], reverse=True)
    return result
