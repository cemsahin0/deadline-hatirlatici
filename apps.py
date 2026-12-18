"""Mail ve Takvim'i kullanıcıyı rahatsız etmeden kullanmak için yardımcılar.

Kapalı bir uygulamaya AppleScript ile soru sorulunca macOS onu penceresiyle açar. Bunun yerine:
uygulama zaten açıksa dokunulmaz; kapalıysa gizli açılır, iş bitince tekrar kapatılır.
"""
import subprocess
import time
from contextlib import contextmanager

MAIL = "com.apple.mail"
CALENDAR = "com.apple.iCal"


def _app(bundle_id):
    from AppKit import NSRunningApplication
    from Foundation import NSDate, NSRunLoop
    # Döngüyü kısa çalıştır ki açık/gizli bilgisi güncel olsun
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
    found = [a for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
             if not a.isTerminated()]
    return found[0] if found else None


def is_running(bundle_id):
    return _app(bundle_id) is not None


@contextmanager
def quietly(bundle_id, settle=0):
    """Uygulama kapalıysa gizli aç, bloktan çıkınca kapat. settle: açıldıktan sonra beklenecek saniye."""
    opened = not is_running(bundle_id)
    if opened:
        subprocess.run(["open", "-g", "-j", "-b", bundle_id], check=True, timeout=60)
        for _ in range(60):
            app = _app(bundle_id)
            if app and app.isFinishedLaunching():
                break
            time.sleep(0.5)
        time.sleep(settle)
    try:
        yield opened
    finally:
        app = _app(bundle_id) if opened else None
        # Bu arada kullanıcı uygulamayı öne getirdiyse kullanıyordur: açık bırak
        if app and app.isHidden():
            app.terminate()
            # Tam kapanmasını bekle: kapanırken gelen bir soru onu yeniden açtırır
            for _ in range(40):
                if not is_running(bundle_id):
                    break
                time.sleep(0.5)
