import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional

import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText
# System tray imports are optional to prevent crashes if not installed
try:
    from PIL import Image, ImageDraw
    import pystray
    TRAY_AVAILABLE = True
except ImportError:
    TRAY_AVAILABLE = False
from tkcalendar import DateEntry
import sys

# Playwright is optional at import time to allow opening the GUI without it installed yet
try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
except Exception:  # noqa: BLE001 - keep GUI usable if playwright not installed yet
    sync_playwright = None
    PlaywrightTimeout = Exception

DATA_FILE = "scheduled_flights.json"
CHECK_INTERVAL_SECONDS = 5
ATTEMPT_SPACING_SECONDS = 20
MAX_ATTEMPTS = 10
RETRY_WINDOW_MINUTES = 6  # how long after scheduled run_at to keep retrying


def load_schedules() -> List[Dict[str, Any]]:
    if not os.path.exists(DATA_FILE):
        return []
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_schedules(items: List[Dict[str, Any]]) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)


def now_local() -> datetime:
    return datetime.now()


def parse_local_datetime(date_str: str, time_str: str) -> Optional[datetime]:
    try:
        return datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def check_in_with_southwest(conf: str, first: str, last: str, headless: bool = True) -> (bool, str):
    if sync_playwright is None:
        return False, "Playwright not installed. Run: pip install -r requirements.txt && playwright install"

    def _try_fill(page):
        # Try multiple selectors for robustness
        selectors = {
            "confirmation": [
                'input[name="confirmationNumber"]',
                'input#confirmationNumber',
                'input[data-qa="confirmation-number"]',
            ],
            "first": [
                'input[name="firstName"]',
                'input#firstName',
                'input[data-qa="first-name"]',
            ],
            "last": [
                'input[name="lastName"]',
                'input#lastName',
                'input[data-qa="last-name"]',
            ],
            "submit": [
                'button[type="submit"]',
                'button[data-qa="form-submit"]',
                'button:has-text("Check in")',
                'button:has-text("Check In")',
            ],
        }
        for sel in selectors["confirmation"]:
            if page.locator(sel).count() > 0:
                page.fill(sel, conf)
                break
        for sel in selectors["first"]:
            if page.locator(sel).count() > 0:
                page.fill(sel, first)
                break
        for sel in selectors["last"]:
            if page.locator(sel).count() > 0:
                page.fill(sel, last)
                break
        # Submit
        for sel in selectors["submit"]:
            if page.locator(sel).count() > 0:
                page.locator(sel).click()
                return True
        # Fallback: press Enter
        page.keyboard.press("Enter")
        return True

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        page = context.new_page()
        try:
            page.set_default_timeout(15000)
            page.goto("https://www.southwest.com/air/check-in/?clk=GSUBNAV-AIR-CHECK-IN", wait_until="domcontentloaded")

            # Some regions show cookie banners; attempt to accept if present
            try:
                cookie_btns = [
                    'button:has-text("Accept All")',
                    'button:has-text("Accept all")',
                    'button:has-text("Accept")',
                    'button[aria-label*="accept"]',
                ]
                for sel in cookie_btns:
                    if page.locator(sel).count() > 0:
                        page.locator(sel).click()
                        break
            except Exception:
                pass

            _try_fill(page)

            # Wait for a post-submit state indicating success or an error
            success_indicators = [
                "You're checked in",
                "Boarding position",
                "boarding position",
                "View boarding pass",
                "boarding pass",
            ]
            error_indicators = [
                "We could not find your reservation",
                "cannot be processed",
                "Please try again",
                "We were unable",
            ]

            # Give the page some time to process
            page.wait_for_load_state("networkidle")
            content = page.content()
            if any(s in content for s in success_indicators):
                return True, "Check-in likely succeeded (found success indicators)."
            if any(e in content for e in error_indicators):
                return False, "Southwest reported an error. Verify details and timing."

            # As a fallback, consider navigation or URL changes
            if "boarding" in page.url or "check-in" in page.url:
                # Ambiguous but proceeded
                return True, "Submitted check-in; outcome unclear. Verify manually."

            return False, "Unknown result. Southwest page did not show expected indicators."
        except PlaywrightTimeout:
            return False, "Timed out waiting for Southwest."
        except Exception as e:  # noqa: BLE001
            return False, f"Automation error: {e}"
        finally:
            context.close()
            browser.close()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Southwest Auto Check-In")
        self.schedules: List[Dict[str, Any]] = load_schedules()
        self.editing_id: Optional[str] = None
        self.tray_icon: Optional[pystray.Icon] = None
        self._tray_thread: Optional[threading.Thread] = None
        self._build_ui()
        self._start_scheduler_thread()
        self._refresh_list()

        # Minimize-to-tray behavior (only if tray is available)
        if TRAY_AVAILABLE:
            try:
                # When user clicks the window close button, hide to tray instead of exiting
                self.root.protocol("WM_DELETE_WINDOW", self._on_close_to_tray)
                # When minimized, also hide to tray
                self.root.bind("<Unmap>", self._on_unmap)
            except Exception:
                # Fail-safe: if binding fails, allow normal close
                pass

    def _build_ui(self):
        frm = ttk.Frame(self.root, padding=10)
        frm.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        # Inputs
        ttk.Label(frm, text="First name").grid(row=0, column=0, sticky="w")
        self.first_var = tk.StringVar()
        ttk.Entry(frm, textvariable=self.first_var, width=25).grid(row=0, column=1, sticky="ew")

        ttk.Label(frm, text="Last name").grid(row=0, column=2, sticky="w")
        self.last_var = tk.StringVar()
        ttk.Entry(frm, textvariable=self.last_var, width=25).grid(row=0, column=3, sticky="ew")

        ttk.Label(frm, text="Confirmation #").grid(row=1, column=0, sticky="w")
        self.conf_var = tk.StringVar()
        ttk.Entry(frm, textvariable=self.conf_var, width=25).grid(row=1, column=1, sticky="ew")

        ttk.Label(frm, text="Flight Date").grid(row=1, column=2, sticky="w")
        self.date_picker = DateEntry(frm, width=22, background='darkblue',
                                   foreground='white', borderwidth=2, date_pattern='yyyy-mm-dd')
        self.date_picker.grid(row=1, column=3, sticky="ew")

        # Time input with AM/PM support
        time_frame = ttk.Frame(frm)
        time_frame.grid(row=2, column=1, sticky="ew")
        
        ttk.Label(frm, text="Flight Time").grid(row=2, column=0, sticky="w")
        
        # Hour dropdown (1-12)
        self.hour_var = tk.StringVar(value="12")
        hour_combo = ttk.Combobox(time_frame, textvariable=self.hour_var, width=3, state="readonly")
        hour_combo['values'] = [f"{i:02d}" for i in range(1, 13)]
        hour_combo.grid(row=0, column=0, padx=(0, 2))
        
        ttk.Label(time_frame, text=":").grid(row=0, column=1)
        
        # Minute dropdown (00, 05, 10, ..., 55)
        self.minute_var = tk.StringVar(value="00")
        minute_combo = ttk.Combobox(time_frame, textvariable=self.minute_var, width=3, state="readonly")
        minute_combo['values'] = [f"{i:02d}" for i in range(0, 60, 5)]
        minute_combo.grid(row=0, column=2, padx=(2, 5))
        
        # AM/PM dropdown
        self.ampm_var = tk.StringVar(value="AM")
        ampm_combo = ttk.Combobox(time_frame, textvariable=self.ampm_var, width=3, state="readonly")
        ampm_combo['values'] = ['AM', 'PM']
        ampm_combo.grid(row=0, column=3, padx=(5, 0))
        

        # Action buttons
        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=4, sticky="e", pady=(10, 0))
        self.schedule_btn = ttk.Button(btns, text="Schedule Check-In", command=self._on_schedule)
        self.schedule_btn.grid(row=0, column=0, padx=(0, 6))
        self.delete_btn = ttk.Button(btns, text="Delete Selected", command=self._on_delete)
        self.delete_btn.grid(row=0, column=1, padx=(0, 6))
        self.edit_btn = ttk.Button(btns, text="Edit Selected", command=self._on_edit)
        self.edit_btn.grid(row=0, column=2)

        # List of schedules
        ttk.Label(frm, text="Scheduled Items").grid(row=4, column=0, columnspan=4, sticky="w", pady=(10, 0))
        self.tree = ttk.Treeview(frm, columns=("flight", "checkin", "conf", "name", "status"), show="headings", height=8)
        self.tree.heading("flight", text="Flight (Local)")
        self.tree.heading("checkin", text="Check-in (Local)")
        self.tree.heading("conf", text="Conf #")
        self.tree.heading("name", text="Name")
        self.tree.heading("status", text="Status")
        self.tree.column("flight", width=170)
        self.tree.column("checkin", width=170)
        self.tree.column("conf", width=100)
        self.tree.column("name", width=180)
        self.tree.column("status", width=140)
        self.tree.grid(row=5, column=0, columnspan=4, sticky="nsew")

        # Log
        ttk.Label(frm, text="Log").grid(row=6, column=0, columnspan=4, sticky="w", pady=(10, 0))
        self.log = ScrolledText(frm, height=10, width=80, state="disabled")
        self.log.grid(row=7, column=0, columnspan=4, sticky="nsew")

        # Configure resizing
        for c in range(4):
            frm.columnconfigure(c, weight=1)
        frm.rowconfigure(5, weight=1)
        frm.rowconfigure(7, weight=1)

    def _append_log(self, text: str):
        def _do():
            self.log.configure(state="normal")
            self.log.insert("end", f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        self.root.after(0, _do)

    def _refresh_list(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        for item in sorted(self.schedules, key=lambda x: x.get("run_at")):
            flight = item.get("flight_at", "")
            when = item.get("run_at", "")
            conf = item.get("confirmation", "")
            name = f"{item.get('first','')} {item.get('last','')}"
            status = item.get("status", "scheduled")
            self.tree.insert("", "end", iid=item["id"], values=(flight, when, conf, name, status))

    
    def _get_24h_time(self):
        """Convert 12h time to 24h format"""
        try:
            hour = int(self.hour_var.get())
            minute = int(self.minute_var.get())
            ampm = self.ampm_var.get()
            
            if ampm == "AM":
                if hour == 12:
                    hour = 0
            else:  # PM
                if hour != 12:
                    hour += 12
            
            return f"{hour:02d}:{minute:02d}"
        except ValueError:
            return None
    
    def _on_schedule(self):
        first = (self.first_var.get() or "").strip()
        last = (self.last_var.get() or "").strip()
        conf = (self.conf_var.get() or "").strip().upper()
        date_s = self.date_picker.get_date().strftime("%Y-%m-%d")
        time_s = self._get_24h_time()

        if not first or not last or not conf:
            messagebox.showerror("Missing info", "Please fill in name and confirmation number.")
            return
        
        if time_s is None:
            messagebox.showerror("Invalid time", "Please select a valid time.")
            return
            
        flight_dt = parse_local_datetime(date_s, time_s)
        if flight_dt is None:
            messagebox.showerror("Invalid date/time", "Please check the date and time selection.")
            return
        # Auto-schedule check-in 24h before, plus 1 minute buffer
        run_dt = flight_dt - timedelta(days=1) + timedelta(minutes=1)
        if run_dt < now_local():
            if not messagebox.askyesno("Past time", "Computed check-in time is in the past. Schedule anyway?"):
                return

        # Retry window and counters
        retry_until = run_dt + timedelta(minutes=RETRY_WINDOW_MINUTES)

        if self.editing_id:
            # Update existing
            for it in self.schedules:
                if it.get("id") == self.editing_id:
                    it.update({
                        "first": first,
                        "last": last,
                        "confirmation": conf,
                        "flight_at": flight_dt.strftime("%Y-%m-%d %H:%M"),
                        "run_at": run_dt.strftime("%Y-%m-%d %H:%M"),
                        "retry_until": retry_until.strftime("%Y-%m-%d %H:%M"),
                        "status": "scheduled",
                        "attempts": 0,
                        "last_attempt_at": None,
                        "last_result": None,
                    })
                    break
            self.editing_id = None
            self.schedule_btn.configure(text="Schedule Check-In")
            self._append_log(f"Updated schedule for {conf}. Check-in at {run_dt.strftime('%Y-%m-%d %H:%M')}.")
        else:
            item = {
                "id": str(uuid.uuid4()),
                "first": first,
                "last": last,
                "confirmation": conf,
                "flight_at": flight_dt.strftime("%Y-%m-%d %H:%M"),
                "run_at": run_dt.strftime("%Y-%m-%d %H:%M"),
                "retry_until": retry_until.strftime("%Y-%m-%d %H:%M"),
                "status": "scheduled",
                "attempts": 0,
                "last_attempt_at": None,
                "last_result": None,
            }
            self.schedules.append(item)
            self._append_log(f"Scheduled {conf} for check-in at {item['run_at']} (flight {item['flight_at']}).")
        save_schedules(self.schedules)
        self._refresh_list()

    def _on_delete(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("No selection", "Select a row to delete.")
            return
        iid = sel[0]
        self.schedules = [s for s in self.schedules if s.get("id") != iid]
        save_schedules(self.schedules)
        self._refresh_list()
        self._append_log(f"Deleted schedule {iid}.")

    def _on_edit(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("No selection", "Select a row to edit.")
            return
        iid = sel[0]
        it = next((s for s in self.schedules if s.get("id") == iid), None)
        if not it:
            return
        self.first_var.set(it.get("first", ""))
        self.last_var.set(it.get("last", ""))
        self.conf_var.set(it.get("confirmation", ""))
        # Prefer stored flight time; if missing, infer from run_at + 24h - 1m
        flight_s = it.get("flight_at")
        if not flight_s:
            try:
                ra = datetime.strptime(it.get("run_at"), "%Y-%m-%d %H:%M")
                flight_dt = ra + timedelta(days=1) - timedelta(minutes=1)
                flight_s = flight_dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                flight_s = ""
        if flight_s:
            date_part, time_part = flight_s.split(" ")
            # Set date picker
            try:
                flight_date = datetime.strptime(date_part, "%Y-%m-%d").date()
                self.date_picker.set_date(flight_date)
            except Exception:
                pass
            
            # Set time components
            try:
                hour_24, minute = map(int, time_part.split(":"))
                if hour_24 == 0:
                    self.hour_var.set("12")
                    self.ampm_var.set("AM")
                elif hour_24 < 12:
                    self.hour_var.set(f"{hour_24:02d}")
                    self.ampm_var.set("AM")
                elif hour_24 == 12:
                    self.hour_var.set("12")
                    self.ampm_var.set("PM")
                else:
                    self.hour_var.set(f"{hour_24-12:02d}")
                    self.ampm_var.set("PM")
                self.minute_var.set(f"{minute:02d}")
            except Exception:
                pass
        self.editing_id = iid
        self.schedule_btn.configure(text="Update Schedule")

    def _start_scheduler_thread(self):
        t = threading.Thread(target=self._scheduler_loop, daemon=True)
        t.start()

    def _scheduler_loop(self):
        while True:
            try:
                now = now_local()
                changed = False
                for item in self.schedules:
                    status = item.get("status", "scheduled")
                    if status not in ("scheduled", "retry"):
                        continue
                    run_at_s = item.get("run_at")
                    try:
                        run_at = datetime.strptime(run_at_s, "%Y-%m-%d %H:%M")
                    except Exception:
                        continue
                    # Retry controls
                    retry_until_s = item.get("retry_until")
                    retry_until = None
                    if retry_until_s:
                        try:
                            retry_until = datetime.strptime(retry_until_s, "%Y-%m-%d %H:%M")
                        except Exception:
                            retry_until = None
                    attempts = int(item.get("attempts", 0) or 0)
                    last_attempt_s = item.get("last_attempt_at")
                    last_attempt = None
                    if last_attempt_s:
                        try:
                            last_attempt = datetime.strptime(last_attempt_s, "%Y-%m-%d %H:%M:%S")
                        except Exception:
                            last_attempt = None

                    ready_time_ok = now >= run_at
                    spacing_ok = (last_attempt is None) or (now - last_attempt >= timedelta(seconds=ATTEMPT_SPACING_SECONDS))
                    attempts_ok = attempts < MAX_ATTEMPTS
                    within_window = (retry_until is None) or (now <= retry_until)

                    if ready_time_ok and spacing_ok and attempts_ok and within_window:
                        # Mark running and persist
                        item["status"] = "running"
                        save_schedules(self.schedules)
                        self._refresh_list()
                        self._append_log(f"Attempt {attempts + 1} for {item['confirmation']}...")

                        ok, msg = check_in_with_southwest(item["confirmation"], item["first"], item["last"], headless=True)
                        item["last_result"] = msg
                        item["last_attempt_at"] = now_local().strftime("%Y-%m-%d %H:%M:%S")
                        if ok:
                            item["status"] = "done"
                            item["completed_at"] = now_local().strftime("%Y-%m-%d %H:%M:%S")
                            self._append_log(f"Result for {item['confirmation']}: SUCCESS - {msg}")
                        else:
                            attempts += 1
                            item["attempts"] = attempts
                            # Set back to retry if more attempts available
                            if attempts < MAX_ATTEMPTS and within_window:
                                item["status"] = "retry"
                                self._append_log(f"Result for {item['confirmation']}: FAIL - {msg}. Will retry.")
                            else:
                                item["status"] = "failed"
                                item["completed_at"] = now_local().strftime("%Y-%m-%d %H:%M:%S")
                                self._append_log(f"Result for {item['confirmation']}: FAIL - {msg}. No more retries.")
                        save_schedules(self.schedules)
                        self._refresh_list()
                        changed = True
                if changed:
                    save_schedules(self.schedules)
            except Exception as e:  # noqa: BLE001
                self._append_log(f"Scheduler error: {e}")
            time.sleep(CHECK_INTERVAL_SECONDS)

    # === System tray integration ===
    def _create_tray_image(self, size: int = 16):
        """Create a simple in-memory tray icon image."""
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Blue circle with white S
        draw.ellipse((1, 1, size - 2, size - 2), fill=(0, 102, 204, 255))
        # Simple 'S' shape
        draw.line([(5, 4), (11, 4)], fill=(255, 255, 255, 255), width=2)
        draw.line([(5, size - 4), (11, size - 4)], fill=(255, 255, 255, 255), width=2)
        draw.line([(5, 4), (5, size // 2)], fill=(255, 255, 255, 255), width=2)
        draw.line([(11, size // 2), (11, size - 4)], fill=(255, 255, 255, 255), width=2)
        return img

    def _ensure_tray_running(self):
        if not TRAY_AVAILABLE or self.tray_icon is not None:
            return
        image = self._create_tray_image()
        menu = pystray.Menu(
            pystray.MenuItem("Show", lambda: self._show_from_tray(None, None)),
            pystray.MenuItem("Exit", lambda: self._exit_from_tray(None, None)),
        )
        self.tray_icon = pystray.Icon("southwest_auto_checkin", image, "Southwest Auto Check-In", menu)

        def _run():
            try:
                self.tray_icon.run()
            except Exception:
                pass
        self._tray_thread = threading.Thread(target=_run, daemon=True)
        self._tray_thread.start()

    def _on_close_to_tray(self):
        """Intercept window close and hide to tray."""
        if not TRAY_AVAILABLE:
            # If tray not available, just minimize normally
            self.root.iconify()
            return
        try:
            self._ensure_tray_running()
            self.root.withdraw()
        except Exception:
            # If anything goes wrong, fallback to normal destroy
            self.root.destroy()

    def _on_unmap(self, event):
        """When minimized, hide to tray."""
        if not TRAY_AVAILABLE:
            return
        try:
            # On Windows, state == 'iconic' means minimized
            if self.root.state() == 'iconic':
                self._ensure_tray_running()
                self.root.withdraw()
        except Exception:
            pass

    def _show_from_tray(self, icon, item):  # icon, item signature used by pystray
        def _do():
            try:
                self.root.deiconify()
                self.root.state('normal')
                self.root.lift()
                # Optionally stop tray, but we keep it so user can re-hide
            except Exception:
                pass
        self.root.after(0, _do)

    def _exit_from_tray(self, icon, item):
        def _do():
            try:
                if self.tray_icon is not None:
                    try:
                        self.tray_icon.stop()
                    except Exception:
                        pass
                self.root.destroy()
            except Exception:
                os._exit(0)  # hard exit as last resort
        self.root.after(0, _do)


def main():
    root = tk.Tk()
    app = App(root)
    # Start minimized to tray when requested (used by start_silent.ps1)
    if "--minimized" in sys.argv and TRAY_AVAILABLE:
        app._on_close_to_tray()
    elif "--minimized" in sys.argv:
        # If tray not available, just minimize normally
        root.iconify()
    root.mainloop()


if __name__ == "__main__":
    main()
