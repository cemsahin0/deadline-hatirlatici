#!/usr/bin/env python3
"""Masaüstü post-it: data/deadlines.json'daki yaklaşan deadline'ları gösterir."""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tkinter as tk
from pathlib import Path

import sites

BASE = Path(__file__).resolve().parent
# Kayıtlar iCloud'un dokunmadığı yerde: Belgeler/Masaüstü iCloud'daysa macOS dosyaları buluta alıp
# Mac'ten silebiliyor ve arka plandaki tarama onları okuyamıyor.
DATA = Path(os.environ.get("DEADLINE_DATA") or
            Path.home() / "Library/Application Support/Deadline Hatirlatici/data")
OUT_FILE = DATA / "deadlines.json"
DONE_FILE = DATA / "done.json"
WIN_FILE = DATA / "window.json"
SITES_FILE = DATA / "sites.txt"
STATE_FILE = DATA / "state.json"
MANUAL_FILE = DATA / "manual.json"      # kendi eklediğin gizli deadline'lar: hiçbir yere gönderilmez
SETTINGS_FILE = DATA / "settings.json"  # {"allowed_senders": [...]}
WINDOW_DAYS = 30
TR_MONTH_PREFIX = ["oca", "şub", "mar", "nis", "may", "haz", "tem", "ağu", "eyl", "eki", "kas", "ara"]
FILE_TYPES = ('{"com.adobe.pdf", "org.openxmlformats.wordprocessingml.document", "com.microsoft.word.doc", '
              '"public.rtf", "public.plain-text", "org.oasis-open.opendocument.text"}')

YELLOW = "#FFF59D"
EDGE = "#D9C64A"      # kağıdın sağ/alt kenarı (gölge hissi)
TAPE = "#F3EFD9"      # üstteki bant
LINE = "#EBDB6A"
INK = "#3E3A1F"
MUTED = "#7A7350"
RED = "#D84315"
ORANGE = "#EF8F00"
GREEN = "#558B2F"
WIDTH, HEIGHT = 340, 460   # varsayılan boyut (köşeden sürükleyerek değiştirilebilir)
MIN_W, MIN_H = 300, 170
REFRESH_MS = 60_000
PIN_MS = 2_000

TR_MONTHS = ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"]
TR_DAYS = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]


def hide_dock_icon():
    """Dock'ta roket ikonu çıkmasın (pyobjc kuruluysa)."""
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:
        pass


_ACTIVITY = None


def disable_app_nap():
    """macOS arka plandaki uygulamaları uyutuyor (App Nap); uyuyan post-it masaüstüne dönünce
    kendini 1-2 sn geç çiziyordu. Uyumasın (uyku/ekran kapanmasını engellemez)."""
    global _ACTIVITY
    try:
        from Foundation import NSProcessInfo, NSActivityUserInitiatedAllowingIdleSystemSleep
        _ACTIVITY = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            NSActivityUserInitiatedAllowingIdleSystemSleep, "Masaüstü post-it'i her an görünür kalsın")
    except Exception as e:
        print("App Nap kapatılamadı:", repr(e), flush=True)


def _desktop_level():
    """Masaüstü ikonlarının hemen üstündeki pencere seviyesi. CoreGraphics'e doğrudan sorulur
    (büyük Quartz paketini yüklemeye gerek yok)."""
    import ctypes
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGWindowLevelForKey.restype = ctypes.c_int32
    cg.CGWindowLevelForKey.argtypes = [ctypes.c_int32]
    return cg.CGWindowLevelForKey(18) + 1   # 18 = kCGDesktopIconWindowLevelKey


DESKTOP_LEVEL = _desktop_level()


class DesktopSpaces:
    """Post-it'i sadece normal masaüstü alanlarına (Spaces) koyar, tam ekran uygulama alanlarına değil.

    "Tüm masaüstlerinde görün" ayarlı pencereler masaüstüne geçiş animasyonunda görünmüyor, geçiş
    bitince 1-2 sn sonra çiziliyor. Pencere doğrudan masaüstü alanına ait olursa masaüstüyle birlikte
    kayarak gelir. macOS'un (resmi olmayan ama yaygın kullanılan) CGS fonksiyonlarıyla yapılır;
    çalışmazsa eski yönteme (tüm masaüstleri) dönülür."""

    def __init__(self):
        import ctypes
        self.ct = ctypes
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGSMainConnectionID.restype = ctypes.c_int
        for name in ("CGSCopyManagedDisplaySpaces",):
            getattr(cg, name).restype = ctypes.c_void_p
            getattr(cg, name).argtypes = [ctypes.c_int]
        cg.CGSCopySpacesForWindows.restype = ctypes.c_void_p
        cg.CGSCopySpacesForWindows.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        for name in ("CGSAddWindowsToSpaces", "CGSRemoveWindowsFromSpaces"):
            getattr(cg, name).restype = None
            getattr(cg, name).argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.cg, self.cf, self.cid = cg, cf, cg.CGSMainConnectionID()

    def _take(self, ptr):
        """CGSCopy* sonucunu Python nesnesine çevir ve sahipliği dengele (bellek sızmasın)."""
        import objc
        if not ptr:
            return []
        obj = objc.objc_object(c_void_p=ptr)
        out = [dict(x) if hasattr(x, "keys") else x for x in obj]
        self.cf.CFRelease(ptr)
        return out

    def desktops(self):
        ids = []
        for disp in self._take(self.cg.CGSCopyManagedDisplaySpaces(self.cid)):
            ids += [int(sp["ManagedSpaceID"]) for sp in disp["Spaces"] if int(sp["type"]) == 0]
        return ids

    def _arr(self, nums):
        import objc
        from Foundation import NSArray
        a = NSArray.arrayWithArray_([int(n) for n in nums])
        return a, objc.pyobjc_id(a)

    def window_spaces(self, wid):
        a, p = self._arr([wid])
        return [int(x) for x in self._take(self.cg.CGSCopySpacesForWindows(self.cid, 7, p))]

    def place(self, wid):
        want = set(self.desktops())
        if not want:
            return
        have = set(self.window_spaces(wid))
        if have == want:
            return
        w, wp = self._arr([wid])
        if want - have:
            s, sp = self._arr(want - have)
            self.cg.CGSAddWindowsToSpaces(self.cid, wp, sp)
        if have - want:
            s, sp = self._arr(have - want)
            self.cg.CGSRemoveWindowsFromSpaces(self.cid, wp, sp)


try:
    SPACES = DesktopSpaces()
    SPACES.desktops()
except Exception as _e:
    print("Masaüstü alanları okunamadı, tüm masaüstleri modu:", repr(_e), flush=True)
    SPACES = None


def pin_to_desktop():
    """Post-it'i masaüstü katmanına koy: uygulama pencerelerinin ALTINDA, masaüstü ikonlarının
    üstünde kalır; tüm masaüstlerinde (Spaces) görünür, Cmd-Tab/Mission Control'de çıkmaz."""
    try:
        from AppKit import NSApplication
        # Stationary | IgnoresCycle; masaüstü alanları okunamazsa CanJoinAllSpaces de (eski yöntem)
        behavior = (1 << 4) | (1 << 6) | (0 if SPACES else (1 << 0))
        for w in NSApplication.sharedApplication().windows():
            # Sadece farklıysa değiştir: her seferinde yeniden yazmak masaüstü geçişlerinde
            # pencerenin kaybolup geç gelmesine yol açıyor
            if w.level() != DESKTOP_LEVEL:
                w.setLevel_(DESKTOP_LEVEL)
            if w.collectionBehavior() != behavior:
                w.setCollectionBehavior_(behavior)
            if w.canHide():
                w.setCanHide_(False)   # "Diğerlerini gizle" (Cmd-Opt-H) post-it'i gizlemesin
            if not w.hasShadow():
                w.setHasShadow_(True)
            if SPACES and w.isVisible():
                SPACES.place(w.windowNumber())
    except Exception as e:
        if not getattr(pin_to_desktop, "_warned", False):  # log'u doldurmasın: bir kere yaz
            pin_to_desktop._warned = True
            print("pin_to_desktop hatası:", repr(e), flush=True)


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def parse_tr_date(text, today=None):
    """'25.11', '25.11.2026 23:59', '25/11', '2026-11-25', '25 Kasım 14:00' → (YYYY-MM-DD, 'HH:MM' ya da '')."""
    import re
    today = today or dt.date.today()
    t = text.strip().lower().replace("i̇", "i")
    tm = ""
    m = re.search(r"(\d{1,2})[:.](\d{2})\s*$", t)
    if m and re.search(r"\d\s+\d{1,2}[:.]\d{2}\s*$|[a-zçğıöşü]\s+\d{1,2}[:.]\d{2}\s*$", t):
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            tm = f"{h:02d}:{mi:02d}"
            t = t[:m.start()].strip()
    rel = {"bugün": 0, "bugun": 0, "yarın": 1, "yarin": 1}
    if t in rel:
        return (today + dt.timedelta(days=rel[t])).isoformat(), tm
    y = None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?", t)
        if m:
            d, mo = int(m.group(1)), int(m.group(2))
            y = int(m.group(3)) if m.group(3) else None
        else:
            m = re.fullmatch(r"(\d{1,2})\s+([a-zçğıöşü]+)(?:\s+(\d{4}))?", t)
            if not m:
                return None
            d = int(m.group(1))
            mo = next((i + 1 for i, p in enumerate(TR_MONTH_PREFIX) if m.group(2).startswith(p)), None)
            if mo is None:
                return None
            y = int(m.group(3)) if m.group(3) else None
    if y is not None and y < 100:
        y += 2000
    try:
        day = dt.date(y or today.year, mo, d)
        if y is None and day < today:   # yıl yazılmadıysa ve tarih geçtiyse: gelecek yıl
            day = dt.date(today.year + 1, mo, d)
    except ValueError:
        return None
    return day.isoformat(), tm


def current_occurrence(m, today=None):
    """Haftalık tekrar eden kendi notun için sıradaki tarih: bugünden itibaren, en son ✓ ile
    bitirdiğin haftadan sonraki ilk hafta. Tekrarsız notlar olduğu gibi döner."""
    if m.get("repeat") != "weekly":
        return m
    today = today or dt.date.today()
    d = dt.date.fromisoformat(m["deadline_date"])
    if d < today:
        d += dt.timedelta(weeks=-(-(today - d).days // 7))
    done_until = m.get("done_until", "")
    while d.isoformat() <= done_until:
        d += dt.timedelta(weeks=1)
    return {**m, "deadline_date": d.isoformat(), "source": "🔁 her hafta · 🔒 kendi notun"}


def item_key(d):
    return f"{d['title'].strip().lower()}|{d['deadline_date']}"


class PostIt:
    def __init__(self, root):
        self.root = root
        self.done = set(read_json(DONE_FILE, []))
        self.last_mtime = None

        self.collapsed = False
        root.title("Deadline'lar")
        root.overrideredirect(True)          # başlık çubuğu yok: gerçek post-it gibi
        root.configure(bg=EDGE)
        root.resizable(False, False)
        self.w, self.h = WIDTH, HEIGHT
        self.place_window()

        # Kenar (gölge hissi) + kağıt
        self.paper = tk.Frame(root, bg=YELLOW)
        self.paper.pack(fill="both", expand=True, padx=(0, 2), pady=(0, 2))

        # Üstte bant
        tape_row = tk.Frame(self.paper, bg=YELLOW, height=14)
        tape_row.pack(fill="x")
        tk.Frame(tape_row, bg=TAPE, width=90, height=14).place(relx=0.5, y=0, anchor="n")

        header = tk.Frame(self.paper, bg=YELLOW)
        header.pack(fill="x")
        self.title_lbl = tk.Label(header, text="Yaklaşan Deadline'lar", bg=YELLOW, fg=INK,
                                  font=("Marker Felt", 18))
        self.title_lbl.pack(side="left", padx=12, pady=(0, 2))
        self.btn_collapse = self.icon_button(header, "–", self.toggle_collapse)
        self.btn_refresh = self.icon_button(header, "⟳", self.refresh_mail)
        self.btn_site = self.icon_button(header, "🔗", self.add_site)
        self.btn_file = self.icon_button(header, "📎", self.add_file)
        # Butonlar önce yerleşsin; yer daralırsa başlık kısalsın, butonlar kaybolmasın
        self.title_lbl.pack_forget()
        self.title_lbl.config(anchor="w")
        self.title_lbl.pack(side="left", fill="x", expand=True, padx=12, pady=(0, 2))
        self.hint(self.btn_collapse, "Küçült / büyüt")
        self.hint(self.btn_refresh, "Mailleri şimdi tara")
        self.hint(self.btn_site, "Ders sitesi ekle (hoca duyuruları sitesine koyuyorsa)")
        self.hint(self.btn_file, "PDF / Word dosyası ekle (syllabus, ödev dosyası…)")
        tk.Frame(self.paper, bg=LINE, height=1).pack(fill="x", padx=12)

        # Alt bilgi en alta sabit (pencere küçülünce önce liste küçülsün)
        self.footer = tk.Label(self.paper, text="", bg=YELLOW, fg=MUTED, font=("Helvetica", 10),
                               anchor="w")
        self.footer.pack(side="bottom", fill="x", padx=(12, 22), pady=(0, 10))

        # Kaydırılabilir liste: Canvas içinde çerçeve + ince kaydırma çubuğu
        self.body_wrap = tk.Frame(self.paper, bg=YELLOW)
        self.body_wrap.pack(fill="both", expand=True, padx=(12, 4), pady=(6, 2))
        self.canvas = tk.Canvas(self.body_wrap, bg=YELLOW, highlightthickness=0, bd=0,
                                width=10, height=10, yscrollincrement=12)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sb = tk.Scrollbar(self.body_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.sb.set)
        self.body = tk.Frame(self.canvas, bg=YELLOW)
        self.body_id = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.scrollable = False
        root.bind_all("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<Configure>", lambda e: self.fit_list())

        # Sağ alt köşede boyutlandırma tutamacı
        self.grip = tk.Label(self.paper, text="◢", bg=YELLOW, fg=EDGE, font=("Helvetica", 13))
        try:
            self.grip.config(cursor="bottom_right_corner")
        except tk.TclError:
            pass
        self.grip.place(relx=1.0, rely=1.0, anchor="se", x=-3, y=-2)
        self.grip.bind("<ButtonPress-1>", self.resize_start)
        self.grip.bind("<B1-Motion>", self.resize_move)
        self.grip.bind("<ButtonRelease-1>", self.resize_end)

        # Sağ tık menüsü
        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="🔒 Kendim ekle (gizli)…", command=self.add_manual)
        self.menu.add_command(label="Mailleri şimdi tara", command=self.refresh_mail)
        self.menu.add_command(label="Ders sitesi ekle…", command=self.add_site)
        self.menu.add_command(label="Dosya ekle (PDF, Word)…", command=self.add_file)
        self.menu.add_command(label="Siteleri, dosyaları, notları yönet…", command=self.manage_sites)
        self.menu.add_command(label="Hangi mailler okunsun? (gizlilik)…", command=self.privacy_settings)
        self.calendar_on = tk.BooleanVar(value=bool(read_json(SETTINGS_FILE, {}).get("calendar")))
        self.menu.add_checkbutton(label="📅 Mac Takvimine ekle", variable=self.calendar_on,
                                  command=self.toggle_calendar)
        self.menu.add_separator()
        self.menu.add_command(label="Bitti işaretlenenleri geri getir", command=self.restore_done)
        self.menu.add_separator()
        self.menu.add_command(label="Post-it'i sağ üst köşeye geri al", command=self.reset_position)
        self.menu.add_command(label="Kapat (bir sonraki açılışta geri gelir)", command=self.on_close)
        # Sürükleyerek taşıma: kağıdın herhangi bir yerinden
        self.drag_from = None
        self.resize_from = None
        for w in (self.paper, tape_row, header, self.title_lbl, self.footer, self.body, self.canvas):
            self.make_draggable(w)

        self.render(force=True)
        self.root.update_idletasks()
        pin_to_desktop()
        self.root.after(300, pin_to_desktop)
        self.root.after(REFRESH_MS, self.tick)
        self.root.after(PIN_MS, self.keep_pinned)
        if "allowed_senders" not in read_json(SETTINGS_FILE, {}):
            self.root.after(1500, self.first_run_privacy)

    def make_draggable(self, w):
        w.bind("<ButtonPress-1>", self.drag_start, add="+")
        w.bind("<B1-Motion>", self.drag_move, add="+")
        w.bind("<ButtonRelease-1>", self.drag_end, add="+")
        w.bind("<Button-2>", self.show_menu, add="+")
        w.bind("<Button-3>", self.show_menu, add="+")
        w.bind("<Control-Button-1>", self.show_menu, add="+")

    def drag_start(self, e):
        # Konumu kendimiz tutuyoruz: macOS'ta winfo_x/y bazen yanlış dönüyor ve pencere sıçrıyordu
        self.drag_from = (e.x_root, e.y_root, self.x, self.y)
        self.dragged = False

    def drag_move(self, e):
        if not self.drag_from:
            return
        x0, y0, wx, wy = self.drag_from
        dx, dy = e.x_root - x0, e.y_root - y0
        if not self.dragged and abs(dx) < 4 and abs(dy) < 4:
            return   # dokunma/tıklama: pencere yerinden oynamasın
        self.dragged = True
        self.move_to(wx + dx, wy + dy)

    def drag_end(self, e):
        if self.drag_from and self.dragged:
            self.save_window()
        self.drag_from = None

    def move_to(self, x, y):
        """Pencereyi taşı; en az bir kısmı ekranda ve başlığı menü çubuğunun altında kalsın."""
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.x = int(min(max(x, 80 - self.w), sw - 80))
        self.y = int(min(max(y, 40), sh - 80))
        self.root.geometry(f"+{self.x}+{self.y}")

    def reset_position(self):
        self.move_to(self.root.winfo_screenwidth() - self.w - 30, 60)
        self.save_window()

    def resize_start(self, e):
        self.resize_from = (e.x_root, e.y_root, self.w, self.h)

    def resize_move(self, e):
        if not self.resize_from:
            return
        x0, y0, w0, h0 = self.resize_from
        self.w = max(MIN_W, w0 + e.x_root - x0)
        self.h = max(MIN_H, h0 + e.y_root - y0)
        self.root.geometry(f"{self.w}x{self.h}")

    def resize_end(self, e):
        self.resize_from = None
        self.save_window()
        self.render(force=True)   # yazıları yeni genişliğe göre yeniden sar

    def show_menu(self, e):
        self.menu.tk_popup(e.x_root, e.y_root)


    def toggle_collapse(self):
        self.collapsed = not self.collapsed
        if self.collapsed:
            self.body_wrap.pack_forget()
            self.footer.pack_forget()
            self.grip.place_forget()
            self.root.update_idletasks()
            self.root.geometry(f"{self.w}x{self.paper.winfo_reqheight() + 8}")
        else:
            self.footer.pack(side="bottom", fill="x", padx=(12, 22), pady=(0, 10))
            self.body_wrap.pack(fill="both", expand=True, padx=(12, 4), pady=(6, 2))
            self.grip.place(relx=1.0, rely=1.0, anchor="se", x=-3, y=-2)
            self.root.geometry(f"{self.w}x{self.h}")
        self.btn_collapse.config(text="+" if self.collapsed else "–")
        self.update_title()

    def on_wheel(self, e):
        if not self.scrollable or self.collapsed:
            return
        d = e.delta if abs(e.delta) < 120 else e.delta // 120
        self.canvas.yview_scroll(-d if d else 0, "units")

    def fit_list(self):
        """Liste pencereye sığmazsa kaydırma çubuğunu göster."""
        if getattr(self, "_fitting", False):
            return
        self._fitting = True
        try:
            self.root.update_idletasks()
            avail = self.canvas.winfo_height()
            h = self.body.winfo_reqheight()
            want = h > avail + 1
            if want != self.scrollable:
                self.scrollable = want
                if want:
                    self.sb.pack(side="right", fill="y")
                else:
                    self.sb.pack_forget()
                self.root.update_idletasks()
            w = self.canvas.winfo_width()
            self.canvas.itemconfigure(self.body_id, width=w)
            self.canvas.configure(scrollregion=(0, 0, w, max(h, avail)))
        finally:
            self._fitting = False

    def undo_done(self, d):
        self.done.discard(item_key(d))
        DONE_FILE.write_text(json.dumps(sorted(self.done), ensure_ascii=False))
        self.render(force=True)
        self.sync_calendar_soon()

    def restore_done(self):
        self.done.clear()
        DONE_FILE.write_text("[]")
        self.render(force=True)
        self.sync_calendar_soon()

    def update_title(self):
        n = getattr(self, "count", 0)
        urgent = getattr(self, "urgent", 0)
        txt = "Yaklaşan Deadline'lar"
        if self.collapsed:
            txt = f"{n} deadline" + (f" · {urgent} acil!" if urgent else "")
        self.title_lbl.config(text=txt, fg=RED if self.collapsed and urgent else INK)

    # ---- pencere --------------------------------------------------------
    def place_window(self):
        pos = read_json(WIN_FILE, {})
        self.w = max(MIN_W, int(pos.get("w", WIDTH)))
        self.h = max(MIN_H, int(pos.get("h", HEIGHT)))
        self.root.geometry(f"{self.w}x{self.h}")
        if "x" in pos:
            self.move_to(int(pos["x"]), int(pos["y"]))
        else:
            self.move_to(self.root.winfo_screenwidth() - self.w - 30, 60)

    def save_window(self):
        WIN_FILE.write_text(json.dumps({"x": self.x, "y": self.y, "w": self.w, "h": self.h}))

    def on_close(self):
        self.save_window()
        self.root.destroy()

    def icon_button(self, parent, text, cmd):
        b = tk.Label(parent, text=text, bg=YELLOW, fg=MUTED, font=("Helvetica", 16), cursor="hand2")
        b.pack(side="right", padx=(0, 10))
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.config(fg=INK))
        b.bind("<Leave>", lambda e: b.config(fg=MUTED))
        return b


    # ---- veri -----------------------------------------------------------
    def refresh_mail(self, sites_now=False):
        if self.scanning():
            self.flash("Zaten taranıyor, bitince liste kendiliğinden yenilenecek")
            return
        self.scan_started = True   # süreç kendini kaydedene kadar da "taranıyor" görünsün
        self.watch_scan()
        cmd = [sys.executable, str(BASE / "deadline_reminder.py"), "--mail-now"] + (["--sites-now"] if sites_now else [])
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=BASE)

    def hint(self, widget, text):
        """Butonun üstüne gelince ne işe yaradığını alt satırda göster."""
        def enter(e):
            self.hovering = True
            self.footer.config(text=text, fg=MUTED)
        def leave(e):
            self.hovering = False
            self.show_footer()
        widget.bind("<Enter>", enter, add="+")
        widget.bind("<Leave>", leave, add="+")

    # ---- alt satır ve tarama durumu --------------------------------------
    SPIN = "◐◓◑◒"

    def show_footer(self):
        """Alt satırı güncel duruma göre yaz: tarama sürüyorsa canlı durum, değilse son tarama bilgisi."""
        if getattr(self, "hovering", False):
            return
        if self.scanning() or getattr(self, "scan_started", False):
            self.spin_i = (getattr(self, "spin_i", 0) + 1) % 4
            self.footer.config(text=f"{self.SPIN[self.spin_i]} {self.scan_step()}", fg=INK)
            return
        warn = self.scan_problem()
        if warn:
            self.footer.config(text=warn, fg=RED)
        else:
            self.footer.config(text=getattr(self, "base_footer", ""), fg=MUTED)

    def flash(self, text, ms=4000):
        """Kısa bir bilgi göster, sonra alt satır normale dönsün."""
        self.footer.config(text=text, fg=INK)
        self.root.after(ms, self.show_footer)

    @staticmethod
    def scanning():
        try:
            pid = int((DATA / ".scanning").read_text())
            os.kill(pid, 0)
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def last_log_line():
        try:
            with open(DATA / "reminder.log", "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 4000))
                lines = f.read().decode("utf-8", "ignore").strip().splitlines()
            return lines[-1] if lines else ""
        except OSError:
            return ""

    def scan_step(self):
        line = self.last_log_line()
        if "+ 20" in line or "yeni mail işleniyor" in line:
            return "Taranıyor · yeni mailler okunuyor…"
        if "Ders sitesi" in line:
            return "Taranıyor · ders siteleri kontrol ediliyor…"
        if "Tekrarlar" in line:
            return "Taranıyor · liste düzenleniyor…"
        if "Takvim" in line:
            return "Taranıyor · takvime yazılıyor…"
        return "Taranıyor · Mail kontrol ediliyor…"

    def scan_problem(self):
        line = self.last_log_line()
        if "Codex girişi yok" in line:
            return "⚠️ Tarama yapılamadı: Codex girişi yok (Terminal: codex login)"
        if "girişi yok" in line:
            return "⚠️ Tarama yapılamadı: Claude girişi yok (Terminal: claude auth login)"
        if "Mail okunamadı" in line:
            return "⚠️ Mail okunamadı (Sistem Ayarları → Gizlilik → Otomasyon → Mail)"
        return ""

    def watch_scan(self):
        """Tarama sürerken alt satırı canlı tut; bitince listeyi yenile."""
        if getattr(self, "_watching", False):
            return
        self._watching = True
        self._watch_t0 = dt.datetime.now()

        def step():
            running = self.scanning()
            if running:
                self.scan_started = False   # süreç kaydını yaptı, artık dosyaya bakılır
            elif self.scan_started and (dt.datetime.now() - self._watch_t0).seconds > 8:
                self.scan_started = False   # süreç hiç başlamadı / hemen bitti
            if running or self.scan_started:
                self.show_footer()
                self.root.after(500, step)
            else:
                self._watching = False
                self.render(force=True)
                self.show_footer()
        step()

    @staticmethod
    def osa(*lines, args=()):
        """AppleScript çalıştır (Mac'in kendi diyalogları için). (başarılı mı, çıktı) döner."""
        cmd = ["osascript"]
        for l in ("on run argv",) + lines + ("end run",):
            cmd += ["-e", l]
        try:
            out = subprocess.run(cmd + list(args), capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            return False, ""
        return out.returncode == 0, out.stdout.strip()

    def add_site(self):
        """Mac'in kendi penceresiyle link sor, listeye ekle, hemen kontrol et (sonuç bildirimle gelir)."""
        msg = ("Hocan duyuruları ve tarihleri kendi web sitesine koyuyorsa buraya ekle.\n\n"
               "1) Tarayıcıda dersin sayfasını aç\n"
               "2) Üstteki adres çubuğuna tıkla, Cmd+C ile kopyala\n"
               "3) Aşağıya Cmd+V ile yapıştır\n\n"
               "Not: Şifreyle girilen sayfalar (SUCourse gibi) okunamaz.")
        while True:
            ok, url = self.osa('display dialog (item 1 of argv) default answer "" '
                               'with title "Ders sitesi ekle" buttons {"Vazgeç", "Ekle"} '
                               'default button "Ekle" cancel button "Vazgeç"',
                               "return text returned of result", args=[msg])
            if not ok:
                return
            url = url.strip().strip("<>\"' ")
            if url and "://" not in url:
                url = "https://" + url
            host = url.split("://", 1)[-1].split("/")[0]
            if url.startswith(("http://", "https://")) and "." in host and " " not in url:
                break
            self.osa('display alert "Bu bir web sitesi linki gibi görünmüyor." message '
                     '"Linkin böyle görünmesi lazım:  https://ders.ornek.edu/  — tekrar dene." as warning')
        urls = sites.read_site_list(SITES_FILE)
        if url in urls:
            self.osa('display notification "Bu site zaten listede." with title "Deadline Hatırlatıcı"')
            return
        self.write_sites(urls + [url])
        self.footer.config(text="Ders sitesi okunuyor… (sonuç bildirim olarak gelecek)")
        self.refresh_mail(sites_now=True)

    def write_sites(self, urls):
        SITES_FILE.write_text("# Takip edilen ders siteleri: her satıra bir link. Silmek için satırı sil.\n"
                              + "".join(u + "\n" for u in urls))

    def run_scanner(self, *args):
        subprocess.Popen([sys.executable, str(BASE / "deadline_reminder.py"), *args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=BASE)

    def add_manual(self):
        """Gizli bir deadline'ı elle ekle. Sadece bu Mac'te (data/manual.json) durur, hiçbir yere gitmez."""
        ok, title = self.osa('display dialog "Ne yapman gerekiyor?\n(Bu not sadece bu Mac\'te durur, '
                             'yapay zekâ dahil hiçbir yere gönderilmez.)" default answer "" '
                             'with title "🔒 Kendim ekle" buttons {"Vazgeç", "Devam"} default button "Devam" '
                             'cancel button "Vazgeç"', "return text returned of result")
        title = title.strip()
        if not ok or not title:
            return
        prompt = "Son tarih ne zaman?\n\nÖrnekler:  25.11   ·   25.11.2026 23:59   ·   25 Kasım 14:00"
        while True:
            ok, when = self.osa('display dialog (item 1 of argv) default answer "" with title "🔒 Kendim ekle" '
                                'buttons {"Vazgeç", "Ekle"} default button "Ekle" cancel button "Vazgeç"',
                                "return text returned of result", args=[prompt])
            if not ok:
                return
            parsed = parse_tr_date(when)
            if parsed:
                break
            prompt = f"\"{when}\" tarihini anlayamadım. Gün.Ay şeklinde yaz:\n\nÖrnekler:  25.11   ·   25.11.2026 23:59"
        day_name = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"][
            dt.date.fromisoformat(parsed[0]).weekday()]
        ok, rep = self.osa('display dialog (item 1 of argv) with title "🔒 Kendim ekle" '
                           'buttons {"Tek sefer", "Her hafta tekrarla"} default button "Tek sefer"',
                           "return button returned of result",
                           args=[f"Bu iş tekrar ediyor mu?\n\n\"Her hafta tekrarla\" dersen her {day_name} "
                                 f"yeniden gelir; ✓ ile bitirince bir sonraki haftaya geçer."])
        import uuid
        manual = read_json(MANUAL_FILE, [])
        note = {"title": title, "deadline_date": parsed[0], "deadline_time": parsed[1],
                "source": "🔒 kendi notun", "status": "active", "mail_id": f"manual:{uuid.uuid4().hex[:8]}"}
        if rep == "Her hafta tekrarla":
            note["repeat"] = "weekly"
        manual.append(note)
        MANUAL_FILE.write_text(json.dumps(manual, ensure_ascii=False, indent=1))
        self.render(force=True)
        self.sync_calendar_soon()

    def remove_manual(self, ids):
        manual = [m for m in read_json(MANUAL_FILE, []) if m["mail_id"] not in ids]
        MANUAL_FILE.write_text(json.dumps(manual, ensure_ascii=False, indent=1))
        self.render(force=True)
        self.sync_calendar_soon()

    def toggle_calendar(self):
        settings = read_json(SETTINGS_FILE, {})
        settings["calendar"] = bool(self.calendar_on.get())
        SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=1))
        if settings["calendar"]:
            self.footer.config(text="Takvime ekleniyor… (macOS izin sorarsa İzin Ver)")
            self.sync_calendar_soon()
        else:
            self.osa('display dialog "Takvime ekleme kapatıldı. Eklenmiş etkinlikler yerinde kalır; '
                     'istersen Takvim uygulamasında \"Deadline\'lar\" takvimini sağ tık → Sil ile kaldırabilirsin." '
                     'with title "Takvim" buttons {"Tamam"} default button "Tamam"')

    def sync_calendar_soon(self):
        """Bitti / geri al / kendi notu gibi değişikliklerden sonra takvimi güncelle (açıksa)."""
        if read_json(SETTINGS_FILE, {}).get("calendar"):
            self.run_scanner("--rebuild")

    def privacy_settings(self):
        """Claude'a sadece hangi göndericilerin maillerinin gideceğini ayarla."""
        current = ", ".join(read_json(SETTINGS_FILE, {}).get("allowed_senders", []))
        msg = ("Sadece bu adreslerden gelen mailler yapay zekâya gönderilir; diğerlerinin içeriği hiç okunmaz.\n\n"
               "Virgülle ayır. Örnek:  @sabanciuniv.edu, hoca@gmail.com\n"
               "Boş bırakırsan TÜM mailler gönderilir.")
        ok, out = self.osa('display dialog (item 1 of argv) default answer (item 2 of argv) '
                           'with title "Hangi mailler okunsun?" buttons {"Vazgeç", "Kaydet"} '
                           'default button "Kaydet" cancel button "Vazgeç"',
                           "return text returned of result", args=[msg, current])
        if not ok:
            return
        pats, bad = self.parse_senders(out)
        if bad:
            self.osa('display dialog "Şunlar anlaşılmadı, kaydedilmedi: " & (item 1 of argv) & '
                     '"\n\nÖrnek: @sabanciuniv.edu" with title "Hangi mailler okunsun?" buttons {"Tamam"}',
                     args=[", ".join(bad)])
            return
        settings = read_json(SETTINGS_FILE, {})
        settings["allowed_senders"] = pats
        SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=1))
        self.refresh_mail()  # liste genişlediyse atlanan mailler şimdi değerlendirilsin

    FIRST_RUN_MSG = (
        "Hangi adreslerden gelen mailler okunsun?\n\n"
        "Sadece buraya yazdığın adreslerden gelen maillerin içeriği yapay zekâya gönderilir. "
        "Diğer mailler (banka, kişisel, iş…) hiç okunmaz.\n\n"
        "Okulunun mail uzantısını @ ile başlayarak yaz. Birden fazlaysa virgülle ayır.\n\n"
        "Örnekler:\n"
        "     @sabanciuniv.edu\n"
        "     @metu.edu.tr, @boun.edu.tr\n"
        "     @sabanciuniv.edu, hoca.adi@gmail.com\n\n"
        "Sonradan değiştirmek için: post-it'e sağ tık → Hangi mailler okunsun?")

    @staticmethod
    def parse_senders(text):
        """'sabanciuniv.edu, @itu.edu.tr' → (['@sabanciuniv.edu', '@itu.edu.tr'], anlaşılmayanlar)."""
        good, bad = [], []
        for p in re.split(r"[,;\s]+", text.strip().lower()):
            if not p or p == "@":
                continue
            if "@" not in p:
                p = "@" + p
            (good if re.fullmatch(r"[^@\s]*@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}", p) else bad).append(p)
        return good, bad

    def first_run_privacy(self):
        """İlk açılış: hangi maillerin okunacağı seçilmeden hiçbir mail gönderilmez."""
        if "allowed_senders" in read_json(SETTINGS_FILE, {}):
            return
        warn, typed = "", "@"
        while True:
            ok, out = self.osa(
                'display dialog (item 1 of argv) default answer (item 2 of argv) '
                'with title "Deadline Hatırlatıcı · Hangi mailler okunsun?" with icon note '
                'buttons {"Tüm mailleri oku", "Kaydet"} default button "Kaydet"',
                "return (button returned of result) & linefeed & (text returned of result)",
                args=[warn + self.FIRST_RUN_MSG, typed])
            if not ok:
                return   # pencere kapandı: bir sonraki açılışta tekrar sorulur
            button, _, typed = out.partition("\n")
            if button == "Tüm mailleri oku":
                ok, out = self.osa(
                    'display dialog "Emin misin?\n\nBanka, kişisel, iş… gelen kutundaki TÜM maillerin içeriği '
                    'yapay zekâya gönderilir." with title "Tüm mailler" with icon caution '
                    'buttons {"Evet, hepsini oku", "Geri dön"} default button "Geri dön"',
                    "return button returned of result")
                if ok and out == "Evet, hepsini oku":
                    pats = []
                    break
                warn = ""
                continue
            pats, bad = self.parse_senders(typed)
            if bad:
                warn = f"⚠️ Anlaşılmadı: {', '.join(bad)}  (örnek: @sabanciuniv.edu)\n\n"
            elif not pats:
                warn = "⚠️ Bir adres yazmadın. Okulunun uzantısını yaz, örneğin @sabanciuniv.edu\n\n"
            else:
                break
        settings = read_json(SETTINGS_FILE, {})
        settings["allowed_senders"] = pats
        SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=1))
        self.render(force=True)
        self.refresh_mail()

    def add_file(self):
        """Mac'in dosya seçme penceresiyle PDF/Word seç (varsayılan: İndirilenler); sonuç bildirimle gelir."""
        ok, out = self.osa(
            'set fs to choose file with prompt "Deadline\'larını bulmak istediğin PDF ya da Word dosyalarını seç '
            '(birden fazla seçebilirsin):" of type ' + FILE_TYPES +
            ' default location (path to downloads folder) with multiple selections allowed',
            'set out to ""',
            'repeat with f in fs',
            'set out to out & POSIX path of f & linefeed',
            'end repeat',
            'return out')
        paths = [l for l in out.splitlines() if l.strip()] if ok else []
        if not paths:
            return
        self.footer.config(text="Dosya okunuyor… (sonuç bildirim olarak gelecek)")
        self.run_scanner("--add-file", *paths)

    def added_files(self):
        recs = read_json(STATE_FILE, {}).get("processed", {})
        return [rec.get("path") or k[5:] for k, rec in recs.items() if k.startswith("file:")]

    def manage_sites(self):
        """Eklenen siteleri ve dosyaları listeler; seçilenleri kaldırır."""
        urls = sites.read_site_list(SITES_FILE)
        files = self.added_files()
        labels = {}
        for u in urls:
            labels[f"🌐 {u}"] = ("site", u)
        for f in files:
            p = Path(f)
            labels[f"📄 {p.name}   ({p.parent.name})"] = ("file", f)
        for m in read_json(MANUAL_FILE, []):
            if m.get("repeat") == "weekly":
                wd = TR_DAYS[dt.date.fromisoformat(m["deadline_date"]).weekday()]
                labels[f"🔁 {m['title']}   (her hafta {wd})"] = ("manual", m["mail_id"])
            else:
                labels[f"🔒 {m['title']}   ({m['deadline_date']})"] = ("manual", m["mail_id"])
        if not labels:
            ok, out = self.osa('display dialog "Henüz ders sitesi, dosya ya da not eklemedin." '
                               'with title "Siteler, dosyalar, notlar" '
                               'buttons {"Kapat", "Dosya ekle…", "Site ekle…"} default button "Site ekle…"',
                               "return button returned of result")
            if out == "Site ekle…":
                self.add_site()
            elif out == "Dosya ekle…":
                self.add_file()
            return
        ok, out = self.osa('set chosen to choose from list (items 1 thru -1 of argv) '
                           'with title "Siteler, dosyalar, notlar" '
                           'with prompt "Eklediğin siteler, dosyalar ve kendi notların. Kaldırmak istediklerini seç:" '
                           'OK button name "Seçilenleri kaldır" cancel button name "Kapat" '
                           'with multiple selections allowed',
                           'if chosen is false then return ""',
                           "set AppleScript's text item delimiters to linefeed",
                           "return chosen as text", args=list(labels))
        chosen = [labels[l] for l in out.splitlines() if l in labels] if ok else []
        rm_sites = {v for k, v in chosen if k == "site"}
        rm_files = [v for k, v in chosen if k == "file"]
        rm_manual = {v for k, v in chosen if k == "manual"}
        if rm_manual:
            self.remove_manual(rm_manual)
        if rm_sites:
            self.write_sites([u for u in urls if u not in rm_sites])
            self.refresh_mail()  # kaldırılan sitenin deadline'ları listeden düşsün
        if rm_files:
            self.run_scanner("--remove-file", *rm_files)

    def mark_done(self, d):
        if d.get("repeat") == "weekly":   # haftalık iş: bu haftayı bitti say, sıradaki haftaya geç
            manual = read_json(MANUAL_FILE, [])
            for m in manual:
                if m["mail_id"] == d["mail_id"]:
                    m["done_until"] = d["deadline_date"]
                    nxt = current_occurrence(m)["deadline_date"]
            MANUAL_FILE.write_text(json.dumps(manual, ensure_ascii=False, indent=1))
            self.render(force=True)
            day = dt.date.fromisoformat(nxt)
            self.footer.config(text=f"✓ Bu hafta tamam · sıradaki: {day.day} {TR_MONTHS[day.month - 1]}")
            return
        self.done.add(item_key(d))
        DONE_FILE.write_text(json.dumps(sorted(self.done), ensure_ascii=False))
        self.render(force=True)
        self.sync_calendar_soon()

    def open_mail(self, d):
        mid = d.get("mail_id")
        if not mid:
            return
        if str(mid).startswith("manual:"):   # kendi notun: silmek ister misin?
            ok, out = self.osa('display dialog ("🔒 " & (item 1 of argv) & return & (item 2 of argv)) '
                               'with title "Kendi notun" buttons {"Kapat", "Sil"} default button "Kapat"',
                               "return button returned of result",
                               args=[d["title"], f"{d['deadline_date']} {d.get('deadline_time', '')}".strip()])
            if out == "Sil":
                self.remove_manual({mid})
            return
        if str(mid).startswith(("site:", "file:")):   # site → tarayıcıda, dosya → kendi uygulamasında aç
            subprocess.Popen(["open", str(mid)[5:]])
            return
        script = (f'const M=Application("Mail"); const m=M.inbox.messages.whose({{id:{int(mid)}}});'
                  f' if (m.length) {{ m[0].open(); M.activate(); }}')
        subprocess.Popen(["osascript", "-l", "JavaScript", "-e", script])

    def tick(self):
        try:
            if self.scanning():
                self.watch_scan()
            self.render()
        finally:  # bir hata olsa bile yenileme döngüsü durmasın
            self.root.after(REFRESH_MS, self.tick)

    def keep_pinned(self):
        """Sık sık masaüstü katmanına geri koy; başka bir şey üste çıkarırsa en geç 2 sn'de düzelir."""
        try:
            pin_to_desktop()
            if not getattr(self, "_watching", False) and self.scanning():
                self.watch_scan()   # arka planda kendiliğinden başlayan tarama da görünsün
        finally:
            self.root.after(PIN_MS, self.keep_pinned)

    # ---- çizim ----------------------------------------------------------
    def render(self, force=False):
        mtime = OUT_FILE.stat().st_mtime if OUT_FILE.exists() else None
        today = dt.date.today()
        if not force and mtime == self.last_mtime and getattr(self, "_drawn_day", None) == today:
            return
        self.last_mtime, self._drawn_day = mtime, today

        for w in self.body.winfo_children():
            w.destroy()

        data = read_json(OUT_FILE, None)
        manual = read_json(MANUAL_FILE, [])
        if data is None and manual:
            data = {"items": [], "updated": ""}
        if data is None:
            log = DATA / "reminder.log"
            last = log.read_text().strip().splitlines()[-1] if log.exists() and log.stat().st_size else ""
            if "allowed_senders" not in read_json(SETTINGS_FILE, {}):
                self.empty("Önce hangi maillerin okunacağını seç.\nSağ tık → Hangi mailler okunsun?")
            elif "Codex girişi yok" in last:
                self.empty("Codex girişi yapılmamış.\nTerminalde: codex login")
            elif "girişi yok" in last or "API anahtarı" in last:
                self.empty("Claude girişi yapılmamış.\nTerminalde: claude auth login")
            else:
                self.empty("İlk tarama sürüyor…\nBirkaç dakika içinde burada görünecek.")
            self.base_footer = "sağ tık: menü"
            self.show_footer()
            self.fit_list()
            return

        items, finished = [], []
        limit = today + dt.timedelta(days=WINDOW_DAYS)
        manual_now = [current_occurrence(m, today) for m in manual]
        all_items = data.get("items", []) + [m for m in manual_now if m["deadline_date"] <= limit.isoformat()]
        all_items.sort(key=lambda d: (d["deadline_date"], d.get("deadline_time") or "99:99"))
        for d in all_items:
            day = dt.date.fromisoformat(d["deadline_date"])
            if day < today:
                continue
            (finished if item_key(d) in self.done else items).append((day, d))

        if not items and "allowed_senders" not in read_json(SETTINGS_FILE, {}):
            self.empty("Önce hangi maillerin okunacağını seç.\nSağ tık → Hangi mailler okunsun?")
        elif not items:
            self.empty("Hepsi tamam 🎉" if finished else "Önümüzdeki 30 günde deadline yok 🎉")
        for day, d in items:
            self.row(day, d, (day - today).days)
        if finished:
            sep = tk.Frame(self.body, bg=YELLOW)
            sep.pack(fill="x", pady=(14, 2))
            tk.Frame(sep, bg=LINE, height=1).pack(fill="x", pady=(0, 6))
            tk.Label(sep, text=f"Tamamlananlar ({len(finished)})", bg=YELLOW, fg=MUTED,
                     font=("Helvetica", 11, "bold"), anchor="w").pack(fill="x")
            self.make_draggable(sep)
            for day, d in finished:
                self.done_row(day, d)
        self.count = len(items)
        self.urgent = sum(1 for day, _ in items if (day - today).days <= 3)
        self.update_title()

        upd = data.get("updated", "")[11:16] or "—"
        self.base_footer = f"Son tarama {upd}  ·  çift tık: kaynağı aç  ·  sağ tık: menü"
        self.show_footer()
        self.fit_list()

    def empty(self, text):
        tk.Label(self.body, text=text, bg=YELLOW, fg=MUTED, font=("Helvetica", 13),
                 justify="center").pack(pady=18)

    def done_row(self, day, d):
        f = tk.Frame(self.body, bg=YELLOW)
        f.pack(fill="x", pady=2)
        undo = tk.Label(f, text="↺", bg=YELLOW, fg=MUTED, font=("Helvetica", 14), cursor="hand2")
        undo.pack(side="right", anchor="n")
        undo.bind("<Button-1>", lambda e, d=d: self.undo_done(d))
        undo.bind("<Enter>", lambda e: undo.config(fg=INK))
        undo.bind("<Leave>", lambda e: undo.config(fg=MUTED))
        txt = f"✓ {d['title']}  ·  {day.day} {TR_MONTHS[day.month - 1]}"
        lbl = tk.Label(f, text=txt, bg=YELLOW, fg=MUTED, font=("Helvetica", 12, "overstrike"),
                       wraplength=self.w - 80, justify="left", anchor="w")
        lbl.pack(side="left", fill="x", expand=True)
        for w in (f, lbl):
            self.make_draggable(w)
            w.bind("<Double-Button-1>", lambda e, d=d: self.open_mail(d))

    def row(self, day, d, left):
        color = RED if left <= 3 else ORANGE if left <= 7 else GREEN
        when = "BUGÜN" if left == 0 else "YARIN" if left == 1 else f"{left} gün"

        f = tk.Frame(self.body, bg=YELLOW)
        f.pack(fill="x", pady=4)

        tk.Label(f, text=when, bg=color, fg="white", font=("Helvetica", 11, "bold"),
                 width=6, padx=2).pack(side="left", anchor="n", pady=2)

        mid = tk.Frame(f, bg=YELLOW)
        mid.pack(side="left", fill="x", expand=True, padx=8)
        title = tk.Label(mid, text=d["title"], bg=YELLOW, fg=INK, font=("Helvetica", 13, "bold"),
                         wraplength=self.w - 145, justify="left", anchor="w")
        title.pack(fill="x")
        date_txt = f"{day.day} {TR_MONTHS[day.month - 1]} {TR_DAYS[day.weekday()]}"
        if d.get("deadline_time"):
            date_txt += f" · {d['deadline_time']}"
        if d.get("source"):
            date_txt += f"  —  {d['source']}"
        sub = tk.Label(mid, text=date_txt, bg=YELLOW, fg=MUTED, font=("Helvetica", 11),
                       wraplength=self.w - 145, justify="left", anchor="w")
        sub.pack(fill="x")

        chk = tk.Label(f, text="✓", bg=YELLOW, fg=MUTED, font=("Helvetica", 16), cursor="hand2")
        chk.pack(side="right", anchor="n")
        chk.bind("<Button-1>", lambda e, d=d: self.mark_done(d))
        chk.bind("<Enter>", lambda e: chk.config(fg=GREEN))
        chk.bind("<Leave>", lambda e: chk.config(fg=MUTED))

        for w in (f, mid, title, sub):
            self.make_draggable(w)
            w.bind("<Double-Button-1>", lambda e, d=d: self.open_mail(d))


def main():
    DATA.mkdir(exist_ok=True)
    root = tk.Tk()
    hide_dock_icon()
    disable_app_nap()
    PostIt(root)
    root.mainloop()


if __name__ == "__main__":
    main()
