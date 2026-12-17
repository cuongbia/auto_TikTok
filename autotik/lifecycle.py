"""Confirmed browser shutdown shared by workers and queued lease recovery."""
import time
from .browser import close_cdp_browser, cdp_process
from .models import AppError


def stop_profile(gpm, profile_id, cdp=None, process=None):
    metadata = getattr(gpm, "processes", None)
    if not process and isinstance(metadata, dict):
        process = metadata.get(str(profile_id))
        if not process and cdp:
            try:
                process = cdp_process(cdp)
            except Exception:
                pass
    for attempt in range(2):
        try:
            if process:
                gpm.close(profile_id, cdp=cdp, process=process)
            else:
                gpm.close(profile_id, cdp=cdp)
            return
        except Exception:
            if cdp:
                try:
                    identity = close_cdp_browser(cdp)
                    if isinstance(identity, dict):
                        process = process or identity
                except Exception:
                    pass
                for _ in range(5):
                    state = gpm.cdp_state(cdp, process) if process else gpm.cdp_state(cdp)
                    if state == "closed":
                        return
                    time.sleep(.2)
            if attempt == 0:
                time.sleep(.3)
    raise AppError("Chưa xác nhận Chrome đã đóng; đang tự thử đóng lại trước khi dùng proxy cho profile tiếp theo.")
