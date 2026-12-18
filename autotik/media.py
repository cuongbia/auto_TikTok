import hashlib
from pathlib import Path
import random
import time

from .models import AppError

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def build_caption(account, files, settings):
    caption = ""
    if settings.get("caption_enabled", True):
        if settings["caption_mode"] == "templates":
            lines = [s.strip() for s in settings["captions"].splitlines() if s.strip()]
            if not lines:
                raise AppError("Danh sách caption mẫu đang trống.")
            caption = random.choice(lines)
        else:
            caption = settings["caption"]
        for token, value in {"{id}": account["account_id"], "{filename}": files[0].stem,
                             "{username}": account.get("info", {}).get("username", "")}.items():
            caption = caption.replace(token, str(value))
    tags = []
    if settings.get("hashtags_enabled", True):
        tags = list(dict.fromkeys("#" + s.lstrip("#") for s in settings["hashtags"].replace(",", " ").split() if s.lstrip("#")))
    text = " ".join(x for x in [caption.strip(), " ".join(tags)] if x)
    if len(text) > 2200:
        raise AppError("Caption và hashtag vượt 2200 ký tự. Rút ngắn nội dung trước khi đăng.")
    return text


def digest_file(path, check=lambda: None):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            check()
            h.update(chunk)
    return h.hexdigest()


def photo_range(settings):
    fallback = int(settings.get("photo_count") or 1)
    low = int(settings.get("photo_min") if settings.get("photo_min") is not None else fallback)
    high = int(settings.get("photo_max") if settings.get("photo_max") is not None else fallback)
    if low < 1 or high < 1 or low > high:
        raise AppError("Số ảnh tối thiểu không được lớn hơn tối đa (phải từ 1 đến 35).")
    return low, high


def reserve_media(store, account, settings, job_id, check=lambda: None):
    kind = settings["media_kind"]
    location = settings["media_dir"] if kind == "video" else (settings.get("photo_dir") or settings["media_dir"])
    if not location or not Path(location).is_dir():
        raise AppError("Chưa chọn thư mục ảnh hợp lệ." if kind == "photo" else "Chưa chọn thư mục nội dung hợp lệ.")
    root = Path(location)
    ext = VIDEO_EXTS if kind == "video" else PHOTO_EXTS
    files = [f for f in root.iterdir() if f.is_file() and f.suffix.lower() in ext and f.stat().st_size > 0]
    random.shuffle(files)
    if not files:
        raise AppError("Thư mục không có nội dung hợp lệ cho loại bài đã chọn.")
    if kind == "video":
        minimum, target = 1, 1
    else:
        minimum, maximum = photo_range(settings)
        target = random.randint(minimum, maximum)
    chosen = []
    try:
        for file in files:
            check()
            digest = digest_file(file, check)
            # Captions for the whole photo set are unified after reservation.
            if store.claim_media(digest, account["key"], job_id, str(file.resolve()), "", settings["allow_shared_media"]):
                chosen.append(file)
            if len(chosen) == target:
                break
        if len(chosen) < minimum:
            raise AppError("Không đủ nội dung chưa đăng/chưa giữ chỗ. Kiểm tra lịch sử hoặc bổ sung file.")
        caption = build_caption(account, chosen, settings)
        with store.guard, store.db:
            store.db.execute("UPDATE media_claims SET caption=? WHERE job_id=?", (caption, job_id))
        return chosen, caption
    except Exception:
        store.release_unsubmitted(job_id)
        raise


def queue_posted_video_cleanup(store, job_id, wait_seconds=60):
    for record in store.job_media(job_id):
        if record["state"] in ("confirmed", "confirmed_manual") and Path(record["path"]).suffix.lower() in VIDEO_EXTS:
            store.queue_cleanup(record["digest"], record["path"], time.time()+wait_seconds, job_id=job_id)


def queue_posted_photo_cleanup(store, job_id, wait_seconds=60):
    for record in store.job_media(job_id):
        if record["state"] in ("confirmed", "confirmed_manual") and Path(record["path"]).suffix.lower() in PHOTO_EXTS:
            store.queue_cleanup(record["digest"], record["path"], time.time()+wait_seconds, job_id=job_id)


def cleanup_posted_videos(store, report=lambda text: None):
    """Delete only the confirmed bytes, after the hold, with no other reader job."""
    for record in store.pending_cleanup():
        if not store.acquire_cleanup(record):
            continue
        path = Path(record["path"])
        try:
            if not path.exists():
                store.cleanup_result(record, "deleted")
                continue
            if path.is_symlink() or not path.is_file():
                store.cleanup_result(record, "retained", "Giữ file liên kết hoặc đường dẫn không phải file")
                continue
            before = path.stat()
            digest = digest_file(path)
            after = path.stat()
            if digest != record["digest"] or (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                store.cleanup_result(record, "retained", "Giữ file vì nội dung đã thay đổi sau khi đăng")
                report("Giữ video gốc vì file đã được thay đổi sau khi đăng")
                continue
            path.unlink()
            store.cleanup_result(record, "deleted")
            report("Đã xóa video gốc sau khi xác nhận đăng và hết thời gian chờ")
        except OSError:
            store.cleanup_result(record, "pending", "Chưa xóa được video; sẽ kiểm tra lại sau")
            report("Video đã đăng; chưa xóa được file gốc, đã lưu yêu cầu dọn lại")
