"""Windows desktop front end for the local translation workflow."""

import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from paths_config import MODE_NAMES, PACK_POLICY_NAMES, SOURCE_NAMES, action_paths
from translate import PROJECT


BG = "#F2F5F5"
PAPER = "#FFFFFF"
NAVY = "#173844"
INK = "#193A43"
MUTED = "#536971"
LINE = "#D4DFE0"
TEAL = "#086B61"
ERROR = "#9B412B"
FAMILY = "Microsoft YaHei UI"

TOOLS = (
    ("check-online", "检查更新信息"), ("status", "检查安装状态"),
    ("plan", "生成覆盖报告"), ("details", "查看本模式明细"),
    ("prepare-update", "仅准备官方更新"), ("finish-update", "更新后仅替换"),
    ("apply", "直接替换资源"), ("restore", "还原日服原件"),
    ("recover-update", "意外热更后恢复"),
)
NAMES = dict(TOOLS, **{"guarded-start": "还原并启动查更", "play": "替换并启动游玩",
                       "download-pack": "下载 / 更新", "download-full": "下载完整包", "download-preview": "查看下载量",
                       "import-pack": "导入资源包", "compare-pack": "比较两个索引",
                       "export-pack": "导出完整包", "export-delta": "导出增量包"})
PACK_COMMANDS = {"download-full": "download-pack", "download-preview": "download-pack", "export-delta": "export-pack"}
PATHS = (("cn", "国服游戏目录"), ("jp", "日服游戏目录"), ("launcher", "日服官方启动器"))
MODE_HINTS = {
    "cautious": "数字或格式未对齐时保留日文。商城价格、到账数量和地区专属内容使用日服原文。",
    "relaxed": "采用国服数值和文字格式，部分参数或富文本可能显示异常。商城价格、到账数量和地区专属内容仍使用日服原文。",
}
PACK_POLICY_HINTS = {
    "auto": "通过结构验证的新版资源可重新汉化，已知失败的内容仍会跳过。",
    "conservative": "日志确认发生校验失败、官方原件仍相同的包使用日服原件。",
}


def label(parent, text, *, size=10, color=INK, background=None, bold=False, **kwargs):
    return tk.Label(parent, text=text, bg=background or parent["bg"], fg=color,
                    font=(FAMILY, size, "bold" if bold else "normal"), anchor="w", **kwargs)


def pack_summary(payload):
    def size(value):
        if type(value) is not int or value < 0:
            raise ValueError("资源分卷统计应为非负整数字节数")
        for unit in ("B", "KiB", "MiB"):
            if value < 1024:
                return f"{value:g} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.2f} GiB"

    return "　·　".join(title + " " + size(payload[key]) for key, title in (
        ("total_bytes", "完整"), ("new_bytes", "需传输"), ("reused_bytes", "可复用")))


class TranslationWindow:
    def __init__(self, root, backend):
        self.root = root
        self.backend = backend
        self.scale = max(0.8, root.winfo_fpixels("1i") / 96)
        self.busy = None
        self.messages = queue.Queue()
        self.controls = []
        self.pages = {}
        self.tabs = {}
        self.settings = {key: "" for key, _ in PATHS}
        self.mode = tk.StringVar(master=root, value="cautious")
        self.mode_hint = tk.StringVar(master=root, value=MODE_HINTS["cautious"])
        self.pack_policy = tk.StringVar(master=root, value="auto")
        self.source = tk.StringVar(master=root, value="local")
        self.pack_info = tk.StringVar(master=root)
        self.pack_stats = tk.StringVar(master=root)
        self.play_hint = tk.StringVar(master=root)
        self.page = "home"
        self.result = {}
        self.last_line = ""

        root.title("蓝色星原 · 日服简中工具")
        root.configure(bg=BG)
        width = min(self.u(740), root.winfo_screenwidth() - self.u(24))
        height = min(self.u(482), root.winfo_screenheight() - self.u(68))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, self.u(655)), min(height, self.u(468)))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.make_styles()
        self.icon = tk.PhotoImage(master=root, width=32, height=32)
        self.icon.put(NAVY, to=(0, 0, 32, 32))
        for row in range(2, 31):
            offset = abs(16 - row)
            span = round(14 - 2.75 * offset if offset <= 4 else (14 - offset) * 0.3)
            self.icon.put("#99DCCD", to=(16 - span, row, 17 + span, row + 1))
        root.iconphoto(True, self.icon)
        self.make_header()
        self.make_nav()
        self.make_footer()
        self.content = tk.Frame(root, bg=BG)
        self.content.pack(fill="both", expand=True)
        self.content.rowconfigure(0, weight=1)
        self.content.columnconfigure(0, weight=1)
        for key, build in (("home", self.make_home), ("packs", self.make_packs), ("tools", self.make_tools),
                           ("paths", self.make_paths), ("log", self.make_log)):
            page = tk.Frame(self.content, bg=BG, padx=self.u(24), pady=self.u(14))
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page
            build(page)
        self.show("home")
        try:
            saved = backend.load_settings()
            self.settings.update({key: saved.get(key, "") for key, _ in PATHS})
            self.mode.set(saved.get("mode", "cautious"))
            self.pack_policy.set(saved.get("pack_policy", "auto"))
            self.source.set(saved.get("source", "local"))
        except (OSError, ValueError) as exc:
            self.append(f"无法读取已保存的设置：{exc}\n")
        self.update_mode_hint()
        self.update_play_hint()
        self.fill_paths(self.settings)
        self.detect(initial=True)

    def u(self, logical_pixels):
        return max(1, round(logical_pixels * self.scale))

    def make_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        for name, bg, fg, active, border in (
            ("Action.TButton", TEAL, "white", "#045C53", TEAL),
            ("Soft.TButton", "#E1EFEB", "#135B53", "#CFE7DE", "#BFD9CE"),
            ("Plain.TButton", PAPER, INK, "#EAF3F2", LINE),
        ):
            style.configure(name, font=(FAMILY, 10), padding=(self.u(13), self.u(6)),
                            background=bg, foreground=fg, bordercolor=border, lightcolor=bg,
                            darkcolor=bg, focuscolor=fg, focusthickness=1)
            style.map(name, background=[("disabled", "#EDF1F1"), ("active", active)],
                      foreground=[("disabled", "#83918F")],
                      lightcolor=[("active", active)], darkcolor=[("active", active)])
        style.configure("Settings.TEntry", padding=(self.u(7), self.u(5)), bordercolor=LINE,
                        fieldbackground=PAPER, foreground=INK)
        style.configure("Mode.TRadiobutton", background=BG, foreground=INK, font=(FAMILY, 10),
                        padding=(self.u(5), self.u(3)), focuscolor=TEAL)
        style.map("Mode.TRadiobutton", background=[("active", BG)],
                  foreground=[("disabled", "#83918F"), ("selected", TEAL)])
        style.configure("Activity.Horizontal.TProgressbar", troughcolor="#DCE6E4",
                        background=TEAL, borderwidth=0, thickness=self.u(4))

    def make_header(self):
        header = tk.Frame(self.root, bg=NAVY, padx=self.u(24), pady=self.u(13))
        header.pack(fill="x")
        icon = tk.Canvas(header, width=self.u(42), height=self.u(42), bg=NAVY,
                         highlightthickness=0)
        icon.pack(side="left", padx=(0, self.u(12)))
        points = (21, 2, 25, 16, 40, 21, 25, 25, 21, 40, 16, 25, 2, 21, 16, 16)
        icon.create_polygon(*(self.u(n) for n in points), fill="#99DCCD", outline="")
        icon.create_polygon(*(self.u(n) for n in (21, 11, 23, 19, 31, 21, 23, 23,
                                                   21, 31, 19, 23, 11, 21, 19, 19)),
                            fill=NAVY, outline="")
        label(header, "蓝色星原", size=17, color="white", bold=True).pack(side="left")
        tk.Frame(header, width=self.u(1), height=self.u(22), bg="#54727A").pack(
            side="left", padx=self.u(14))
        label(header, "日服简中工具", size=12, color="#C3DEDD").pack(side="left")

    def make_nav(self):
        nav = tk.Frame(self.root, bg=PAPER, padx=self.u(20))
        nav.pack(fill="x")
        for key, title in (("home", "游玩流程"), ("packs", "国服资源"), ("tools", "资源工具"),
                           ("paths", "路径设置"), ("log", "运行记录")):
            slot = tk.Frame(nav, bg=PAPER)
            slot.pack(side="left")
            button = tk.Button(slot, text=title, font=(FAMILY, 10), relief="flat", bd=0,
                               highlightthickness=1, highlightbackground=PAPER, highlightcolor=TEAL,
                               bg=PAPER, activebackground=PAPER, cursor="hand2",
                               activeforeground=TEAL, padx=self.u(15), pady=self.u(8),
                               command=lambda k=key: self.show(k))
            button.pack(fill="x")
            rule = tk.Frame(slot, height=self.u(3), bg=PAPER)
            rule.pack(fill="x", padx=self.u(9))
            self.tabs[key] = (button, rule)
        tk.Frame(self.root, bg=LINE, height=self.u(1)).pack(fill="x")

    def make_footer(self):
        bar = tk.Frame(self.root, bg=PAPER, padx=self.u(24), pady=self.u(7))
        bar.pack(side="bottom", fill="x")
        tk.Frame(self.root, bg=LINE, height=self.u(1)).pack(side="bottom", fill="x")
        self.dot = tk.Canvas(bar, width=self.u(9), height=self.u(10), highlightthickness=0, bg=PAPER)
        self.dot.pack(side="left", padx=(0, self.u(7)))
        self.spot = self.dot.create_oval(1, self.u(2), self.u(8), self.u(9), outline="", fill=TEAL)
        self.footer = label(bar, "就绪", size=9, color=MUTED)
        self.footer.pack(side="left", fill="x", expand=True)
        self.activity = ttk.Progressbar(bar, length=self.u(55), mode="indeterminate",
                                        style="Activity.Horizontal.TProgressbar")

    def action_button(self, parent, title, handler, style="Plain.TButton"):
        button = ttk.Button(parent, text=title, command=handler, style=style, cursor="hand2")
        self.controls.append(button)
        return button

    def mode_heading(self, page, title):
        heading = tk.Frame(page, bg=BG)
        heading.pack(fill="x")
        label(heading, title, size=16, bold=True).pack(side="left")
        options = tk.Frame(heading, bg=BG)
        options.pack(side="right")
        label(options, "文本模式", size=10, color=MUTED).pack(side="left", padx=(0, self.u(5)))
        for mode, title in MODE_NAMES.items():
            control = ttk.Radiobutton(options, text=title, variable=self.mode, value=mode,
                                      style="Mode.TRadiobutton", command=self.select_mode, cursor="hand2")
            control.pack(side="left")
            self.controls.append(control)
        label(options, "资源包", size=10, color=MUTED).pack(side="left", padx=(self.u(12), self.u(5)))
        for policy, title in PACK_POLICY_NAMES.items():
            control = ttk.Radiobutton(options, text=title, variable=self.pack_policy, value=policy,
                                      style="Mode.TRadiobutton", command=self.select_pack_policy, cursor="hand2")
            control.pack(side="left")
            self.controls.append(control)
        hint = label(page, "", textvariable=self.mode_hint, color=MUTED, size=9, justify="left")
        hint.pack(fill="x", pady=(self.u(2), self.u(7)))
        hint.bind("<Configure>", lambda event: hint.configure(wraplength=max(60, event.width - 2)))

    def make_home(self, page):
        self.mode_heading(page, "启动日服")
        cards = (
            ("01", "让官方检查更新", "进入游戏完成资源检查或热更，随后退出日服游戏和托盘启动器。",
             "guarded-start", "Soft.TButton"),
            ("02", "应用简中并游玩", "",
             "play", "Action.TButton"),
        )
        for num, title, description, action, style in cards:
            card = tk.Frame(page, bg=PAPER, highlightbackground=LINE, highlightthickness=1,
                            padx=self.u(15), pady=self.u(14))
            card.pack(fill="both", expand=True, pady=(0, self.u(8)))
            card.columnconfigure(1, weight=1)
            card.rowconfigure(0, weight=1)
            badge = label(card, num, size=12, color=TEAL, bold=True,
                          background="#E1F0EA", padx=self.u(7), pady=self.u(3))
            badge.grid(row=0, column=0, sticky="w", padx=(0, self.u(12)))
            words = tk.Frame(card, bg=PAPER)
            words.grid(row=0, column=1, sticky="ew")
            label(words, title, size=12, bold=True).pack(anchor="w")
            desc = label(words, description, size=10, color=MUTED, justify="left")
            if action == "play":
                desc.configure(textvariable=self.play_hint)
            desc.pack(fill="x", pady=(self.u(4), 0))
            words.bind("<Configure>", lambda event, text=desc: text.configure(wraplength=max(60, event.width - 2)))
            self.action_button(card, NAMES[action], lambda a=action: self.run(a), style).grid(
                row=0, column=2, padx=(self.u(12), 0))

    def make_packs(self, page):
        heading = tk.Frame(page, bg=BG)
        heading.pack(fill="x")
        label(heading, "国服资源来源", size=16, bold=True).pack(side="left")
        options = tk.Frame(heading, bg=BG)
        options.pack(side="right")
        for source, title in SOURCE_NAMES.items():
            choice = ttk.Radiobutton(options, text=title, variable=self.source, value=source,
                                     command=self.select_source, style="Mode.TRadiobutton", cursor="hand2")
            choice.pack(side="left")
            self.controls.append(choice)
        label(page, "", textvariable=self.pack_info, size=9, color=MUTED).pack(
            anchor="w", pady=(self.u(3), self.u(8)))
        body = tk.Frame(page, bg=PAPER, padx=self.u(11), pady=self.u(4), highlightbackground=LINE,
                        highlightthickness=1)
        body.pack(fill="x")
        body.columnconfigure(0, weight=1)
        groups = (
            ("GitHub 最新资源", "按需更新会复用本机分卷。", ("download-preview", "download-full", "download-pack")),
            ("本地资源包", "完整包与增量包均可选索引导入。", ("compare-pack", "import-pack")),
            ("从国服导出", "增量包以选定的旧索引为基准。", ("export-delta", "export-pack")),
        )
        for row, (title, detail, actions) in enumerate(groups):
            words = tk.Frame(body, bg=PAPER)
            words.grid(row=row, column=0, sticky="ew", pady=self.u(6))
            label(words, title, size=11, bold=True).pack(anchor="w")
            label(words, detail, size=9, color=MUTED).pack(anchor="w")
            buttons = tk.Frame(body, bg=PAPER)
            buttons.grid(row=row, column=1, sticky="e")
            for action in actions:
                style = "Action.TButton" if action == "download-pack" else "Plain.TButton"
                self.action_button(buttons, NAMES[action], lambda a=action: self.run(a), style).pack(
                    side="left", padx=(self.u(4), 0))
        label(page, "", textvariable=self.pack_stats, size=9, color=TEAL).pack(
            anchor="w", pady=(self.u(5), 0))

    def make_tools(self, page):
        self.mode_heading(page, "资源工具")
        body = tk.Frame(page, bg=PAPER, highlightbackground=LINE, highlightthickness=1,
                        padx=self.u(15), pady=self.u(5))
        body.pack(fill="x")
        groups = (("检查", ("check-online", "status")), ("报告", ("plan", "details")),
                  ("替换", ("apply", "finish-update")),
                  ("还原", ("restore", "prepare-update", "recover-update")))
        for row, (group, actions) in enumerate(groups):
            label(body, group, size=10, color=MUTED, bold=True).grid(
                row=row, column=0, sticky="w", padx=(0, self.u(12)), pady=self.u(6))
            for col, action in enumerate(actions, 1):
                self.action_button(body, NAMES[action], lambda a=action: self.run(a)).grid(
                    row=row, column=col, sticky="ew", padx=self.u(3), pady=self.u(6))
        for col in range(1, 4):
            body.columnconfigure(col, weight=1, uniform="tool")

    def make_paths(self, page):
        label(page, "客户端路径", size=16, bold=True).pack(anchor="w", pady=(0, self.u(9)))
        body = tk.Frame(page, bg=PAPER, highlightbackground=LINE, highlightthickness=1,
                        padx=self.u(14), pady=self.u(8))
        body.pack(fill="x")
        body.columnconfigure(1, weight=1)
        self.vars = {}
        for row, (key, title) in enumerate(PATHS):
            label(body, title, size=10).grid(row=row, column=0, sticky="w", padx=(0, self.u(9)))
            self.vars[key] = tk.StringVar()
            entry = ttk.Entry(body, textvariable=self.vars[key], font=(FAMILY, 9), style="Settings.TEntry")
            entry.grid(row=row, column=1, sticky="ew", pady=self.u(5))
            self.controls.append(entry)
            self.action_button(body, "浏览…", lambda k=key: self.browse(k)).grid(
                row=row, column=2, padx=(self.u(9), 0))
        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", pady=(self.u(10), 0))
        self.action_button(bar, "保存路径", self.save_paths, "Action.TButton").pack(side="right")
        self.action_button(bar, "自动检测", self.detect).pack(side="right", padx=self.u(8))
        label(bar, "使用资源包时可以留空国服目录。", color=MUTED, size=9).pack(side="left")
        label(page, "启动器位于日服游戏旁时可留空。有多份日服时，请在启动器中选中同一安装。",
              color=MUTED, size=9).pack(anchor="w", pady=(self.u(5), 0))

    def make_log(self, page):
        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", pady=(0, self.u(8)))
        label(bar, "运行记录", size=16, bold=True).pack(side="left")
        ttk.Button(bar, text="复制记录", style="Plain.TButton", cursor="hand2",
                   command=self.copy_log).pack(side="right")
        ttk.Button(bar, text="打开查更记录目录", style="Plain.TButton", cursor="hand2",
                   command=self.open_preparation_logs).pack(side="right", padx=self.u(6))
        frame = tk.Frame(page, bg=PAPER, highlightbackground=LINE, highlightthickness=1)
        frame.pack(fill="both", expand=True)
        self.log = tk.Text(frame, bg=PAPER, fg=INK, font=(FAMILY, 9), bd=0, highlightthickness=0,
                           selectbackground="#A3D9CE", wrap="char", state="disabled",
                           padx=self.u(10), pady=self.u(6), width=1, height=3)
        scrollbar = ttk.Scrollbar(frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

    def show(self, key):
        self.page = key
        self.pages[key].tkraise()
        if key == "packs":
            self.refresh_pack_info()
        for name, (button, rule) in self.tabs.items():
            button.configure(fg=TEAL if key == name else MUTED)
            rule.configure(bg=TEAL if key == name else PAPER)

    def status(self, text, color=TEAL):
        self.dot.itemconfigure(self.spot, fill=color)
        self.footer.configure(text=text, fg=ERROR if color == ERROR else INK)

    def append(self, text):
        at_bottom = self.log.yview()[1] >= 0.999
        self.log.configure(state="normal")
        self.log.insert("end", text)
        if int(self.log.index("end-1c").split(".")[0]) > 3500:
            self.log.delete("1.0", "501.0")
        self.log.configure(state="disabled")
        if at_bottom:
            self.log.see("end")

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log.get("1.0", "end-1c"))
        if not self.busy:
            self.status("已复制运行记录。")

    def open_preparation_logs(self):
        from native_install import NativeInstallation
        try:
            jp = self.vars["jp"].get().strip()
            if not jp:
                raise ValueError("请先在路径设置中选择日服目录。")
            folder = NativeInstallation(jp, PROJECT / "local-state").state / "logs"
            if not folder.is_dir():
                raise ValueError("这个日服安装还没有保存的查更记录。")
            os.startfile(str(folder))
        except (OSError, ValueError) as exc:
            self.status(str(exc), ERROR)

    def form(self):
        return {key: var.get().strip() for key, var in self.vars.items()}

    def fill_paths(self, values):
        for key, var in self.vars.items():
            var.set(values.get(key) or "")

    def browse(self, key):
        if self.busy:
            return
        current = Path(self.vars[key].get())
        parent = current if current.is_dir() else current.parent
        options = {"parent": self.root, "initialdir": str(parent) if parent.is_dir() else None}
        if key == "launcher":
            chosen = filedialog.askopenfilename(title="选择日服官方启动器", filetypes=[("启动器", "*.exe")], **options)
        else:
            chosen = filedialog.askdirectory(title=dict(PATHS)[key], mustexist=True, **options)
        if chosen:
            self.vars[key].set(chosen)
            self.status("路径已修改，点击「保存路径」后生效。")

    def save_paths(self):
        if self.busy:
            return
        values = self.form()
        try:
            saved = self.backend.save_settings(values)
        except (OSError, ValueError) as exc:
            self.status(str(exc), ERROR)
            self.append(f"路径保存失败：{exc}\n")
            return
        self.settings = {key: saved[key] for key, _ in PATHS}
        self.fill_paths(saved)
        self.status("已保存客户端路径。")

    def select_mode(self):
        mode = self.mode.get()
        try:
            self.backend.save_mode(mode)
        except (OSError, ValueError) as exc:
            self.mode.set(self.backend.load_settings().get("mode", "cautious"))
            self.status(str(exc), ERROR)
            self.append(f"模式保存失败：{exc}\n")
        else:
            self.status(f"已选择{MODE_NAMES[mode]}模式，下次生成报告或替换资源时生效。")
        self.update_mode_hint()

    def update_mode_hint(self):
        self.mode_hint.set(MODE_HINTS[self.mode.get()] + " " + PACK_POLICY_HINTS[self.pack_policy.get()])

    def select_pack_policy(self):
        policy = self.pack_policy.get()
        try:
            self.backend.save_pack_policy(policy)
        except (OSError, ValueError) as exc:
            self.pack_policy.set(self.backend.load_settings().get("pack_policy", "auto"))
            self.status(str(exc), ERROR)
            self.append(f"资源包策略保存失败：{exc}\n")
        else:
            self.status(f"已选择「{PACK_POLICY_NAMES[policy]}」，下次生成报告或替换资源时生效。")
        self.update_mode_hint()

    def refresh_pack_info(self):
        try:
            version = self.backend.pack_version()
            self.pack_info.set(f"已导入的国服版本　{version}" if version else "尚未导入国服资源包")
        except (OSError, ValueError, KeyError) as exc:
            self.pack_info.set(f"资源包状态无法读取：{exc}")

    def update_play_hint(self):
        self.play_hint.set("使用已导入资源包；有新版本时可在「国服资源」更新。" if self.source.get() == "pack"
                           else "使用本地国服资源。未安装国服时，可在「国服资源」下载或导入资源包。")

    def select_source(self):
        try:
            self.backend.save_source(self.source.get())
        except (OSError, ValueError) as exc:
            self.source.set(self.backend.load_settings().get("source", "local"))
            self.status(str(exc), ERROR)
            self.append(f"资源来源保存失败：{exc}\n")
        else:
            self.status(f"已选用{SOURCE_NAMES[self.source.get()]}。")
        self.update_play_hint()

    def begin(self, action, worker):
        if self.busy:
            return
        self.busy = action
        self.last_line = ""
        self.result = {}
        for control in self.controls:
            control.state(["disabled"])
        self.activity.pack(side="right")
        self.activity.start(12)
        title = NAMES.get(action, "检测客户端路径")
        self.status(f"正在{title}…")
        if action != "detect":
            self.append(f"\n[{datetime.now():%H:%M:%S}]  {title}\n")
        def task():
            try:
                worker()
            except Exception as exc:
                self.messages.put(("error", str(exc)))
        threading.Thread(target=task, daemon=True).start()
        self.root.after(55, self.pump)

    def detect(self, initial=False):
        current = self.form()
        pack = self.source.get() == "pack"
        def worker():
            detected = self.backend.detect_settings(current, include_cn=not (initial and pack))
            different = []
            if initial:
                for key, saved in current.items():
                    if saved:
                        if Path(saved) != Path(detected[key]):
                            different.append(key)
                        detected[key] = saved
                if "jp" in different and not current["launcher"]:
                    detected["launcher"] = ""
            self.messages.put(("detected", (detected, initial, different)))
        self.begin("detect", worker)

    def run(self, action):
        if self.busy:
            return
        cli_action = PACK_COMMANDS.get(action, action)
        form = self.form()
        if any(form[key] != self.settings[key] for key in action_paths(cli_action, self.source.get())):
            self.show("paths")
            self.status("请先保存已修改的路径。", ERROR)
            return
        settings = {**self.settings, "mode": self.mode.get(), "source": self.source.get(),
                    "pack_policy": self.pack_policy.get()}
        if cli_action == "export-pack":
            if not settings["cn"]:
                self.show("paths")
                self.status("导出前请先选择并保存国服游戏目录。", ERROR)
                return
        if action in ("compare-pack", "export-delta"):
            base = filedialog.askopenfilename(parent=self.root, title="选择用作比较基准的旧资源包索引",
                                              filetypes=[("国服资源包索引", "*.json")])
            if not base:
                return
            settings["base"] = base
        if cli_action == "export-pack" or action == "download-full":
            title = "选择完整包下载文件夹" if action == "download-full" else "选择国服资源包导出文件夹"
            output = filedialog.askdirectory(parent=self.root, title=title, mustexist=True)
            if not output:
                return
            settings["output"] = output
        elif action in ("import-pack", "compare-pack"):
            bundled_index = PROJECT / "cn-resources" / "cn-resources.json"
            if not bundled_index.is_file():
                bundled_index = PROJECT / "cn-resources.json"
            title = "选择要比较的新版资源包索引" if action == "compare-pack" else "选择完整包或增量包的资源索引"
            chosen = filedialog.askopenfilename(parent=self.root, title=title,
                                                initialdir=str(bundled_index.parent) if bundled_index.is_file() else None,
                                                initialfile=bundled_index.name if bundled_index.is_file() else None,
                                                filetypes=[("国服资源包索引", "*.json")])
            if not chosen:
                return
            settings["pack"] = chosen
        if cli_action == "download-pack":
            settings["strategy"] = "full" if action == "download-full" else "incremental"
            settings["preview"] = action == "download-preview"
        def worker():
            try:
                cmd = self.backend.command(cli_action, settings)
            except (ValueError, OSError) as exc:
                self.messages.put(("invalid", str(exc)))
                return
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace", bufsize=1,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
                for line in child.stdout:
                    self.messages.put(("line", line))
                self.messages.put(("done", child.wait()))
        if cli_action in ("status", "plan", "check-online", "download-pack", "import-pack", "export-pack", "compare-pack"):
            self.show("log")
        self.begin(action, worker)

    def end(self):
        self.busy = None
        self.activity.stop()
        self.activity.pack_forget()
        for control in self.controls:
            control.state(["!disabled"])

    def pump(self):
        for _ in range(120):
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            action = self.busy
            if kind == "line":
                if value.startswith(("还原结果：", "更新准备结果：")):
                    try:
                        self.result = json.loads(value.partition("：")[2])
                    except ValueError:
                        pass
                    else:
                        if value.startswith("更新准备结果："):
                            continue  # The preparation workflow prints the same decisions in Chinese.
                self.append(value)
                if value.strip():
                    self.last_line = value.strip()
                if value.startswith("资源分卷统计："):
                    try:
                        self.result["pack_stats"] = pack_summary(json.loads(value.partition("：")[2]))
                    except (KeyError, TypeError, ValueError):
                        pass
                if value.startswith(("正在", "将从", "操作未完成")):
                    self.status(value.strip()[:75])
                continue
            self.end()
            if kind == "detected":
                settings, initial, different = value
                self.fill_paths(settings)
                if initial:
                    self.settings = self.form()
                if different:
                    self.show("paths")
                    self.status("检测结果与已保存路径不同。已保留原选择，可点击「自动检测」重新查找。")
                elif not settings.get("jp"):
                    self.show("paths")
                    self.status("请设置日服游戏目录。导入、下载和导出资源包可在「国服资源」操作。")
                elif not settings.get("cn") and self.source.get() == "local":
                    self.show("packs")
                    self.status("未检测到国服。可在此下载或导入资源包，也可在路径设置中指定国服。")
                else:
                    self.status("已识别所需的游戏目录。" if initial else "检测完成，点击「保存路径」后生效。")
            elif kind in ("error", "invalid"):
                self.show("paths" if kind == "invalid" or action == "detect" else "log")
                self.append(f"操作未完成：{value}\n")
                self.status(value[:75], ERROR)
            elif value != 0:
                self.show("log")
                self.status(f"{NAMES[action]}未完成，请查看运行记录。", ERROR)
            elif action in ("import-pack", "download-pack", "download-full"):
                self.show("packs")
                self.source.set("pack")
                self.select_source()
            elif action in ("compare-pack", "download-preview", "export-pack", "export-delta"):
                self.show("packs")
                self.status(f"{NAMES[action]}已完成。详情见运行记录。")
            elif self.result.get("action") == "official_download_pending":
                self.show("log")
                self.status(f"已从本地还原 {self.result['files']} 个文件。请进入日服官方游戏完成续传。")
            elif action == "restore" and self.result.get("action") == "version_changed":
                self.show("log")
                self.status("版本已变化，请查看残留文件和恢复提示。", ERROR)
            else:
                notices = {"guarded-start": "日服启动器已打开。查更结束后退出游戏和启动器，再执行第二步。",
                           "play": "汉化已就绪，日服启动器已打开。",
                           "recover-update": "恢复检查已完成，处理结果见运行记录。"}
                if action == "restore" and self.result.get("action") == "no_backup":
                    notices["restore"] = "该安装没有本工具登记的备份。"
                self.status(notices.get(action, self.last_line[:75] or f"{NAMES[action]}已完成。"))
            if "pack_stats" in self.result and kind == "done" and value == 0:
                self.pack_stats.set(f"{NAMES[action]}　{self.result['pack_stats']}")
            return
        if self.busy:
            self.root.after(60, self.pump)

    def close(self):
        if self.busy:
            self.status("操作仍在进行，请等完成后再关闭窗口。", ERROR)
            return
        self.root.destroy()


def main():
    import desktop_backend
    if sys.platform == "win32":
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    TranslationWindow(root, desktop_backend)
    root.mainloop()


if __name__ == "__main__":
    main()
