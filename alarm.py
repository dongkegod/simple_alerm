# -*- coding: utf-8 -*-
"""
Python 闹钟（Windows）
依赖：pip install pystray pillow
"""

import os
import json
import uuid
import queue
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

ALARM_FILE = Path.home() / ".pyalarms.json"
WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


# ==================== 铃声 ====================
def scan_ringtones():
    """扫描 Windows 系统自带铃声，返回 [(显示名, 路径), ...]"""
    win = Path(os.environ.get("WINDIR", r"C:\Windows"))
    media = win / "Media"
    result = []
    for i in range(1, 6):
        p = media / f"Alarm0{i}.wav"
        if p.exists():
            result.append((f"Alarm 0{i}", str(p)))
    if not result:
        for name in ["chimes.wav", "notify.wav", "tada.wav", "ding.wav", "Ring01.wav"]:
            p = media / name
            if p.exists():
                result.append((name[:-4], str(p)))
    if not result:
        result.append(("系统蜂鸣", None))
    return result


class SoundPlayer:
    def __init__(self):
        self.beep_stop = threading.Event()

    def play(self, path):
        self.stop()
        if path and os.path.exists(path):
            try:
                winsound.PlaySound(
                    path,
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP
                )
                return
            except RuntimeError:
                pass
        # 没有可用 wav → 用 Beep 循环
        self.beep_stop.clear()
        threading.Thread(target=self._beep_loop, daemon=True).start()

    def _beep_loop(self):
        while not self.beep_stop.is_set():
            try:
                winsound.Beep(880, 250)
                winsound.Beep(1175, 250)
            except RuntimeError:
                pass
            self.beep_stop.wait(0.3)

    def stop(self):
        self.beep_stop.set()
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except RuntimeError:
            pass
        try:
            winsound.PlaySound(None, 0)
        except RuntimeError:
            pass


# ==================== 存储 ====================
class AlarmStore:
    def __init__(self, path):
        self.path = path
        self.alarms = []
        self.load()

    def load(self):
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self.alarms = data
            except Exception:
                self.alarms = []

    def save(self):
        try:
            self.path.write_text(
                json.dumps(self.alarms, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            print("保存失败:", e)


# ==================== 主程序 ====================
class AlarmApp:
    def __init__(self):
        self.store = AlarmStore(ALARM_FILE)
        self.player = SoundPlayer()
        self.ringtones = scan_ringtones()
        self.msg_queue = queue.Queue()
        self.tray_icon = None
        self._preview_job = None

        self.root = tk.Tk()
        self.root.title("闹钟")
        self.root.geometry("820x520")
        self.root.minsize(620, 400)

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
        self.root.after(1000, self._tick)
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

        tree_frame = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        tree_frame.pack(fill="both", expand=True)

        cols = ("time", "type", "repeat", "sound", "label", "status")
        headers = {"time": "时间", "type": "类型", "repeat": "重复",
                   "sound": "铃声", "label": "备注", "status": "状态"}
        widths = {"time": 80, "type": 80, "repeat": 220, "sound": 130,
                  "label": 180, "status": 70}

        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        for c in cols:
            self.tree.heading(c, text=headers[c])
            self.tree.column(c, width=widths[c], anchor="center")
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def refresh_list(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        for a in self.store.alarms:
            self.tree.insert("", "end", iid=a["id"], values=(
                a["time"],
                self._type_text(a),
                self._repeat_text(a),
                a.get("sound_name", ""),
                a.get("label", ""),
                "启用" if a.get("enabled") else "禁用",
            ))

    @staticmethod
    def _type_text(a):
        return {"weekly": "每周", "monthly": "每月", "once": "指定日期"}.get(a["type"], a["type"])

    @staticmethod
    def _repeat_text(a):
        t = a.get("type")
        if t == "weekly":
            days = sorted(a.get("weekdays", []))
            if not days:
                return "（未选择）"
            return "、".join(WEEKDAY_NAMES[d] for d in days)
        if t == "monthly":
            days = sorted(a.get("days", []))
            if not days:
                return "（未选择）"
            return "每月 " + "、".join(str(d) for d in days) + " 日"
        if t == "once":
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
        if not editing:
            alarm = {
                "id": str(uuid.uuid4()),
                "type": "weekly",
                "weekdays": [0, 1, 2, 3, 4],
                "days": [1],
                "date": datetime.date.today().isoformat(),
                "time": "07:00",
                "sound": self.ringtones[0][1],
                "sound_name": self.ringtones[0][0],
                "label": "",
                "enabled": True,
                "last_triggered": "",
            }

        win = tk.Toplevel(self.root)
        win.title("编辑闹钟" if editing else "添加闹钟")
        win.geometry("460x540")
        win.resizable(True, True)
        win.transient(self.root)
        win.grab_set()

        # --- 时间 ---
        h, m = alarm["time"].split(":")
        hour_var = tk.StringVar(value=f"{int(h):02d}")
        min_var = tk.StringVar(value=f"{int(m):02d}")
        tf = ttk.LabelFrame(win, text="时间", padding=8)
        tf.pack(fill="x", padx=10, pady=6)
        ttk.Combobox(tf, values=[f"{i:02d}" for i in range(24)],
                     textvariable=hour_var, width=4, state="readonly").pack(side="left")
        ttk.Label(tf, text=" : ").pack(side="left")
        ttk.Combobox(tf, values=[f"{i:02d}" for i in range(60)],
                     textvariable=min_var, width=4, state="readonly").pack(side="left")

        # --- 重复方式 ---
        type_var = tk.StringVar(value=alarm["type"])
        tyf = ttk.LabelFrame(win, text="重复方式", padding=8)
        tyf.pack(fill="x", padx=10, pady=6)
        for text, val in [("每周", "weekly"), ("每月", "monthly"), ("指定日期", "once")]:
            ttk.Radiobutton(tyf, text=text, value=val, variable=type_var).pack(side="left", padx=4)

        # --- 重复详情容器 ---
        container = ttk.Frame(win)
        container.pack(fill="x", padx=10, pady=6)

        # 每周
        weekdays_var = [tk.BooleanVar(value=(d in alarm.get("weekdays", []))) for d in range(7)]
        week_frame = ttk.LabelFrame(container, text="星期", padding=8)
        for d in range(7):
            ttk.Checkbutton(week_frame, text=WEEKDAY_NAMES[d],
                            variable=weekdays_var[d]).pack(side="left", padx=3)

        # 每月
        days_var = {d: tk.BooleanVar(value=(d in alarm.get("days", []))) for d in range(1, 32)}
        month_frame = ttk.LabelFrame(container, text="每月日期", padding=8)
        for d in range(1, 32):
            row, col = (d - 1) // 7, (d - 1) % 7
            ttk.Checkbutton(month_frame, text=str(d), variable=days_var[d]).grid(
                row=row, column=col, sticky="w", padx=2, pady=1)

        # 指定日期
        date_var = tk.StringVar(value=alarm.get("date", datetime.date.today().isoformat()))
        once_frame = ttk.LabelFrame(container, text="指定日期", padding=8)
        ttk.Label(once_frame, text="日期：").pack(side="left")
        ttk.Entry(once_frame, textvariable=date_var, width=14).pack(side="left", padx=4)
        ttk.Label(once_frame, text="格式 YYYY-MM-DD").pack(side="left")

        def on_type_change(*_):
            for f in (week_frame, month_frame, once_frame):
                f.pack_forget()
            t = type_var.get()
            if t == "weekly":
                week_frame.pack(fill="x")
            elif t == "monthly":
                month_frame.pack(fill="x")
            else:
                once_frame.pack(fill="x")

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
        ttk.Button(sf, text="试听",
                   command=lambda: self._preview(sound_var.get())).pack(side="left", padx=6)

        # --- 备注 ---
        label_var = tk.StringVar(value=alarm.get("label", ""))
        lf = ttk.LabelFrame(win, text="备注", padding=8)
        lf.pack(fill="x", padx=10, pady=6)
        ttk.Entry(lf, textvariable=label_var).pack(fill="x")

        # --- 按钮 ---
        def on_ok():
            new_alarm = {
                "id": alarm["id"],
                "time": f"{hour_var.get()}:{min_var.get()}",
                "type": type_var.get(),
                "weekdays": [d for d in range(7) if weekdays_var[d].get()],
                "days": [d for d in range(1, 32) if days_var[d].get()],
                "date": date_var.get().strip(),
                "sound_name": sound_var.get(),
                "sound": None,
                "label": label_var.get().strip(),
                "enabled": alarm.get("enabled", True),
                "last_triggered": "",
            }
            # 校验
            if new_alarm["type"] == "weekly" and not new_alarm["weekdays"]:
                messagebox.showerror("错误", "请至少选择一个星期")
                return
            if new_alarm["type"] == "monthly" and not new_alarm["days"]:
                messagebox.showerror("错误", "请至少选择一个日期")
                return
            if new_alarm["type"] == "once":
                try:
                    datetime.date.fromisoformat(new_alarm["date"])
                except ValueError:
                    messagebox.showerror("错误", "日期格式不正确，请使用 YYYY-MM-DD")
                    return
            # 铃声路径
            for n, p in self.ringtones:
                if n == new_alarm["sound_name"]:
                    new_alarm["sound"] = p
                    break
            # 保存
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

        def on_cancel():
            win.destroy()

        bf = ttk.Frame(win, padding=10)
        bf.pack(fill="x", side="bottom")
        ttk.Button(bf, text="取消", command=on_cancel).pack(side="right")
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

    # ---------- 定时检查 ----------
    def _tick(self):
        try:
            now = datetime.datetime.now()
            self.clock_label.config(text=now.strftime("%Y-%m-%d %H:%M:%S"))

            triggered = []
            for a in self.store.alarms:
                key = self._trigger_key(a, now)
                if key:
                    a["last_triggered"] = key
                    if a.get("type") == "once":
                        a["enabled"] = False
                    triggered.append(a)

            if triggered:
                self.store.save()
                self.refresh_list()
                self._fire_alarms(triggered)
        except Exception as e:
            print("tick error:", e)
        finally:
            self.root.after(1000, self._tick)

    @staticmethod
    def _trigger_key(a, now):
        if not a.get("enabled"):
            return None
        try:
            h, m = map(int, a["time"].split(":"))
        except Exception:
            return None
        if now.hour != h or now.minute != m:
            return None
        key = now.strftime("%Y-%m-%d %H:%M")
        if a.get("last_triggered") == key:
            return None
        t = a.get("type")
        if t == "weekly":
            if now.weekday() not in a.get("weekdays", []):
                return None
        elif t == "monthly":
            if now.day not in a.get("days", []):
                return None
        elif t == "once":
            if a.get("date") != now.strftime("%Y-%m-%d"):
                return None
        else:
            return None
        return key

    def _fire_alarms(self, alarms):
        self.player.play(alarms[0].get("sound"))
        for a in alarms:
            self._show_popup(a)

    def _show_popup(self, alarm):
        win = tk.Toplevel(self.root)
        win.title("闹钟")
        win.geometry("380x220")
        win.resizable(False, False)
        win.attributes("-topmost", True)

        frame = ttk.Frame(win, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=alarm["time"], font=("Segoe UI", 32, "bold")).pack()
        if alarm.get("label"):
            ttk.Label(frame, text=alarm["label"], font=("Segoe UI", 14)).pack(pady=6)
        ttk.Label(frame, text=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                  font=("Segoe UI", 10)).pack(pady=4)

        def close():
            self.player.stop()
            try:
                win.destroy()
            except Exception:
                pass

        ttk.Button(frame, text="停止铃声", command=close).pack(pady=10)
        win.protocol("WM_DELETE_WINDOW", close)
        win.lift()
        win.focus_force()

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
