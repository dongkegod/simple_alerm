# -*- coding: utf-8 -*-
"""
Windows Python 闹钟（改进版）
依赖：pip install pystray pillow
"""

import os
import sys
import json
import uuid
import math
import wave
import struct
import queue
import traceback
import threading
import datetime
import winsound
from pathlib import Path

import tkinter as tk
from tkinter import ttk, messagebox

try:
    import pystray
    from PIL import Image, ImageDraw
    TRAY_OK = True
except ImportError:
    TRAY_OK = False

APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "PySimpleAlarm"
APP_DIR.mkdir(parents=True, exist_ok=True)

ALARM_FILE = APP_DIR / "alarms.json"
LOG_FILE = APP_DIR / "alarm.log"
SOUND_DIR = APP_DIR / "sounds"
SOUND_DIR.mkdir(parents=True, exist_ok=True)

WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
TYPE_ORDER = [
    ("once", "单次闹钟"),
    ("weekly", "每周"),
    ("monthly", "每月几号"),
    ("date", "指定日期"),
]
TYPE_TEXT = dict(TYPE_ORDER)


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


# ==================== 内置合成 5 个铃声 ====================
SAMPLE_RATE = 22050


def _write_wav(path: Path, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        data = bytearray()
        for x in samples:
            v = max(-1.0, min(1.0, x))
            data.extend(struct.pack("<h", int(v * 32767)))
        wf.writeframes(bytes(data))


def _gen_samples(duration, fn):
    n = int(SAMPLE_RATE * duration)
    return [fn(i / SAMPLE_RATE) for i in range(n)]


def ensure_builtin_sounds():
    sounds = []

    # 1. 经典电子音
    p1 = SOUND_DIR / "01_经典电子音.wav"
    if not p1.exists():
        def f1(t):
            cycle = t % 0.5
            if cycle < 0.3:
                return 0.6 * math.sin(2 * math.pi * 880 * t)
            return 0.0
        _write_wav(p1, _gen_samples(2.0, f1))
    sounds.append(("经典电子音", str(p1)))

    # 2. 清脆双铃
    p2 = SOUND_DIR / "02_清脆双铃.wav"
    if not p2.exists():
        def f2(t):
            cycle = t % 0.8
            freq = 1046 if cycle < 0.25 else (1318 if cycle < 0.5 else 0)
            if freq == 0:
                return 0.0
            env = max(0.0, 1.0 - (cycle % 0.25) / 0.25)
            return 0.6 * env * math.sin(2 * math.pi * freq * t)
        _write_wav(p2, _gen_samples(2.4, f2))
    sounds.append(("清脆双铃", str(p2)))

    # 3. 紧急警报
    p3 = SOUND_DIR / "03_紧急警报.wav"
    if not p3.exists():
        def f3(t):
            freq = 600 + 600 * (0.5 + 0.5 * math.sin(2 * math.pi * 0.8 * t))
            return 0.5 * math.sin(2 * math.pi * freq * t)
        _write_wav(p3, _gen_samples(2.5, f3))
    sounds.append(("紧急警报", str(p3)))

    # 4. 柔和晨光
    p4 = SOUND_DIR / "04_柔和晨光.wav"
    if not p4.exists():
        notes = [(0.0, 523), (0.4, 659), (0.8, 784), (1.2, 1046)]
        def f4(t):
            for start, freq in notes:
                if start <= t < start + 0.45:
                    dt = t - start
                    env = max(0.0, 1.0 - dt / 0.45)
                    return 0.5 * env * math.sin(2 * math.pi * freq * t)
            return 0.0
        _write_wav(p4, _gen_samples(2.0, f4))
    sounds.append(("柔和晨光", str(p4)))

    # 5. 急促蜂鸣
    p5 = SOUND_DIR / "05_急促蜂鸣.wav"
    if not p5.exists():
        def f5(t):
            cycle = t % 0.25
            if cycle < 0.12:
                return 0.5 * math.sin(2 * math.pi * 2000 * t)
            return 0.0
        _write_wav(p5, _gen_samples(2.0, f5))
    sounds.append(("急促蜂鸣", str(p5)))

    return sounds


# ==================== 声音播放 ====================
class SoundPlayer:
    def __init__(self):
        self.beep_stop = threading.Event()
        self.current_path = None

    def play(self, path):
        self.stop()
        self.current_path = path
        if path and os.path.exists(path):
            try:
                winsound.PlaySound(
                    str(path),
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP
                )
                log(f"PlaySound: {path}")
                return
            except Exception as e:
                log(f"PlaySound failed: {e}")

        # 回退：Beep 循环
        self.beep_stop.clear()
        threading.Thread(target=self._beep_loop, daemon=True).start()
        log("Fallback to winsound.Beep loop")

    def _beep_loop(self):
        while not self.beep_stop.is_set():
            try:
                winsound.Beep(880, 250)
                if self.beep_stop.is_set():
                    break
                winsound.Beep(1175, 250)
            except Exception:
                pass
            self.beep_stop.wait(0.2)

    def stop(self):
        self.beep_stop.set()
        try:
            winsound.PlaySound(None, 0)
        except Exception:
            pass
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        self.current_path = None


# ==================== 存储 ====================
class AlarmStore:
    def __init__(self, path: Path):
        self.path = path
        self.alarms = []
        self.load()

    def load(self):
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self.alarms = data
            except Exception as e:
                log(f"load error: {e}")
                self.alarms = []

    def save(self):
        try:
            self.path.write_text(
                json.dumps(self.alarms, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            log(f"save error: {e}")


# ==================== 时间计算 ====================
def parse_time_parts(alarm):
    parts = str(alarm.get("time", "07:00:00")).split(":")
    h = int(parts[0]) if len(parts) > 0 else 7
    m = int(parts[1]) if len(parts) > 1 else 0
    s = int(parts[2]) if len(parts) > 2 else 0
    return h, m, s


def compute_next_fire(alarm, now=None, allow_past_seconds=5):
    """
    计算该闹钟下一次响铃的 datetime。
    如果已经触发过或无法计算，返回 None。
    """
    if not alarm.get("enabled", True):
        return None
    if now is None:
        now = datetime.datetime.now()
    now_sec = now.replace(microsecond=0)
    h, m, s = parse_time_parts(alarm)
    t = alarm.get("type", "once")
    last_key = alarm.get("last_triggered", "")
    past_window = datetime.timedelta(seconds=allow_past_seconds)

    if t == "once":
        cand = now_sec.replace(hour=h, minute=m, second=s)
        if cand < now_sec - past_window:
            cand += datetime.timedelta(days=1)
        # 如果刚好在允许的过去窗口内，仍然返回它（用于触发）
        if cand < now_sec - past_window:
            cand += datetime.timedelta(days=1)
        return cand

    if t == "date":
        try:
            d = datetime.date.fromisoformat(alarm.get("date", ""))
            cand = datetime.datetime(d.year, d.month, d.day, h, m, s)
        except Exception:
            return None
        if cand < now_sec - past_window:
            return None
        return cand

    if t == "weekly":
        wds = set(alarm.get("weekdays", []))
        if not wds:
            return None
        for offset in range(0, 8):
            base = now_sec + datetime.timedelta(days=offset)
            cand = base.replace(hour=h, minute=m, second=s)
            if cand.weekday() not in wds:
                continue
            if cand < now_sec - past_window:
                continue
            return cand
        return None

    if t == "monthly":
        days = set(alarm.get("days", []))
        if not days:
            return None
        y, mo = now_sec.year, now_sec.month
        for _ in range(24):
            for day in sorted(days):
                try:
                    cand = datetime.datetime(y, mo, day, h, m, s)
                except ValueError:
                    continue
                if cand < now_sec - past_window:
                    continue
                return cand
            if mo == 12:
                y += 1
                mo = 1
            else:
                mo += 1
        return None

    return None


# ==================== 主程序 ====================
class AlarmApp:
    def __init__(self):
        self.store = AlarmStore(ALARM_FILE)
        self.player = SoundPlayer()
        self.ringtones = ensure_builtin_sounds()
        self.msg_queue = queue.Queue()
        self.tray_icon = None
        self._preview_job = None
        self._active_popups = []

        self.root = tk.Tk()
        self.root.title("闹钟")
        self.root.geometry("900x560")
        self.root.minsize(680, 420)

        try:
            style = ttk.Style()
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except Exception:
            pass

        self._build_ui()
        self._setup_tray()

        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Unmap>", self._on_unmap)

        self.clock_label.config(text=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.refresh_list()

        self.root.after(200, self._process_queue)
        self.root.after(250, self._tick)
        self.root.mainloop()

    # ---------- 界面 ----------
    def _build_ui(self):
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")
        self.clock_label = ttk.Label(top, text="", font=("Segoe UI", 16, "bold"))
        self.clock_label.pack(side="left")

        btn_bar = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        btn_bar.pack(fill="x")
        ttk.Button(btn_bar, text="添加闹钟", command=self.add_alarm).pack(side="left")
        ttk.Button(btn_bar, text="编辑", command=self.edit_alarm).pack(side="left", padx=4)
        ttk.Button(btn_bar, text="删除", command=self.delete_alarm).pack(side="left")
        ttk.Button(btn_bar, text="启用/禁用", command=self.toggle_alarm).pack(side="left", padx=4)
        ttk.Button(btn_bar, text="立即测试响铃", command=self.test_ring).pack(side="right")

        tree_frame = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        tree_frame.pack(fill="both", expand=True)

        cols = ("status", "type", "time", "repeat", "next_fire", "sound", "label")
        headers = {
            "status": "状态", "type": "类型", "time": "时间",
            "repeat": "重复/日期", "next_fire": "下次响铃",
            "sound": "铃声", "label": "备注"
        }
        widths = {
            "status": 60, "type": 80, "time": 85,
            "repeat": 170, "next_fire": 165, "sound": 100, "label": 150
        }

        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        for c in cols:
            self.tree.heading(c, text=headers[c])
            self.tree.column(c, width=widths[c], anchor="center")
        self.tree.column("label", anchor="w")

        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def refresh_list(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        now = datetime.datetime.now()
        for a in self.store.alarms:
            nf = compute_next_fire(a, now, allow_past_seconds=300)
            if not a.get("enabled", True):
                nf_text = "已禁用"
            elif nf is None:
                nf_text = "已过期"
            else:
                nf_text = nf.strftime("%Y-%m-%d %H:%M:%S")

            self.tree.insert("", "end", iid=a["id"], values=(
                "启用" if a.get("enabled", True) else "禁用",
                TYPE_TEXT.get(a.get("type", "once"), a.get("type", "")),
                a.get("time", ""),
                self._repeat_text(a),
                nf_text,
                a.get("sound_name", ""),
                a.get("label", ""),
            ))

    @staticmethod
    def _repeat_text(a):
        t = a.get("type")
        if t == "once":
            return "单次（响一次后关闭）"
        if t == "weekly":
            days = sorted(a.get("weekdays", []))
            return "、".join(WEEKDAY_NAMES[d] for d in days) if days else "（未选择）"
        if t == "monthly":
            days = sorted(a.get("days", []))
            return "每月 " + "、".join(str(d) for d in days) + " 日" if days else "（未选择）"
        if t == "date":
            return a.get("date", "")
        return ""

    # ---------- 增删改 ----------
    def add_alarm(self):
        self._open_editor(None)

    def edit_alarm(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个闹钟")
            return
        a = self._find_alarm(sel[0])
        if a:
            self._open_editor(a)

    def delete_alarm(self):
        sel = self.tree.selection()
        if not sel:
            return
        if messagebox.askyesno("确认", "确定删除选中的闹钟吗？"):
            self.store.alarms = [a for a in self.store.alarms if a["id"] != sel[0]]
            self.store.save()
            self.refresh_list()

    def toggle_alarm(self):
        sel = self.tree.selection()
        if not sel:
            return
        a = self._find_alarm(sel[0])
        if a:
            a["enabled"] = not a.get("enabled", True)
            if a["enabled"]:
                a["last_triggered"] = ""
            self.store.save()
            self.refresh_list()

    def _find_alarm(self, aid):
        for a in self.store.alarms:
            if a["id"] == aid:
                return a
        return None

    # ---------- 编辑器 ----------
    def _open_editor(self, alarm):
        editing = alarm is not None
        now = datetime.datetime.now()

        if not editing:
            alarm = {
                "id": str(uuid.uuid4()),
                "type": "once",
                "time": (now + datetime.timedelta(minutes=1)).replace(second=0, microsecond=0).strftime("%H:%M:%S"),
                "weekdays": [0, 1, 2, 3, 4],
                "days": [1],
                "date": datetime.date.today().isoformat(),
                "sound_name": self.ringtones[0][0],
                "sound_path": self.ringtones[0][1],
                "label": "",
                "enabled": True,
                "last_triggered": "",
            }

        win = tk.Toplevel(self.root)
        win.title("编辑闹钟" if editing else "添加闹钟")
        win.geometry("500x580")
        win.resizable(True, True)
        win.transient(self.root)
        win.grab_set()

        # --- 类型 ---
        type_var = tk.StringVar(value=alarm.get("type", "once"))
        tyf = ttk.LabelFrame(win, text="闹钟类型", padding=8)
        tyf.pack(fill="x", padx=10, pady=6)
        for val, text in TYPE_ORDER:
            ttk.Radiobutton(tyf, text=text, value=val, variable=type_var).pack(side="left", padx=4)

        # --- 时间 ---
        h, m, s = parse_time_parts(alarm)
        hour_var = tk.StringVar(value=f"{h:02d}")
        min_var = tk.StringVar(value=f"{m:02d}")
        sec_var = tk.StringVar(value=f"{s:02d}")

        tf = ttk.LabelFrame(win, text="响铃时间（时 : 分 : 秒）", padding=8)
        tf.pack(fill="x", padx=10, pady=6)
        ttk.Combobox(tf, values=[f"{i:02d}" for i in range(24)],
                     textvariable=hour_var, width=4, state="readonly").pack(side="left")
        ttk.Label(tf, text=" : ").pack(side="left")
        ttk.Combobox(tf, values=[f"{i:02d}" for i in range(60)],
                     textvariable=min_var, width=4, state="readonly").pack(side="left")
        ttk.Label(tf, text=" : ").pack(side="left")
        ttk.Combobox(tf, values=[f"{i:02d}" for i in range(60)],
                     textvariable=sec_var, width=4, state="readonly").pack(side="left")

        def set_10s_later():
            t = datetime.datetime.now() + datetime.timedelta(seconds=10)
            hour_var.set(f"{t.hour:02d}")
            min_var.set(f"{t.minute:02d}")
            sec_var.set(f"{t.second:02d}")
            type_var.set("once")

        ttk.Button(tf, text="设为10秒后(测试)", command=set_10s_later).pack(side="left", padx=10)

        # --- 重复详情 ---
        container = ttk.Frame(win)
        container.pack(fill="x", padx=10, pady=6)

        once_frame = ttk.LabelFrame(container, text="单次闹钟", padding=8)
        ttk.Label(once_frame, text="到点响铃一次，响后自动关闭。\n若今天该时间已过，则自动安排到明天同一时间。").pack(anchor="w")

        weekdays_var = [tk.BooleanVar(value=(d in alarm.get("weekdays", []))) for d in range(7)]
        week_frame = ttk.LabelFrame(container, text="每周星期几（可多选）", padding=8)
        for d in range(7):
            ttk.Checkbutton(week_frame, text=WEEKDAY_NAMES[d],
                            variable=weekdays_var[d]).pack(side="left", padx=2)

        days_var = {d: tk.BooleanVar(value=(d in alarm.get("days", []))) for d in range(1, 32)}
        month_frame = ttk.LabelFrame(container, text="每月几号（可多选，没有该日期的月份自动跳过）", padding=8)
        for d in range(1, 32):
            row, col = (d - 1) // 7, (d - 1) % 7
            ttk.Checkbutton(month_frame, text=str(d), variable=days_var[d]).grid(
                row=row, column=col, sticky="w", padx=2, pady=1)

        date_var = tk.StringVar(value=alarm.get("date", datetime.date.today().isoformat()))
        once_date_frame = ttk.LabelFrame(container, text="指定日期", padding=8)
        ttk.Label(once_date_frame, text="日期：").pack(side="left")
        ttk.Entry(once_date_frame, textvariable=date_var, width=14).pack(side="left", padx=4)
        ttk.Label(once_date_frame, text="格式 YYYY-MM-DD").pack(side="left")

        def on_type_change(*_):
            for f in (once_frame, week_frame, month_frame, once_date_frame):
                f.pack_forget()
            t = type_var.get()
            if t == "once":
                once_frame.pack(fill="x")
            elif t == "weekly":
                week_frame.pack(fill="x")
            elif t == "monthly":
                month_frame.pack(fill="x")
            elif t == "date":
                once_date_frame.pack(fill="x")

        type_var.trace_add("write", on_type_change)
        on_type_change()

        # --- 铃声 ---
        sound_names = [n for n, _ in self.ringtones]
        default_sound = alarm.get("sound_name", sound_names[0])
        if default_sound not in sound_names:
            default_sound = sound_names[0]
        sound_var = tk.StringVar(value=default_sound)
        sf = ttk.LabelFrame(win, text="铃声", padding=8)
        sf.pack(fill="x", padx=10, pady=6)
        ttk.Combobox(sf, values=sound_names, textvariable=sound_var,
                     state="readonly", width=20).pack(side="left")
        ttk.Button(sf, text="试听 3 秒",
                   command=lambda: self._preview(sound_var.get())).pack(side="left", padx=6)

        # --- 备注 ---
        label_var = tk.StringVar(value=alarm.get("label", ""))
        lf = ttk.LabelFrame(win, text="备注", padding=8)
        lf.pack(fill="x", padx=10, pady=6)
        ttk.Entry(lf, textvariable=label_var).pack(fill="x")

        # --- 按钮 ---
        def on_ok():
            t_str = f"{hour_var.get()}:{min_var.get()}:{sec_var.get()}"
            new_alarm = {
                "id": alarm["id"],
                "time": t_str,
                "type": type_var.get(),
                "weekdays": [d for d in range(7) if weekdays_var[d].get()],
                "days": [d for d in range(1, 32) if days_var[d].get()],
                "date": date_var.get().strip(),
                "sound_name": sound_var.get(),
                "sound_path": None,
                "label": label_var.get().strip(),
                "enabled": True,
                "last_triggered": "",
            }

            if new_alarm["type"] == "weekly" and not new_alarm["weekdays"]:
                messagebox.showerror("错误", "请至少选择一个星期")
                return
            if new_alarm["type"] == "monthly" and not new_alarm["days"]:
                messagebox.showerror("错误", "请至少选择一个日期")
                return
            if new_alarm["type"] == "date":
                try:
                    d = datetime.date.fromisoformat(new_alarm["date"])
                    hh, mm, ss = parse_time_parts(new_alarm)
                    target = datetime.datetime(d.year, d.month, d.day, hh, mm, ss)
                    if target < datetime.datetime.now() - datetime.timedelta(seconds=5):
                        messagebox.showerror("错误", "指定的日期时间已经过去了，请修改。")
                        return
                except ValueError:
                    messagebox.showerror("错误", "日期格式不正确，请使用 YYYY-MM-DD")
                    return

            for n, p in self.ringtones:
                if n == new_alarm["sound_name"]:
                    new_alarm["sound_path"] = p
                    break

            if editing:
                for i, ex in enumerate(self.store.alarms):
                    if ex["id"] == new_alarm["id"]:
                        self.store.alarms[i] = new_alarm
                        break
            else:
                self.store.alarms.append(new_alarm)

            self.store.save()
            self.refresh_list()
            win.destroy()

        bf = ttk.Frame(win, padding=10)
        bf.pack(fill="x", side="bottom")
        ttk.Button(bf, text="取消", command=win.destroy).pack(side="right")
        ttk.Button(bf, text="确定", command=on_ok).pack(side="right", padx=6)

    def _preview(self, name):
        path = None
        for n, p in self.ringtones:
            if n == name:
                path = p
                break
        if self._preview_job:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
        self.player.play(path)
        self._preview_job = self.root.after(3000, self.player.stop)

    def test_ring(self):
        """立即测试响铃和弹窗"""
        self.player.play(self.ringtones[0][1])
        self._show_popup({
            "time": datetime.datetime.now().strftime("%H:%M:%S"),
            "label": "【测试响铃】如果你能听到声音并看到此窗口，说明闹钟功能正常。",
        })

    # ---------- 定时检查 ----------
    def _tick(self):
        try:
            now = datetime.datetime.now()
            self.clock_label.config(text=now.strftime("%Y-%m-%d %H:%M:%S"))

            triggered = []
            changed = False

            for a in self.store.alarms:
                if not a.get("enabled", True):
                    continue

                cand = compute_next_fire(a, now, allow_past_seconds=300)
                if cand is None:
                    continue

                key = cand.strftime("%Y-%m-%d %H:%M:%S")
                now_sec = now.replace(microsecond=0)

                # 到达或刚过（5分钟内的补响窗口）且未触发过
                if now_sec >= cand and a.get("last_triggered", "") != key:
                    a["last_triggered"] = key
                    if a.get("type") in ("once", "date"):
                        a["enabled"] = False
                    triggered.append(a)
                    changed = True

            if triggered:
                if changed:
                    self.store.save()
                self.refresh_list()
                self._fire_alarms(triggered)
        except Exception:
            log("tick error:\n" + traceback.format_exc())
        finally:
            try:
                self.root.after(250, self._tick)
            except Exception:
                pass

    def _fire_alarms(self, alarms):
        # 播放第一个闹钟的声音
        first = alarms[0]
        self.player.play(first.get("sound_path"))
        log(f"FIRE alarms: {[a['id'] for a in alarms]}")
        for a in alarms:
            self._show_popup(a)

    def _show_popup(self, alarm):
        win = tk.Toplevel(self.root)
        win.title("闹钟提醒")
        win.geometry("420x240")
        win.resizable(False, False)
        win.attributes("-topmost", True)

        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=alarm["time"], font=("Segoe UI", 30, "bold")).pack()
        if alarm.get("label"):
            ttk.Label(frame, text=alarm["label"], font=("Segoe UI", 12), wraplength=360).pack(pady=8)
        ttk.Label(frame, text="时间到！现在：" + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  font=("Segoe UI", 10)).pack(pady=4)

        def close():
            self.player.stop()
            try:
                if win in self._active_popups:
                    self._active_popups.remove(win)
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        ttk.Button(frame, text="停止响铃", command=close).pack(pady=12)
        win.protocol("WM_DELETE_WINDOW", close)
        win.lift()
        win.focus_force()
        try:
            win.bell()
        except Exception:
            pass
        self._active_popups.append(win)

    # ---------- 系统托盘 ----------
    def _setup_tray(self):
        if not TRAY_OK:
            return
        img = self._make_icon()
        menu = pystray.Menu(
            pystray.MenuItem("显示主窗口", self._tray_show, default=True),
            pystray.MenuItem("退出", self._tray_quit),
        )
        self.tray_icon = pystray.Icon("pyalarm", img, "闹钟", menu)
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    @staticmethod
    def _make_icon():
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), fill=(220, 60, 60, 255),
                  outline=(255, 255, 255, 255), width=3)
        d.line((32, 32, 32, 12), fill=(255, 255, 255, 255), width=4)
        d.line((32, 32, 48, 40), fill=(255, 255, 255, 255), width=4)
        d.ellipse((28, 28, 36, 36), fill=(255, 255, 255, 255))
        return img

    def _tray_show(self, icon=None, item=None):
        self.msg_queue.put(("show", None))

    def _tray_quit(self, icon=None, item=None):
        self.msg_queue.put(("quit", None))

    def _process_queue(self):
        try:
            while True:
                msg, _ = self.msg_queue.get_nowait()
                if msg == "show":
                    self.show_window()
                elif msg == "quit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        try:
            self.root.after(200, self._process_queue)
        except Exception:
            pass

    # ---------- 最小化到托盘 ----------
    def hide_to_tray(self):
        if TRAY_OK and self.tray_icon:
            self.root.withdraw()
        else:
            self.root.iconify()

    def _on_unmap(self, event):
        if event.widget is self.root:
            try:
                self.root.after(50, self._check_minimize)
            except Exception:
                pass

    def _check_minimize(self):
        try:
            if self.root.state() == "iconic" and TRAY_OK and self.tray_icon:
                self.root.withdraw()
        except tk.TclError:
            pass

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def quit_app(self):
        try:
            self.player.stop()
        except Exception:
            pass
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        try:
            self.root.quit()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    AlarmApp()
