# -*- coding: utf-8 -*-
"""
XuanFrame 輕量影片播放器
- 播放核心：libmpv（支援幾乎所有影片格式，可用顯示卡硬體解碼，省 CPU）
- 剪輯 / 轉檔 / GIF / 字幕處理：FFmpeg
- 介面：CustomTkinter（圓角卡片、膠囊切換、七組主題色）
"""
import os
import re
import sys
import copy
import gc
import glob
import gzip
import html
import json
import math
import queue
import random
import shutil
import subprocess
import threading
import time
import zlib
import bisect
import unicodedata
import urllib.error
import urllib.request
import tkinter as tk
from collections import deque
from urllib.parse import urlparse
from tkinter import ttk, filedialog, messagebox
from tkinter import font as tkfont

try:
    import customtkinter as ctk
except ImportError as err:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror("缺少介面套件",
                         "找不到 customtkinter。\n\n請在命令提示字元執行：pip install customtkinter\n\n"
                         f"錯誤訊息：{err}")
    sys.exit(1)

APP_VERSION = "1.5"
CORE_BUILD = "80ed200ba12839a1"      # 主程式的版本記號（打包時自動填），外掛要跟它一樣才會載入

# ---------- 讓程式找得到同資料夾的 libmpv-2.dll / ffmpeg.exe ----------
# 打包成 .exe 後（frozen），程式所在位置要用 sys.executable 來找
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
_dll_dirs = [APP_DIR]
if hasattr(sys, "_MEIPASS"):
    _dll_dirs.append(sys._MEIPASS)
os.environ["PATH"] = os.pathsep.join(_dll_dirs + [os.environ.get("PATH", "")])
if hasattr(os, "add_dll_directory"):
    for _d in _dll_dirs:
        try:
            os.add_dll_directory(_d)
        except OSError:
            pass

try:
    import mpv
except (ImportError, OSError) as err:
    _r = tk.Tk()
    _r.withdraw()
    messagebox.showerror(
        "缺少播放核心",
        "找不到 python-mpv 或 libmpv。\n\n"
        "1. 在命令提示字元執行：pip install python-mpv\n"
        "2. 把 libmpv-2.dll 放到 player.py 同一個資料夾\n\n"
        f"錯誤訊息：{err}",
    )
    sys.exit(1)


TOOL_DIRS = [APP_DIR]    # 找小工具的資料夾（外掛也可以加上自己的資料夾）


def find_tool(name):
    """先找程式旁邊（和外掛資料夾）的 name.exe，再找系統 PATH"""
    for d in TOOL_DIRS:
        for n in (name + ".exe", name):
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return shutil.which(name)


# 書籤、設定存在使用者的 AppData，截圖預設存在「圖片\XuanFrame」
# （裝在 Program Files 時，程式資料夾不能寫入，所以不能存在程式旁邊）
_appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
DATA_DIR = os.path.join(_appdata, "XuanFrame")
OLD_DATA_DIR = os.path.join(_appdata, "LitePlayer")     # 改名前（LitePlayer）的資料夾
if not os.path.isdir(DATA_DIR) and os.path.isdir(OLD_DATA_DIR):
    # 設定、書籤、收藏、播放清單、外掛都搬過來；快取不用
    try:
        shutil.copytree(OLD_DATA_DIR, DATA_DIR,
                        ignore=shutil.ignore_patterns("cache", "*.tmp", "__pycache__"))
    except (OSError, shutil.Error):
        pass
os.makedirs(DATA_DIR, exist_ok=True)
BOOKMARK_FILE = os.path.join(DATA_DIR, "bookmarks.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
CACHE_DIR = os.path.join(DATA_DIR, "cache")       # 播放用的硬碟快取（關閉程式時清掉）
UPDATES_DIR = os.path.join(DATA_DIR, "updates")   # 下載的新版安裝檔
_pictures = os.path.join(os.path.expanduser("~"), "Pictures")
SCREENSHOT_DIR = os.path.join(_pictures if os.path.isdir(_pictures) else DATA_DIR,
                              "XuanFrame")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows 上不跳黑色視窗

VIDEO_TYPES = [
    ("影片檔", "*.mp4 *.mkv *.avi *.mov *.wmv *.flv *.webm *.m4v *.ts *.m2ts "
              "*.mpg *.mpeg *.3gp *.rmvb *.rm *.vob *.ogv"),
    ("音訊檔", "*.mp3 *.m4a *.aac *.flac *.wav *.ogg *.opus *.wma"),
    ("所有檔案", "*.*"),
]
SUB_TYPES = [("字幕檔", "*.srt *.ass *.ssa *.vtt *.sub *.sup"), ("所有檔案", "*.*")]
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus"}
AUDIO_SAVE_TYPES = [("MP3 音訊", "*.mp3"), ("M4A 音訊", "*.m4a"), ("WAV 音訊", "*.wav")]
VIDEO_SAVE_TYPES = [("MP4 影片", "*.mp4"), ("MKV 影片", "*.mkv"), ("WebM 影片", "*.webm"),
                    ("MOV 影片", "*.mov")]
# 解析度用「短邊」計算：橫的影片看高度，手機直拍的影片看寬度
RESOLUTIONS = [("原始解析度", None), ("2160p (4K)", 2160), ("1440p", 1440),
               ("1080p", 1080), ("720p", 720), ("480p", 480), ("360p", 360),
               ("240p", 240)]
NORMAL_CACHE_SECS = 60    # 平常只往前預讀 60 秒
# 快轉間隔（← → 鍵和按鈕用；Shift + ← → 是 10 倍）
SEEK_STEPS = [("0.1秒", 0.1), ("0.5秒", 0.5), ("1秒", 1), ("2秒", 2), ("5秒", 5),
              ("10秒", 10), ("30秒", 30), ("1分", 60), ("5分", 300)]
# 時間尺可用的刻度間隔（秒），會依照縮放程度自動挑
TICK_STEPS = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10,
              15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]
VOLUME_MAX = 150
# 全螢幕工具列的項目：(代號, 名稱, 預設開不開)
FS_ITEMS = [("play", "播放／暫停", True), ("track", "上一部／下一部", True),
            ("seek", "快退／快進", False),
            ("timeline", "時間軸", True), ("time", "時間", True), ("speed", "速度", False),
            ("volume", "音量", True), ("sub", "字幕開關", True),
            ("shot", "截圖", False), ("bookmark", "書籤", True), ("exit", "退出全螢幕", True)]
# 字幕語言：(名稱, 語言代碼, 語言規則)
LANGS = [
    ("繁體中文", ["zh-hant", "zh-tw", "zh-hk", "zh-mo", "cht"], ["zh-Hant.*", "zh-TW", "zh-HK"]),
    ("簡體中文", ["zh-hans", "zh-cn", "zh-sg", "chs", "zh", "chi", "zho"],
     ["zh-Hans.*", "zh-CN", "zh"]),
    ("英文", ["en", "eng"], ["en.*"]),
    ("日文", ["ja", "jpn", "jp"], ["ja.*"]),
    ("韓文", ["ko", "kor"], ["ko.*"]),
]
LANG_NAMES = [n for n, _, _ in LANGS]

# 可以在設定裡開關的功能模組：(代號, 名稱, 說明)
MODULES = [
    ("bookmark", "書籤", "加書籤、書籤清單、時間軸上的 ▼"),
    ("clip", "剪輯", "[ 起點、終點 ]、匯出片段（關掉時剪輯卡只留「匯出」，匯出整部）"),
    ("screenshot", "截圖", "截圖按鈕"),
    ("subtitle", "字幕", "字幕選單、C 鍵開關、Z / X 調整字幕時間"),
    ("playlist", "清單", "收藏、播放清單（畫面右側滑出）、播完自動播下一部"),
    ("av", "聲音與畫面", "音軌、聲音延遲、畫面調整、旋轉翻轉、影音資訊"),
    ("recent", "最近開啟", "「開啟檔案 ▾」裡列出最近開過的影片"),
    ("canvas", "擴展畫布", "在影片外圍加灰色區域（給 AI 補畫面用）、遮罩影片、整個資料夾批量處理"),
]
MODULES_OFF = ("canvas",)   # 一般人用不到的功能：預設關掉，要用的人在設定裡打開

# 擴展畫布：四邊各加幾像素（上、下、左、右）、灰色值、補到幾的倍數、要不要遮罩影片
CANVAS_SIDES = [("top", "上"), ("bottom", "下"), ("left", "左"), ("right", "右")]
CANVAS_ALIGNS = [(0, "不對齊"), (8, "8 的倍數"), (16, "16 的倍數"), (32, "32 的倍數（H3）"),
                 (64, "64 的倍數")]
CANVAS_RATIOS = [("自由", None), ("16:9", (16, 9)), ("9:16", (9, 16)), ("3:2", (3, 2)),
                 ("2:3", (2, 3)), ("4:3", (4, 3)), ("3:4", (3, 4))]
# 補邊方式：灰色，或把原畫面最外圈往外延伸再模糊（模糊強度 = 原畫面短邊的幾 %）
CANVAS_FILLS = ["灰色", "邊緣延伸"]
CANVAS_BLURS = [("弱", 0.015), ("中", 0.04), ("強", 0.08)]
CANVAS_DEFAULT = {"top": 0, "bottom": 0, "left": 0, "right": 0, "gray": 128, "align": 0,
                  "mask": False, "ratio": "自由", "fill": "灰色", "blur": "中", "out_dir": ""}
CANVAS_MAX = 8192
# mp4 可以直接放進去的聲音格式（其他格式改存 mkv，聲音才能原封不動）
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "opus", "flac", "alac"}
RESUME_FILE = os.path.join(DATA_DIR, "resume.json")   # 續播：每部影片上次看到哪裡
RESUME_MAX = 300          # 最多記幾部（太舊的自動丟掉）
SUBS_FILE = os.path.join(DATA_DIR, "subs.json")       # 每部影片載入過的字幕檔
SUBS_MAX = 500            # 最多記幾部
AUTO_SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sup"}   # 影片旁邊會自動載入的字幕檔
# 字幕顏色：(名字, 顏色)
SUB_COLORS = [("白", "#FFFFFF"), ("黃", "#FFE14D"), ("淺黃", "#FFF4B0"), ("淺藍", "#A8DCFF"),
              ("淺綠", "#B8F5A8"), ("粉紅", "#FFB8D8")]
SUB_BG_MODES = ["無", "半透明方塊"]
SUB_FONT_PX = 55          # 播放核心的字幕大小（畫面高 720 時的像素），預覽照這個比例畫
SUB_MARGIN_Y = 4           # 字幕離畫面上下邊緣多遠（mpv 預設 22，字幕在最下面時離底部太遠）
VZOOM_STEP = 0.1          # Ctrl + 滾輪縮放影片：每格（mpv video-zoom，2 的次方）
VZOOM_MIN, VZOOM_MAX = -2.0, 2.0   # 最小 1/4、最大 4 倍
RESUME_MIN_LEN = 60       # 太短的影片（1 分鐘內）不記
RECENT_MAX = 10           # 最近開啟最多列幾個
# 畫面調整：旋轉（度）、翻轉、亮度 / 對比 / 飽和度（-100～100）。換影片時自動恢復
VIEW_DEFAULT = {"rot": 0, "hflip": False, "vflip": False,
                "brightness": 0, "contrast": 0, "saturation": 0}
VIEW_COLORS = [("brightness", "亮度"), ("contrast", "對比"), ("saturation", "飽和度")]
# 框選範圍的比例：(按鈕上的字, 寬 / 高)，None = 自由
CROP_RATIOS = [("自由", None), ("16:9", 16 / 9), ("1:1", 1.0), ("9:16", 9 / 16), ("4:3", 4 / 3)]
CROP_MIN = 16             # 框選最小幾個像素（影片的像素）
PREVIEW_W = 176           # 時間軸預覽圖的寬度（會乘上螢幕縮放）
PREVIEW_CACHE = 400       # 一部影片最多記幾張預覽圖（只放記憶體，不佔硬碟）
# 快捷鍵屬於哪個模組（模組關掉時，快捷鍵也一起停用）
ACTION_MODULE = {"shot": "screenshot", "crop": "screenshot", "bookmark": "bookmark",
                 "clip_a": "clip",
                 "pl_undo": "playlist", "pl_redo": "playlist", "pl_delete": "playlist",
                 "pl_all": "playlist",
                 "clip_b": "clip",
                 "sub_toggle": "subtitle", "sub_earlier": "subtitle",
                 "sub_later": "subtitle",
                 "audio_next": "av", "audio_earlier": "av", "audio_later": "av",
                 "rotate": "av", "info": "av"}

# 可以自己改的快捷鍵：(分組, [(動作, 名稱, [預設按鍵])])
# 按鍵寫法：Ctrl+Alt+Shift+鍵，鍵 = A~Z、0~9、F1~F12、Space、Left…、, . [ ] - = + 等
HOTKEYS = [
    ("播放", [("pause", "播放／暫停", ["Space"]), ("back", "往回跳", ["Left"]),
              ("fwd", "往前跳", ["Right"]), ("back_big", "往回跳 10 倍", ["Shift+Left"]),
              ("fwd_big", "往前跳 10 倍", ["Shift+Right"]),
              ("frame_back", "上一格畫面", [","]), ("frame_fwd", "下一格畫面", ["."]),
              ("vol_up", "音量加大", ["Up"]), ("vol_down", "音量減小", ["Down"]),
              ("mute", "靜音", ["M"]), ("fullscreen", "全螢幕", ["F"]),
              ("prev", "上一部", ["PageUp"]), ("next", "下一部", ["PageDown"])]),
    ("開啟", [("open", "開啟檔案", ["Ctrl+O"]),
              ("close", "關掉這部（有下一部就播下一部）", ["Alt+W"])]),
    ("剪輯、書籤、截圖", [("clip_a", "設定起點", ["["]), ("clip_b", "設定終點", ["]"]),
                     ("bookmark", "加書籤", ["B"]), ("shot", "截圖", ["S"]),
                     ("crop", "框選範圍（開 / 關）", ["V"]),
                     ("zoom_in", "時間軸放大", ["+", "="]), ("zoom_out", "時間軸縮小", ["-"]),
                     ("zoom_all", "時間軸看全部", ["0"])]),
    ("字幕", [("sub_toggle", "字幕開關", ["C"]), ("sub_earlier", "字幕提早 0.1 秒", ["Z"]),
              ("sub_later", "字幕延後 0.1 秒", ["X"]),
              ]),
    ("聲音與畫面", [("audio_next", "切換音軌", ["A"]),
               ("audio_earlier", "聲音提早 0.1 秒", ["Shift+Z"]),
               ("audio_later", "聲音延後 0.1 秒", ["Shift+X"]),
               ("rotate", "畫面右轉 90°", ["R"]), ("info", "影音資訊（開／關）", ["I"]),
               ("vzoom_in", "影片放大（也可以 Ctrl + 滾輪）", ["Ctrl+="]),
               ("vzoom_out", "影片縮小（也可以 Ctrl + 滾輪）", ["Ctrl+-"]),
               ("vzoom_reset", "影片回到原本大小", ["Ctrl+0"])]),
    ("播放清單（面板打開時）", [("pl_undo", "上一步", ["Ctrl+Z"]), ("pl_redo", "下一步", ["Ctrl+Y"]),
                       ("pl_delete", "移除選取的", ["Delete"]), ("pl_all", "全選", ["Ctrl+A"])]),
    ("其他", [("help", "使用說明", ["F1"])]),
]
HOTKEY_DEFAULTS = {a: list(k) for _, rows in HOTKEYS for a, _, k in rows}
HOTKEY_NAMES = {a: n for _, rows in HOTKEYS for a, n, _ in rows}
_KEY_TK = {"Space": "space", "PageUp": "Prior", "PageDown": "Next", "Enter": "Return",
           "Backspace": "BackSpace", "Tab": "Tab", "Delete": "Delete", "Insert": "Insert",
           "Home": "Home", "End": "End", "Left": "Left", "Right": "Right", "Up": "Up",
           "Down": "Down", ",": "comma", ".": "period", "[": "bracketleft",
           "]": "bracketright", "-": "minus", "=": "equal", "+": "plus", "/": "slash",
           ";": "semicolon", "'": "apostrophe", "`": "grave", "\\": "backslash"}
_KEY_FROM_TK = {v: k for k, v in _KEY_TK.items()}
_KEY_FROM_TK.update(KP_Add="+", KP_Subtract="-", KP_Enter="Enter", Escape="Esc")
_KEY_MPV = {"Space": "SPACE", "PageUp": "PGUP", "PageDown": "PGDWN", "Enter": "ENTER",
            "Backspace": "BS", "Tab": "TAB", "Delete": "DEL", "Insert": "INS",
            "Home": "HOME", "End": "END", "Left": "LEFT", "Right": "RIGHT", "Up": "UP",
            "Down": "DOWN"}
_KEY_SHOW = {"Space": "空白鍵", "Left": "←", "Right": "→", "Up": "↑", "Down": "↓"}
_TK_MODS = {"Ctrl": "Control-", "Alt": "Alt-", "Shift": "Shift-"}


def split_combo(combo):
    """'Ctrl+Shift+O' → (['Ctrl', 'Shift'], 'O')；'+' 這個鍵本身也可以"""
    if combo == "+" or combo.endswith("++"):
        rest, key = combo[:-1], "+"
    else:
        rest, _, key = combo.rpartition("+")
    return [m for m in rest.split("+") if m], key


def combo_ok(key):
    return (key in _KEY_TK or key in _KEY_MPV or (len(key) == 1 and key.isalnum()) or
            re.fullmatch(r"F([1-9]|1[0-2])", key) is not None)


def combo_label(combo):
    """顯示用：'Ctrl+O' → 'Ctrl + O'，'Left' → '←'"""
    mods, key = split_combo(combo)
    return " + ".join(mods + [_KEY_SHOW.get(key, key)])


def combo_tk(combo):
    """快捷鍵 → tkinter 的事件寫法（第一個是本來的，後面是大寫鎖定時用的）"""
    mods, key = split_combo(combo)
    pre = "".join(_TK_MODS[m] for m in ("Ctrl", "Alt", "Shift") if m in mods)
    if len(key) == 1 and key.isalpha():
        if "Shift" in mods:
            return [f"<{pre}Key-{key.upper()}>"]
        return [f"<{pre}Key-{key.lower()}>", f"<{pre}Key-{key.upper()}>"]
    return [f"<{pre}Key-{_KEY_TK.get(key, key)}>"]


def combo_mpv(combo):
    """快捷鍵 → mpv 的按鍵寫法（滑鼠點在影片上時，按鍵會送到 mpv）"""
    mods, key = split_combo(combo)
    if len(key) == 1 and key.isalpha():
        shift = "Shift" in mods
        mods = [m for m in mods if m != "Shift"]
        pre = "".join(m + "+" for m in ("Ctrl", "Alt") if m in mods)
        return [pre + key.upper()] if shift else [pre + key.lower(), pre + key.upper()]
    pre = "".join(m + "+" for m in ("Shift", "Ctrl", "Alt") if m in mods)
    return [pre + _KEY_MPV.get(key, key)]


def ctrl_down():
    """Ctrl 現在有沒有按著（滑鼠在影片上時播放核心看不到 Ctrl，直接問 Windows）"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
    except Exception:
        return False


def combo_from_event(e):
    """設定快捷鍵時按下的鍵 → 'Ctrl+O'；只按了 Ctrl / Shift 這種就回傳 None"""
    ks = e.keysym
    if ks.split("_")[0] in ("Shift", "Control", "Alt", "Caps", "Win", "Meta", "Super",
                            "Num", "App"):
        return None
    if len(ks) == 1 and ks.isalnum():
        key = ks.upper()
    elif re.fullmatch(r"F([1-9]|1[0-2])", ks):
        key = ks
    else:
        key = _KEY_FROM_TK.get(ks)
        if key is None:
            return ""          # 不支援的鍵
    st = e.state
    mods = []
    if st & 0x4:
        mods.append("Ctrl")
    if st & 0x20000:
        mods.append("Alt")
    # Shift 只算在字母和特殊鍵上（標點符號本身就要按 Shift，例如 +）
    if st & 0x1 and (key.isalpha() and len(key) == 1 or key in _KEY_MPV or key.startswith("F")
                     and len(key) > 1):
        mods.append("Shift")
    return "+".join(mods + [key])


DEFAULT_SETTINGS = {
    "screenshot_dir": "",        # 空白 = 每次都問我
    "screenshot_format": "png",  # png / jpg
    "jpg_quality": 90,
    "screenshot_subs": False,    # 截圖要不要包含字幕
    "export_dir": "",            # 空白 = 每次都問我
    "convert_dir": "",
    "last_open_dir": "",         # 上次開檔案的資料夾
    "last_sub_dir": "",          # 上次載入字幕檔的資料夾
    "modules": {m[0]: m[0] not in MODULES_OFF for m in MODULES},
    "volume": 80,
    "always_on_top": False,      # 視窗永遠在最上層（不會被其他程式、資料夾蓋住）
    "pl_clear_on_close": True,   # 關掉程式時清空播放清單
    "pl_edge": True,             # 滑鼠移到畫面右邊時，自動滑出播放清單
    "resume": True,              # 續播：開影片時從上次看到的地方接著播
    "timeline_preview": True,    # 滑鼠移到時間軸上時顯示那個時間的小圖
    "mark_bubble": True,         # 時間軸的 ▼ 旁邊顯示書籤備註的小氣泡
    "mark_bubble_chars": 8,      # 氣泡最多顯示幾個字（超過接「…」）
    "recent": [],                # 最近開啟：[{"path": 路徑, "title": 名稱}]，新的在前面
    "hotkeys": {},               # 自己改過的快捷鍵 {動作: [按鍵]}（沒改的用預設）
    "first_run_done": False,     # 第一次開啟時檢查配件
    "addons_off": [],            # 停用的外掛（重新開啟程式後生效）
    "update_auto_check": True,   # 每天自動檢查新版
    "update_last_check": 0,
    "seek_step": "5秒",
    "fs_bar": {k: v for k, _, v in FS_ITEMS},   # 全螢幕工具列顯示哪些
    "sub_langs": list(LANG_NAMES),  # 字幕優先語言（依序：繁中、簡中、英文、日文、韓文）
    "sub_scale": 100,            # 字幕大小 %
    "sub_pos": 100,              # 字幕位置（100 = 畫面最下面、0 = 最上面）
    "sub_bg": False,             # 字幕背景：半透明方塊
    "sub_bg_alpha": 50,          # 背景深淺 %（0 = 透明、100 = 全黑）
    "sub_font": "",              # 字幕字型（空白 = 播放核心預設）
    "sub_bold": False,           # 字幕粗體
    "sub_color": "白",           # 字幕顏色（SUB_COLORS 的名字）
    "sub_border": 3,             # 字幕外框粗細（0~10）
    "sub_ass_force": False,      # 字幕外觀也套用到 ASS 字幕（預設只套純文字字幕）
    "video_margin": 0,           # 影片下方留空 %（字幕放在空出來的黑邊，不壓在影片上）
    "theme": "原始風格",          # 主題色（"自訂" = 用 custom_theme 的五個顏色）
    "custom_theme": {},          # 自訂主題：bg 背景、card 卡片、ac 主色、pt 點綴色、tx 文字
    "ui_font": "",               # 介面字型（空白 = 預設的微軟正黑體）
    "ui_size": "中",             # 字大小：小 / 中 / 大
    "canvas": dict(CANVAS_DEFAULT),  # 擴展畫布：所有影片共用的數值
    "canvas_files": {},          # 擴展畫布：個別影片自己的數值 {路徑: {上下左右}}
}


# ---------- 主題色 ----------
FONT = "Microsoft JhengHei UI"
MONO = "Consolas"
# bg 背景、card 卡片、bd 外框、ac 主色、acs 主色淡底、pt 點綴色、pts 點綴淡底、ptt 點綴文字、
# tx 文字、mu 次要文字、so 一般按鈕底色
THEMES = {
    # 原始風格：白底（淡灰背景、純白卡片），亮橘色進度、藍色片段框
    "原始風格": dict(bg="#eef0f2", card="#ffffff", bd="#dcdfe3", ac="#ff7a00", acs="#ffe7cf",
                 pt="#1e88e5", pts="#d6e8fb", ptt="#0d4f8c", tx="#1f2328", mu="#6b7078",
                 so="#f0f2f4", clip="#1e88e5", clip_bg="#d6e8fb"),
    "豆沙玫瑰": dict(bg="#faf6f3", card="#fffdfb", bd="#ece2dc", ac="#b5676b", acs="#f4e1e1",
                 pt="#9cc6df", pts="#e3eff6", ptt="#2f5f7c", tx="#3a3230", mu="#8f8480",
                 so="#f3ebe6"),
    "杏桃奶茶": dict(bg="#faf7f1", card="#fffdf9", bd="#ebe2d4", ac="#c98a52", acs="#f6e6d4",
                 pt="#8d9763", pts="#e9ecdc", ptt="#4f5630", tx="#3a342b", mu="#8f8676",
                 so="#f3ece1"),
    "米白橄欖": dict(bg="#f9f7f1", card="#fefdf9", bd="#e8e3d7", ac="#7d8752", acs="#e6efd9",
                 pt="#9cc6df", pts="#e3eff6", ptt="#2f5f7c", tx="#3a382f", mu="#8d887a",
                 so="#f0ece2"),
    "淡天藍": dict(bg="#f8f7f2", card="#fefefb", bd="#e3e5e2", ac="#5e9cc4", acs="#e1eef6",
                pt="#8d9763", pts="#e9ecdc", ptt="#4f5630", tx="#33363a", mu="#858a8c",
                so="#ebefef"),
    "霧靛石板": dict(bg="#f7f6f2", card="#fefefc", bd="#e2e2e2", ac="#5a6b9a", acs="#e2e6f2",
                 pt="#c9a86a", pts="#f3ead8", ptt="#6b4f1d", tx="#2f3138", mu="#83858d",
                 so="#ecedef"),
    "薰衣草": dict(bg="#f9f7f4", card="#fffefc", bd="#e7e2e6", ac="#8a76ad", acs="#ebe5f3",
                pt="#8d9763", pts="#e9ecdc", ptt="#4f5630", tx="#35313a", mu="#8a8490",
                so="#f0ecef"),
    # 深色風格：晚上看影片不刺眼
    "深色風格": dict(bg="#18191c", card="#26282d", bd="#60646e", ac="#e0a15c", acs="#433524",
                 pt="#6fa8dc", pts="#25313d", ptt="#a9cdef", tx="#e6e4e0", mu="#9a968e",
                 so="#4a4e58", dark=True),
}
DEFAULT_THEME = "原始風格"
OLD_THEMES = {"深橄欖": "米白橄欖"}    # 拿掉的主題 → 換成哪一個
CUSTOM_THEME = "自訂"
# 自訂主題只挑這五個顏色，其他自動算
CUSTOM_KEYS = [("bg", "背景", "整個視窗的底色"), ("card", "卡片", "按鈕、時間軸所在的卡片"),
               ("ac", "主色", "播放鍵、進度、選到的項目"), ("pt", "點綴色", "緩衝、小標籤"),
               ("tx", "文字", "一般文字")]
T = {}   # 目前的主題色（換主題時整個換掉，畫面元件會重新上色）

C_STAR = "#e5484d"          # 我的書籤（紅色倒三角形，不跟著主題換）
C_STAR_LINE = "#b42318"
# 書籤可以換的顏色（存在書籤的 "color"，沒有就是紅）；不放藍色，免得跟影片章節搞混
MARK_COLORS = [("紅", C_STAR), ("橘", "#f76b15"), ("黃", "#e0a800"), ("綠", "#30a46c"),
               ("青", "#12a594"), ("紫", "#8e4ec6"), ("粉紅", "#d6409f"), ("灰", "#8b8d98")]
MARK_COLOR_HEX = dict(MARK_COLORS)


def mark_color(m):
    """這個書籤的主色"""
    return MARK_COLOR_HEX.get(m.get("color") if isinstance(m, dict) else None, C_STAR)


def _mix(a, b, t):
    """把顏色 a 往顏色 b 混 t（0~1）"""
    a, b = a.lstrip("#"), b.lstrip("#")
    ca = [int(a[i:i + 2], 16) for i in (0, 2, 4)]
    cb = [int(b[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def is_hex(c):
    return isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) is not None


def valid_custom(c):
    """自訂主題的五個顏色都有、格式也對"""
    return isinstance(c, dict) and all(is_hex(c.get(k)) for k, _, _ in CUSTOM_KEYS)


def luminance(c):
    """顏色的亮度（0 黑 ~ 1 白，照 WCAG 的算法）"""
    c = c.lstrip("#")
    out = []
    for i in (0, 2, 4):
        v = int(c[i:i + 2], 16) / 255
        out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def contrast(a, b):
    """兩個顏色的對比（1 ~ 21，文字至少要 4.5 才好讀）"""
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def derive_theme(c):
    """自訂主題：從五個顏色算出整組主題色（深色、淺色自動判斷）"""
    bg, card, ac, pt, tx = (c[k].lower() for k in ("bg", "card", "ac", "pt", "tx"))
    dark = luminance(bg) < 0.25
    return dict(bg=bg, card=card, ac=ac, pt=pt, tx=tx,
                bd=_mix(card, tx, 0.14 if dark else 0.11),
                acs=_mix(ac, card, 0.72 if dark else 0.8),
                pts=_mix(pt, card, 0.72 if dark else 0.78),
                ptt=_mix(pt, "#ffffff" if dark else tx, 0.45),
                mu=_mix(tx, bg, 0.42),
                so=_mix(card, tx, 0.08 if dark else 0.055),
                dark=dark)


def theme_problems(c):
    """自訂主題看起來會有問題的地方（文字太淡、按鈕字看不清楚…）"""
    out = []
    if contrast(c["tx"], c["card"]) < 4.5:
        out.append("文字和卡片顏色太接近，字會看不清楚")
    if contrast(c["tx"], c["bg"]) < 3:
        out.append("文字和背景顏色太接近")
    if contrast("#ffffff", c["ac"]) < 2.5:
        out.append("主色太淺，主色按鈕上的白字會看不清楚")
    if contrast(c["ac"], c["card"]) < 1.6:
        out.append("主色和卡片太接近，進度條、選到的項目不明顯")
    return out


def set_theme(name, custom=None):
    """換主題：更新 T 和時間軸用的顏色（name 是「自訂」時用 custom 的五個顏色）"""
    global C_PANEL, C_PANEL_LINE, C_TRACK, C_BUFFER, C_PLAYED, C_CLIP, C_CLIP_BG
    global C_SITE, C_SITE_LINE, C_SB, C_SB_THUMB, C_RULER, C_RULER_TEXT, C_HEAD
    if name == CUSTOM_THEME and valid_custom(custom):
        base = derive_theme(custom)
    else:
        name = name if name in THEMES else DEFAULT_THEME
        base = THEMES[name]
    T.clear()
    T.update(base)
    T["name"] = name
    T["ac_h"] = _mix(base["ac"], "#ffffff" if base.get("dark") else "#000000", 0.15)
    T["so_h"] = _mix(base["so"], base["tx"], 0.08)
    T["danger"] = "#ff6b61" if base.get("dark") else "#b5403a"
    C_PANEL = _mix(base["card"], base["so"], 0.6)
    C_PANEL_LINE = base["bd"]
    C_TRACK = _mix(base["so"], base["tx"], 0.07)
    C_BUFFER = _mix(base["pt"], base["card"], 0.25)
    C_PLAYED = base["ac"]
    C_CLIP = base.get("clip", base["ac"])          # 片段框（原始風格是藍色）
    C_CLIP_BG = base.get("clip_bg", base["acs"])
    C_SITE = base["pt"]
    C_SITE_LINE = _mix(base["pt"], base["tx"], 0.35)
    C_SB = base["so"]
    C_SB_THUMB = _mix(base["so"], base["tx"], 0.22)
    C_RULER = _mix(base["mu"], base["card"], 0.3)
    C_RULER_TEXT = base["mu"]
    C_HEAD = base["tx"]


set_theme(DEFAULT_THEME)

FONTS = {}
DEFAULT_FONT = FONT
FONT_SIZES = [("小", 0.9), ("中", 1.0), ("大", 1.15)]
# 共用字型：(種類, 大小, 粗細)。種類 0 = 介面字型、1 = 等寬字（時間數字）、2 = 符號（播放鍵的圖示）。
# 等寬字和符號不跟著換字型，只跟著換大小
FONT_SPEC = dict(ui=(0, 13, "normal"), b=(0, 13, "bold"), small=(0, 12, "normal"),
                 tiny=(0, 11, "normal"), head=(0, 12, "bold"), sec=(0, 14, "bold"),
                 title=(0, 18, "bold"), big=(0, 20, "bold"), mono=(1, 13, "normal"),
                 mono_b=(1, 13, "bold"), mono_s=(1, 12, "normal"), clock=(1, 24, "bold"),
                 play=(2, 20, "normal"), seek=(2, 16, "normal"), track=(2, 13, "normal"))
# ⏮ ⏪ ⏸ ⏩ ⏭ 用一般字型時，Windows 會拿彩色表情符號的字型來畫（箭頭外面多一個方框），
# 指定用「Segoe UI Symbol」就是乾淨的箭頭
ICON_FONT = "Segoe UI Symbol"


def font_family(kind):
    return (FONT, MONO, ICON_FONT)[kind]
# tk 原生元件（選單、清單、狀態列）用的字型：大小是點數
TK_FONT_SPEC = dict(tk9=9, tk10=10)


def make_fonts():
    """建立共用字型（要在建立主視窗之後）"""
    global ICON_FONT
    if ICON_FONT not in tkfont.families():
        ICON_FONT = FONT
    for name, (kind, size, weight) in FONT_SPEC.items():
        FONTS[name] = ctk.CTkFont(font_family(kind), size, weight)
    for name, size in TK_FONT_SPEC.items():
        FONTS[name] = tkfont.Font(family=FONT, size=size)


def apply_fonts(family="", size="中"):
    """換介面字型、字大小：已經建好的元件會自己跟著換"""
    global FONT
    if family and family not in tkfont.families():
        family = ""                # 字型被移除了：用預設
    FONT = family or DEFAULT_FONT
    scale = dict(FONT_SIZES).get(size, 1.0)
    if not FONTS:
        return
    for name, (kind, base, weight) in FONT_SPEC.items():
        FONTS[name].configure(family=font_family(kind), size=round(base * scale))
    for name, base in TK_FONT_SPEC.items():
        FONTS[name].configure(family=FONT, size=round(base * scale))
    refit_options()


_CJK_FONTS = None


def cjk_fonts():
    """電腦裡有中文字的字型（直書用的 @ 開頭的不算）"""
    global _CJK_FONTS
    if _CJK_FONTS is not None:
        return _CJK_FONTS
    found = set()
    try:
        import ctypes
        from ctypes import wintypes

        class LOGFONTW(ctypes.Structure):
            _fields_ = [("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG),
                        ("lfEscapement", wintypes.LONG), ("lfOrientation", wintypes.LONG),
                        ("lfWeight", wintypes.LONG), ("lfItalic", wintypes.BYTE),
                        ("lfUnderline", wintypes.BYTE), ("lfStrikeOut", wintypes.BYTE),
                        ("lfCharSet", wintypes.BYTE), ("lfOutPrecision", wintypes.BYTE),
                        ("lfClipPrecision", wintypes.BYTE), ("lfQuality", wintypes.BYTE),
                        ("lfPitchAndFamily", wintypes.BYTE), ("lfFaceName", wintypes.WCHAR * 32)]
        proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.POINTER(LOGFONTW), ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.LPARAM)

        def cb(lf, _tm, _type, _lp):
            name = lf.contents.lfFaceName
            if name and not name.startswith("@"):
                found.add(name)
            return 1
        cb_ptr = proc(cb)
        gdi, user = ctypes.windll.gdi32, ctypes.windll.user32
        user.GetDC.restype = ctypes.c_void_p
        gdi.EnumFontFamiliesExW.argtypes = [ctypes.c_void_p, ctypes.POINTER(LOGFONTW), proc,
                                            wintypes.LPARAM, wintypes.DWORD]
        user.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.CreateFontW.restype = ctypes.c_void_p
        gdi.SelectObject.restype = ctypes.c_void_p
        gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi.GetGlyphIndicesW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int,
                                         ctypes.POINTER(wintypes.WORD), wintypes.DWORD]
        hdc = user.GetDC(None)
        try:
            for charset in (136, 134):     # 繁體中文（Big5）、簡體中文（GB2312）
                lf = LOGFONTW()
                lf.lfCharSet = charset
                gdi.EnumFontFamiliesExW(hdc, ctypes.byref(lf), cb_ptr, 0, 0)
            # Windows 會把「借別的字型顯示中文」的字型也算進來：真的去查字型裡有沒有這些字
            sample = "播放器開啟檔案影片設定"
            ok = set()
            for name in found:
                hf = gdi.CreateFontW(-16, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, name)
                if not hf:
                    continue
                old = gdi.SelectObject(hdc, hf)
                buf = (wintypes.WORD * len(sample))()
                n = gdi.GetGlyphIndicesW(hdc, sample, len(sample), buf, 1)
                gdi.SelectObject(hdc, old)
                gdi.DeleteObject(hf)
                if n == len(sample) and all(g != 0xFFFF for g in buf):
                    ok.add(name)
            found = ok
        finally:
            user.ReleaseDC(None, hdc)
    except Exception:
        found = set()
    have = set(tkfont.families())
    skip = {"System", "Terminal", "Fixedsys"}     # 舊式點陣字，不能縮放
    _CJK_FONTS = sorted(n for n in found if n in have and n not in skip)
    return _CJK_FONTS


def style(kind):
    """每種元件在目前主題下的顏色"""
    s = {
        "btn": dict(fg_color=T["so"], hover_color=T["so_h"], text_color=T["tx"],
                    text_color_disabled=_mix(T["mu"], T["so"], 0.35)),
        "btn_primary": dict(fg_color=T["ac"], hover_color=T["ac_h"], text_color="#ffffff",
                            text_color_disabled=_mix("#ffffff", T["ac"], 0.45)),
        "btn_ghost": dict(fg_color=T["card"], hover_color=T["so"], text_color=T["mu"],
                          text_color_disabled=_mix(T["mu"], T["card"], 0.5)),
        "card": dict(fg_color=T["card"], border_color=T["bd"]),
        "in_card": dict(fg_color=T["card"]),
        "in_bg": dict(fg_color=T["bg"]),
        "label": dict(text_color=T["tx"]),
        "muted": dict(text_color=T["mu"]),
        "accent": dict(text_color=T["ac"]),
        "option": dict(fg_color=T["so"], button_color=T["so_h"], button_hover_color=T["bd"],
                       text_color=T["tx"], text_color_disabled=_mix(T["mu"], T["so"], 0.35),
                       dropdown_fg_color=T["card"], dropdown_hover_color=T["acs"],
                       dropdown_text_color=T["tx"]),
        "slider": dict(button_color=T["ac"], button_hover_color=T["ac_h"],
                       progress_color=T["ac"], fg_color=T["so_h"]),
        # 開關的圓鈕比軌道大一圈，用深色才看得出來（白色會跟米白卡片融在一起）
        "switch": dict(progress_color=_mix(T["ac"], "#ffffff", 0.25),
                       button_color=_mix(T["tx"], "#ffffff", 0.2), button_hover_color=T["tx"],
                       fg_color=_mix(T["bd"], T["tx"], 0.1), text_color=T["tx"],
                       border_width=3, border_color="transparent"),
        "progress": dict(progress_color=T["ac"], fg_color=T["so"]),
        "check": dict(fg_color=T["ac"], hover_color=T["ac_h"], border_color=T["mu"],
                      text_color=T["tx"], checkmark_color="#ffffff",
                      text_color_disabled=_mix(T["mu"], T["card"], 0.3)),
        "radio": dict(fg_color=T["ac"], hover_color=T["ac_h"], border_color=T["mu"],
                      text_color=T["tx"], text_color_disabled=_mix(T["mu"], T["card"], 0.3)),
        "entry": dict(fg_color=T["card"], border_color=T["bd"], text_color=T["tx"],
                      placeholder_text_color=_mix(T["mu"], T["card"], 0.3)),
        "chip": dict(fg_color=T["so"], text_color=T["tx"]),
        "btn_chip": dict(fg_color=T["acs"], hover_color=_mix(T["acs"], T["ac"], 0.25),
                         text_color=T["ac_h"]),
        "tkdivider": dict(bg=T["bd"]),
        "chip_ac": dict(fg_color=T["acs"], text_color=T["ac_h"]),
        "chip_pt": dict(fg_color=T["pts"], text_color=T["ptt"]),
        "path": dict(fg_color=T["so"], text_color=T["tx"]),
        "textbox": dict(fg_color=T["card"], border_color=T["bd"], text_color=T["tx"]),
        "scroll": dict(fg_color=T["bg"], scrollbar_button_color=T["bd"],
                       scrollbar_button_hover_color=T["mu"]),
        "tkbg": dict(bg=T["bg"]),
        "tkcard": dict(bg=T["card"]),
        "tkstatus": dict(bg=T["bg"], fg=T["mu"]),
    }
    return s[kind]


def styled(widget, kind, on="card"):
    """套用顏色；CTk 元件的「圓角外面」要跟底下的顏色一樣（on = 放在卡片上或背景上）"""
    opts = dict(style(kind))
    if not kind.startswith("tk"):
        opts["bg_color"] = T[on]
    widget.configure(**opts)
    return widget


def titlebar_theme(win):
    """深色主題時，Windows 的視窗標題列也改成深色（淺色主題改回淺色）"""
    if os.name != "nt":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = int(win.wm_frame(), 16)
        val = ctypes.c_int(1 if T.get("dark") else 0)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE（Windows 10 2004 以後）
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), 4)
    except Exception:
        pass


# ---------- 高解析度螢幕 ----------
def enable_dpi_awareness():
    """告訴 Windows「程式自己處理縮放」，文字才不會被放大到模糊"""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------- 中文輸入法打不出符號的問題 ----------
# 中文輸入法送字給 tkinter 時，送的是「字元的編號」，tkinter 卻把它當成「按了哪顆鍵」：
# 「.」(46) 變成 Delete 鍵、「(」(40) 變成 ↓、「)」(41) 變成 Select……結果字打不出來，
# 小數點還會刪掉字。真的按 Delete、方向鍵時不會帶著字，所以只要「功能鍵 + 帶著看得見的字」
# 就當成打字。
IME_KEYSYMS = {"Delete", "Down", "Up", "Left", "Right", "Home", "End", "Prior", "Next",
               "Select", "Print", "Execute", "Insert", "Help", "Cancel", "Clear", "Pause",
               "Escape", "BackSpace", "Tab", "Return", "space"}


def _ime_key(e):
    ch = e.char
    if e.keysym not in IME_KEYSYMS or len(ch) != 1 or not ch.isprintable() or ch == " ":
        return None
    w = e.widget
    try:
        if w.selection_present():
            w.delete("sel.first", "sel.last")
        w.insert("insert", ch)
        w.xview("insert")
    except (tk.TclError, AttributeError):
        return None
    return "break"


def install_ime_fix(root):
    """每個輸入框第一次拿到焦點時，在最前面加上「ImeText」處理（對話框裡的也算）"""
    root.bind_class("ImeText", "<KeyPress>", _ime_key)

    def focus(e):
        w = e.widget
        if isinstance(w, tk.Entry):
            tags = w.bindtags()
            if "ImeText" not in tags:
                w.bindtags(("ImeText",) + tags)
    root.bind_all("<FocusIn>", focus, add="+")


# ---------- 小工具 ----------
def fmt_time(sec, for_file=False):
    """秒數 → 00:01:23.456（for_file=True 時用 00-01-23-456，可當檔名）"""
    if sec is None or sec < 0:
        sec = 0
    ms_total = int(round(sec * 1000))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    if for_file:
        return f"{h:02d}-{m:02d}-{s:02d}-{ms:03d}"
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def ruler_label(t, step, duration):
    """時間尺上的文字：刻度越細，小數點越多位（最細到毫秒）"""
    dec = 0 if step >= 1 else 1 if step >= 0.1 else 2 if step >= 0.01 else 3
    ms = int(round(t * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    sec = f"{rem / 1000:0{3 + dec if dec else 2}.{dec}f}"
    if duration >= 3600:
        return f"{h}:{m:02d}:{sec}"
    return f"{m}:{sec}"


def parse_time(text):
    """時間文字 → 秒數；看不懂就回傳 None。用點（或冒號）隔開，從後面往前補：
    最後一段剛好 3 位數就是毫秒，其他都是時、分、秒。
    25 → 25 秒、12.500 → 12 秒 500 毫秒、12.5 → 12 分 5 秒、18.30.125 → 18 分 30 秒 125 毫秒、
    1.18.30 → 1 時 18 分 30 秒、1.18.30.125 → 1 時 18 分 30 秒 125 毫秒"""
    # 全形數字、全形點（中文輸入法打的）先變成一般的
    text = unicodedata.normalize("NFKC", text or "").strip()
    for a in "：:．,，。、":
        text = text.replace(a, ".")
    parts = [p.strip() for p in text.split(".")] if text else []
    if not parts or any(not p.isdigit() for p in parts):
        return None
    ms = 0.0
    if len(parts) > 1 and len(parts[-1]) == 3:
        ms = int(parts.pop()) / 1000
    if len(parts) > 3:
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total + ms


def is_stream(text):
    """這個項目是不是由外掛處理（不是電腦裡的檔案）"""
    return False


def media_key(path):
    """書籤用的「影片身分證」：本機檔案用完整路徑"""
    if not is_stream(path):
        return os.path.abspath(path)
    return path.strip()


def find_moved_key(data, path):
    """影片搬了位置：在 data（書籤這類「影片身分證 → 紀錄」）裡找檔名一樣、
    原本的位置已經沒有檔案的舊紀錄。找到回傳舊的身分證，沒有回傳 None。
    同名的有好幾筆時，挑紀錄最多的那一筆。"""
    name = os.path.normcase(os.path.basename(path))
    me = os.path.normcase(os.path.abspath(path))
    best, best_n = None, 0
    for key, val in data.items():
        if not val or is_stream(key) or not os.path.isabs(key):
            continue        # 沒有紀錄的不算
        if os.path.normcase(os.path.basename(key)) != name:
            continue
        if os.path.normcase(key) == me or os.path.exists(key):
            continue        # 原本的檔案還在（是複製不是搬家），不要搶它的
        n = len(val) if isinstance(val, (list, dict)) else 1
        if n > best_n:
            best, best_n = key, n
    return best


def safe_filename(text, limit=80):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", text or "").strip(" .")
    return text[:limit] or "video"


NAME_MAX = 255    # Windows：一個檔名最多幾個字（表情符號算 2 個字）


def name_len(text):
    """檔名的字數，照 Windows 的算法"""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def fit_name(stem, tail, limit=240):
    """檔名 = 原檔名 + 後面加的字（時間、副檔名…）；太長時只縮短原檔名那段。
    預設留一點空位給 (2) 和跟著影片走的字幕檔"""
    if name_len(stem + tail) <= limit:
        return stem + tail
    while stem and name_len(stem + "…" + tail) > limit:
        stem = stem[:-1]
    return stem.rstrip(" .") + "…" + tail


def unique_path(path):
    """檔名重複就自動加上 (2)、(3)…"""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{base} ({n}){ext}"):
        n += 1
    return f"{base} ({n}){ext}"


def find_ffmpeg():
    return find_tool("ffmpeg")


def encode_args(ext):
    """依照輸出副檔名決定編碼參數（都選偏快的設定，舊電腦也跑得動）"""
    ext = ext.lower()
    if ext in (".mp4", ".mov", ".m4v"):
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
    if ext == ".mkv":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-c:a", "aac", "-b:a", "160k"]
    if ext == ".webm":
        return ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "33", "-row-mt", "1",
                "-deadline", "realtime", "-c:a", "libopus"]
    if ext == ".mp3":
        return ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
    if ext == ".m4a":
        return ["-vn", "-c:a", "aac", "-b:a", "192k"]
    if ext == ".wav":
        return ["-vn", "-c:a", "pcm_s16le"]
    return []


def scale_filter(short_side, portrait, even=True):
    """把影片的「短邊」縮成指定像素，另一邊自動等比例。
    even=True 時用 -2（保持偶數，影片編碼器需要）；GIF 用 -1 就好"""
    auto = "-2" if even else "-1"
    return f"scale={short_side}:{auto}" if portrait else f"scale={auto}:{short_side}"


def scale_args(short_side, portrait):
    return ["-vf", scale_filter(short_side, portrait)] if short_side else []


class JobRetry(Exception):
    """背景工作做完後發現結果不對、要重做：msg 顯示在狀態列，then() 在主畫面重新開始"""

    def __init__(self, msg, then=None):
        super().__init__(msg)
        self.msg = msg
        self.then = then


def add_filters(pre, args):
    """把濾鏡 pre（例如旋轉、裁切）加在 args（["-vf", …] 或 []）的最前面"""
    if not pre:
        return list(args)
    args = list(args)
    if "-vf" in args:
        i = args.index("-vf") + 1
        args[i] = ",".join(pre) + "," + args[i]
        return args
    return ["-vf", ",".join(pre)] + args


def gif_args(short_side, portrait, fps):
    """高品質 GIF：先產生專屬調色盤再套用，顏色比較不會花"""
    scale = ""
    if short_side:
        scale = "," + scale_filter(short_side, portrait, even=False) + ":flags=lanczos"
    vf = (f"fps={fps}{scale},split[a][b];[a]palettegen=stats_mode=diff[p];"
          f"[b][p]paletteuse=dither=bayer:bayer_scale=5")
    return ["-vf", vf, "-loop", "0"]


def gif_time_args(pre, out_opts):
    """GIF：把「只做幾秒」(-t) 從輸出移到輸入。
    寫在輸出時，FFmpeg 9 不會告訴調色盤「影片結束了」，會把整部剩下的都讀完才做（很慢又吃記憶體）"""
    if "-t" in out_opts:
        i = out_opts.index("-t")
        pre = pre + out_opts[i:i + 2]
        out_opts = out_opts[:i] + out_opts[i + 2:]
    return pre, out_opts


def lang_group(lang, title=""):
    """字幕語言 → 「繁體中文」「英文」…（認不出來回傳 None）"""
    t = (title or "").lower()
    if any(k in t for k in ("繁", "正體", "traditional", "cht")):
        return "繁體中文"
    if any(k in t for k in ("简", "簡體", "简体", "simplified", "chs")):
        return "簡體中文"
    lang = (lang or "").lower().replace("_", "-")
    for name, codes, _ in LANGS:
        for c in codes:
            if lang == c or lang.startswith(c + "-"):
                return name
    return None


def ffmpeg_progress(total, label, tail=None):
    """回傳一個「讀 FFmpeg 進度」的小函式：回傳 (百分比, 說明) 或 None。
    tail：讀完之後還要收尾（例如 GIF 先看完整段才畫）→ 到 100% 時改回傳 (None, tail)"""
    def parse(line):
        if line.startswith("out_time_us=") and total > 0:
            try:
                pct = int(line.split("=")[1]) / 1_000_000 / total * 100
            except ValueError:
                return None
            if tail and pct >= 99.5:
                return None, tail
            return pct, label
        return None
    return parse


def fmt_left(sec):
    """剩餘秒數 → 「45 秒」「1 分 20 秒」「1 小時 5 分」"""
    sec = max(1, int(round(sec)))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分 {sec % 60} 秒"
    return f"{sec // 3600} 小時 {sec % 3600 // 60} 分"


def eta_left(start, pct):
    """從 start（time.time()）做到 pct% → 估計還要多久（文字）；剛開始還不準時回傳 None"""
    elapsed = time.time() - start
    if pct is None or pct < 1 or pct >= 100 or elapsed < 3:
        return None
    return fmt_left(elapsed * (100 - pct) / pct)


def gif_progress_args(maps, out_opts):
    """GIF 要看完整段才開始畫，FFmpeg 的進度一直是 0。
    改成 filter_complex，多分一條給「不存檔的空輸出」：它讀到第幾秒就回報第幾秒。
    回傳 (maps, out_opts, 接在輸出檔後面的參數)"""
    if "-vf" not in out_opts:
        return maps, out_opts, []
    out_opts = list(out_opts)
    i = out_opts.index("-vf")
    vf = out_opts[i + 1]
    if "split[a][b]" not in vf:
        return maps, out_opts, []
    del out_opts[i:i + 2]
    fc = "[0:v:0]" + vf.replace("split[a][b]", "split=3[a][b][c]") + "[g]"
    return ["-filter_complex", fc, "-map", "[g]"], out_opts, ["-map", "[c]", "-f", "null", "-"]


# ---------- 錯誤訊息翻成白話 ----------
ERROR_RULES = [
    (r"檔名太長|File name too long|WinError 206", False,
     "檔名或資料夾路徑太長，Windows 不能存檔。\n請把檔名改短一點，或換一個資料夾再試。"),
    (r"No space left|磁碟空間", False, "硬碟空間不夠。請清出一些空間再試。"),
]


def clean_error(text):
    """去掉不是錯誤的提醒（例如 Python 版本提醒、WARNING），只留真正有用的訊息"""
    keep = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith(("Deprecated Feature", "WARNING", "[debug]")) or \
                "Please update to Python" in s:
            continue
        keep.append(s)
    return "\n".join(keep[-15:])


def explain_error(text):
    """回傳 (白話說明, 是不是暫時性的錯誤)"""
    for pattern, temporary, message in ERROR_RULES:
        if re.search(pattern, text or "", re.I):
            return message, temporary
    return "發生了沒有預料到的錯誤。可以按「顯示詳細訊息」看原因。", False


def write_chapters(ff, video, chapters, duration):
    """把書籤 / 章節寫進 mp4 的「章節」，其他播放器（PotPlayer、VLC…）也看得到"""
    chapters = sorted(chapters, key=lambda m: m["time"])
    # mp4 的第一個章節一定從 0 秒開始，所以前面補一個「開頭」，書籤位置才不會跑掉
    if chapters and chapters[0]["time"] > 0.5:
        chapters.insert(0, {"time": 0.0, "note": "開頭"})

    def esc(s):
        return re.sub(r"([=;#\\\n])", r"\\\1", s)

    lines = [";FFMETADATA1"]
    for i, c in enumerate(chapters):
        st = c["time"]
        end = chapters[i + 1]["time"] if i + 1 < len(chapters) else max(duration, st + 0.001)
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(st * 1000)}",
                  f"END={int(end * 1000)}", f"title={esc(c['note'] or fmt_time(st))}"]
    meta = os.path.join(DATA_DIR, "chapters.txt")
    with open(meta, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    base, ext = os.path.splitext(video)
    tmp = base + ".chapters" + ext
    r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error", "-i", video,
                        "-i", meta, "-map", "0", "-map_metadata", "0", "-map_chapters", "1",
                        "-c", "copy", tmp],
                       capture_output=True, creationflags=NO_WINDOW)
    try:
        os.remove(meta)
    except OSError:
        pass
    if r.returncode == 0:
        os.replace(tmp, video)
        return True
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def shift_marks(marks, start, end):
    """只留下 start~end 之間的書籤，時間改成從 start 開始算"""
    return [{"time": round(m["time"] - start, 3), "note": m["note"]}
            for m in marks if start <= m["time"] <= end]


def shift_srt(path, offset, length):
    """只取片段時，把字幕時間往前移、刪掉片段外的字幕"""
    def to_sec(t):
        h, m, rest = t.split(":")
        s, ms = rest.replace(".", ",").split(",")
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    def to_txt(x):
        x = max(0.0, x)
        ms = int(round(x * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        blocks = re.split(r"\n\s*\n", f.read().replace("\r\n", "\n").strip())
    out = []
    for b in blocks:
        lines = b.split("\n")
        idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if idx is None:
            continue
        try:
            a, z = [to_sec(x.strip().split(" ")[0]) for x in lines[idx].split("-->")]
        except ValueError:
            continue
        a, z = a - offset, z - offset
        if z <= 0 or a >= length:
            continue
        out.append(f"{len(out) + 1}\n{to_txt(a)} --> {to_txt(min(z, length))}\n" +
                   "\n".join(lines[idx + 1:]))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n\n".join(out) + "\n")


def kill_tree(proc):
    """結束程式，連它叫出來的小程式一起結束"""
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.kill()


def _ass_time(t):
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


# 匯出視窗「一起放進去」裡面屬於字幕軌的選項（GIF、聲音檔時不能選）；burn = 把字幕畫進畫面
VIEW_EXTRAS = ("view", "crop")   # 會改到畫面的選項（要重新壓縮）
TRACK_EXTRAS = ["subs"]


# ---------- 設定 ----------
def load_settings():
    s = copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            nested = ["modules", "fs_bar"]
            for key in nested:
                sub = data.pop(key, {})
                if isinstance(sub, dict):
                    s[key].update({k: bool(v) for k, v in sub.items()})
            langs = data.pop("sub_langs", None)
            if isinstance(langs, list):
                langs = [n for n in langs if n in LANG_NAMES]
                s["sub_langs"] = langs + [n for n in LANG_NAMES if n not in langs]
            s.update({k: v for k, v in data.items() if k in s})
    except (OSError, ValueError):
        pass
    s["theme"] = OLD_THEMES.get(s["theme"], s["theme"])
    if not valid_custom(s["custom_theme"]):
        s["custom_theme"] = {}
    if s["theme"] not in THEMES and not (s["theme"] == CUSTOM_THEME and s["custom_theme"]):
        s["theme"] = DEFAULT_THEME
    if s["ui_size"] not in dict(FONT_SIZES):
        s["ui_size"] = "中"
    if not isinstance(s["ui_font"], str):
        s["ui_font"] = ""
    s["mark_bubble"] = bool(s["mark_bubble"])
    s["pl_edge"] = bool(s["pl_edge"])
    try:
        s["mark_bubble_chars"] = max(2, min(30, int(s["mark_bubble_chars"])))
    except (TypeError, ValueError):
        s["mark_bubble_chars"] = 8
    try:
        s["sub_pos"] = max(0, min(100, int(s["sub_pos"])))
    except (TypeError, ValueError):
        s["sub_pos"] = 100
    for key, lo, hi, dv in (("sub_bg_alpha", 0, 100, 50), ("sub_border", 0, 10, 3)):
        try:
            s[key] = max(lo, min(hi, int(s[key])))
        except (TypeError, ValueError):
            s[key] = dv
    s["sub_bg"], s["sub_bold"] = bool(s["sub_bg"]), bool(s["sub_bold"])
    s["sub_ass_force"] = bool(s["sub_ass_force"])
    if s["sub_color"] not in dict(SUB_COLORS):
        s["sub_color"] = "白"
    if not isinstance(s["sub_font"], str):
        s["sub_font"] = ""
    try:
        s["video_margin"] = max(0, min(20, int(s["video_margin"])))
    except (TypeError, ValueError):
        s["video_margin"] = 0
    s["canvas"] = canvas_clean(s["canvas"])
    files = s["canvas_files"] if isinstance(s["canvas_files"], dict) else {}
    s["canvas_files"] = {k: canvas_own_clean(v) for k, v in files.items() if isinstance(k, str)}
    return s


def save_json(path, data):
    """先寫到暫存檔，寫完再換掉正式檔：寫到一半當機也不會弄壞原本的資料"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def clean_cache_dir():
    """清掉播放用的快取檔（mpv 正常關閉時會自己刪，這裡是保險）"""
    if not os.path.isdir(CACHE_DIR):
        return
    for f in os.listdir(CACHE_DIR):
        try:
            os.remove(os.path.join(CACHE_DIR, f))
        except OSError:
            pass

# ---------- 字幕：讀取、轉換格式、只留某一段 ----------
TEXT_SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt"}
BITMAP_CODECS = {"hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle",
                 "xsub", "vobsub"}
SUB_FORMATS = [("SRT", ".srt"), ("ASS", ".ass"), ("VTT", ".vtt")]
LANG3 = {"zh": "chi", "en": "eng", "ja": "jpn", "ko": "kor", "fr": "fre", "de": "ger",
         "es": "spa", "ru": "rus", "it": "ita", "pt": "por", "th": "tha", "vi": "vie"}


def lang3(lang):
    """字幕語言代碼 → 影片檔用的三個字母代碼（認不出來就不寫）"""
    lang = (lang or "").lower().replace("_", "-")
    if len(lang) == 3 and lang.isalpha():
        return lang
    return LANG3.get(lang.split("-")[0])


def _parse_ts(s):
    """00:01:02,345 / 01:02.345 / 0:01:02.34 → 秒"""
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def _srt_ts(t, sep=","):
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def read_text_file(path):
    """字幕檔常見的編碼都試試看（UTF-8、繁中 Big5、簡中 GB）"""
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    for enc in ("utf-8-sig", "cp950", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def parse_cues(text):
    """SRT / VTT → [(開始, 結束, 文字)]"""
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    cues = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.split("\n")
        idx = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if idx is None:
            continue
        try:
            a, b = [_parse_ts(x.strip().split(" ")[0]) for x in lines[idx].split("-->")[:2]]
        except ValueError:
            continue
        body = [html.unescape(re.sub(r"<[^>]+>", "", l)) for l in lines[idx + 1:]]
        body = "\n".join(l for l in body if l.strip())
        if body:
            cues.append((a, b, body))
    return cues


def parse_ass(text):
    """ASS → (檔頭幾行, Format 欄位, [(開始, 結束, 欄位清單)])"""
    head, events, fields, in_events = [], [], None, False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n"):
        s = line.strip()
        if s.lower() == "[events]":
            in_events = True
            head.append(line)
            continue
        if in_events and s.lower().startswith("format:"):
            fields = [f.strip().lower() for f in s.split(":", 1)[1].split(",")]
            head.append(line)
            continue
        if in_events and fields and s.lower().startswith("dialogue:"):
            parts = s.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
            if len(parts) != len(fields):
                continue
            try:
                a = _parse_ts(parts[fields.index("start")])
                b = _parse_ts(parts[fields.index("end")])
            except (ValueError, IndexError):
                continue
            events.append((a, b, parts))
            continue
        if not in_events:
            head.append(line)
    return head, fields or [], events


def ass_cues(fields, events):
    out = []
    for a, b, parts in events:
        t = parts[-1]
        t = re.sub(r"\{[^}]*\}", "", t).replace("\\N", "\n").replace("\\n", "\n")
        t = t.replace("\\h", " ").strip()
        if t:
            out.append((a, b, t))
    return out


def trim_cues(cues, start=0.0, end=None):
    """只留下 start~end 之間的字幕，時間改成從 start 開始算"""
    out = []
    for a, b, t in cues:
        if b <= start or (end is not None and a >= end):
            continue
        a2 = max(a, start) - start
        b2 = (min(b, end) if end is not None else b) - start
        if b2 > a2:
            out.append((a2, b2, t))
    return out


def write_srt(cues):
    return "\n\n".join(f"{i}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{t}"
                       for i, (a, b, t) in enumerate(cues, 1)) + "\n"


def write_vtt(cues):
    return "WEBVTT\n\n" + "\n\n".join(f"{_srt_ts(a, '.')} --> {_srt_ts(b, '.')}\n{t}"
                                      for a, b, t in cues) + "\n"


def write_ass_cues(cues):
    head = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080",
            "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Default,{FONT},64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
            "0,0,0,0,100,100,0,0,1,3,1,2,60,60,50,1",
            "", "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    body = [f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,"
            + t.replace("\n", "\\N") for a, b, t in cues]
    return "\n".join(head + body) + "\n"


def convert_subtitle(text, src_ext, out_ext, start=0.0, end=None):
    """字幕格式互轉（SRT / ASS / VTT），可以只留一段。ASS 轉 ASS 會保留特效和樣式"""
    src_ext, out_ext = src_ext.lower(), out_ext.lower()
    if src_ext in (".ass", ".ssa"):
        head, fields, events = parse_ass(text)
        if out_ext in (".ass", ".ssa") and fields:
            si, ei = fields.index("start"), fields.index("end")
            lines = list(head)
            for a, b, parts in events:
                if b <= start or (end is not None and a >= end):
                    continue
                p = list(parts)
                p[si] = _ass_time(max(a, start) - start)
                p[ei] = _ass_time((min(b, end) if end is not None else b) - start)
                lines.append("Dialogue: " + ",".join(p))
            return "\n".join(lines) + "\n"
        cues = ass_cues(fields, events)
    else:
        cues = parse_cues(text)
    cues = trim_cues(cues, start, end)
    if out_ext == ".vtt":
        return write_vtt(cues)
    if out_ext in (".ass", ".ssa"):
        return write_ass_cues(cues)
    return write_srt(cues)


def _ass_color(hex_rgb, alpha=0):
    """#RRGGBB → ASS 的 &HAABBGGRR（alpha：0 = 不透明、255 = 全透明）"""
    h = hex_rgb.lstrip("#")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def burn_style_line(s):
    """照「字幕」設定組出 ASS 樣式（跟播放時 mpv 的樣子一樣：以 720 高的畫面為準）"""
    size = round(SUB_FONT_PX * int(s.get("sub_scale", 100)) / 100)
    pos = max(0, min(100, int(s.get("sub_pos", 100))))
    # 位置：100 = 貼著最下面、0 = 最上面（中間照比例往上移）
    margin = round(SUB_MARGIN_Y + (100 - pos) / 100 * (720 - 2 * SUB_MARGIN_Y - size * 1.25))
    color = dict(SUB_COLORS).get(s.get("sub_color"), "#FFFFFF")
    bg = bool(s.get("sub_bg"))
    back = 255 - round(int(s.get("sub_bg_alpha", 50)) * 2.55) if bg else 128
    return (f"Style: Default,{s.get('sub_font') or ''},{size},{_ass_color(color)},"
            f"{_ass_color(color)},&H00000000,{_ass_color('#000000', back)},"
            f"{-1 if s.get('sub_bold') else 0},0,0,0,100,100,0,0,{4 if bg else 1},"
            f"{float(s.get('sub_border', 3)):g},0,2,40,40,{max(0, margin)},1")


def burn_subtitle(text, src_ext, start, end, s, frame):
    """把字幕轉成「要畫進畫面」的 ASS：只留 start~end、時間從 start 算起、外觀照設定。
    原本就是 ASS 而且沒勾「也套用到 ASS 字幕」時保留它自己的樣式。
    frame：輸出畫面的（寬, 高），只用來算比例。回傳 (ASS 文字, 有幾句)"""
    src_ext = src_ext.lower()
    if src_ext in (".ass", ".ssa") and not s.get("sub_ass_force"):
        body = convert_subtitle(text, src_ext, ".ass", start, end)
        return body, body.count("\nDialogue:")
    if src_ext in (".ass", ".ssa"):
        head, fields, events = parse_ass(text)
        cues = ass_cues(fields, events) if fields else []
    else:
        cues = parse_cues(text)
    cues = trim_cues(cues, start, end)
    w, h = frame if frame and frame[0] and frame[1] else (1280, 720)
    head = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {round(720 * w / h)}",
            "PlayResY: 720", "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            burn_style_line(s), "", "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    body = [f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,"
            + t.replace("{", "(").replace("}", ")").replace("\n", "\\N") for a, b, t in cues]
    return "\n".join(head + body) + "\n", len(body)


def burn_filter(path):
    """FFmpeg 把字幕畫進畫面的濾鏡（Windows 路徑的冒號要跳脫）"""
    p = os.path.abspath(path).replace("\\", "/").replace(":", "\\:").replace("'", "")
    return f"ass='{p}'"


def sub_ext_of(name, default=".srt"):
    ext = os.path.splitext(name)[1].lower()
    return ext if ext in TEXT_SUB_EXTS else default


def sub_codec_for(container, src, bitmap=False):
    """字幕放進不同格式的影片時要用的編碼（None = 放不進去）"""
    src = (src or "").lower().lstrip(".")
    if container in (".mp4", ".mov", ".m4v"):
        return None if bitmap else "mov_text"
    if container == ".webm":
        return None if bitmap else "webvtt"
    if container == ".mkv":
        if bitmap:
            return "copy"
        return "ass" if src in ("ass", "ssa") else "srt"
    return None


def embed_srt_files(ff, video, subs, settings):
    """把準備好的 .srt 放進影片（可以開關、第一條預設顯示），成功後刪掉 .srt"""
    ext = os.path.splitext(video)[1].lower()
    tmp = os.path.splitext(video)[0] + ".subs" + ext
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", video]
    for s in subs:
        cmd += ["-i", s]
    cmd += ["-map", "0:v?", "-map", "0:a?"] + sum((["-map", f"{k}:0"]
                                                  for k in range(1, len(subs) + 1)), [])
    cmd += ["-map_chapters", "0", "-c", "copy"]
    # 排序：照設定裡的優先語言，排第一的預設顯示
    for i, s in enumerate(subs):
        lang = s[:-4].rsplit(".", 1)[-1]
        cmd += [f"-c:s:{i}", sub_codec_for(ext, "srt"),
                f"-disposition:s:{i}", "default" if i == 0 else "0",
                f"-metadata:s:s:{i}", f"title={lang_group(lang) or lang}"]
        l3 = lang3(lang)
        if l3:
            cmd += [f"-metadata:s:s:{i}", f"language={l3}"]
    if ext == ".mp4":
        cmd += ["-movflags", "+faststart"]
    cmd.append(tmp)
    r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
    if r.returncode == 0:
        os.replace(tmp, video)
        for s in subs:
            try:
                os.remove(s)
            except OSError:
                pass
        return f"字幕 {len(subs)} 條（放進影片）"
    try:
        os.remove(tmp)
    except OSError:
        pass
    return f"字幕 {len(subs)} 個（放進影片失敗，另存成 .srt）"


# ---------- 環境檢查（需要的配件和版本） ----------
TOOLS = [  # (代號, 名稱, 缺少時的影響)
    ("libmpv", "播放核心 libmpv", "不能播放（一定要有）"),
    ("ffmpeg", "剪輯工具 FFmpeg", "不能匯出片段、轉檔、做 GIF、匯出字幕"),
]


def tool_version(path, args):
    """執行「程式 --version」取得版本文字；失敗回傳空字串"""
    try:
        r = subprocess.run([path] + args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30, creationflags=NO_WINDOW,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        line = (r.stdout or r.stderr).strip().splitlines()
        return line[0].strip() if line else ""
    except Exception:
        return ""


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


# ---------- 線上更新（GitHub Releases） ----------
UPDATE_REPO = "XuanFrame/XuanFrame"          # 主程式的新版放在這裡


def github_get(url, token=None, timeout=15, raw=False):
    """讀 GitHub 的資料。token 只在 GitHub 本身用，被轉到下載伺服器時不會帶過去"""
    req = urllib.request.Request(url, headers={
        "Accept": "application/octet-stream" if raw else "application/vnd.github+json",
        "User-Agent": "XuanFrame-update-check"})
    if token:
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    r = urllib.request.urlopen(req, timeout=timeout)
    if raw:
        return r
    with r:
        return json.loads(r.read().decode("utf-8"))


def release_notes(body):
    """更新說明：拿掉給程式看的那幾行（例如 core: ...）"""
    lines = [l for l in (body or "").replace("\r\n", "\n").split("\n")
             if not re.match(r"^\s*(core|edition)\s*:", l, re.I)]
    return "\n".join(lines).strip() or "（沒有寫更新內容）"


def addon_update_info(folder):
    """外掛資料夾裡的 update.ini：去哪裡檢查新版、用哪一份安裝檔"""
    import configparser
    cp = configparser.ConfigParser()
    try:
        cp.read(os.path.join(folder, "update.ini"), encoding="utf-8-sig")
        sec = cp["update"]
        return {"repo": sec.get("repo", ""), "token": sec.get("token", ""),
                "edition": sec.get("edition", "")}
    except (KeyError, OSError, configparser.Error):
        return None


def find_updates():
    """（背景執行）回傳有新版的項目：[{kind, name, version, notes, asset, token}]"""
    out, errors = [], []
    try:
        rel = github_get(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest")
        tag = str(rel.get("tag_name") or "")
        if version_tuple(tag) > version_tuple(APP_VERSION):
            asset = next((a for a in rel.get("assets") or []
                          if re.search(r"Setup-[\d.]+\.exe$", a.get("name", ""))), None)
            if asset:
                out.append({"kind": "core", "name": "XuanFrame 主程式", "version": tag.lstrip("v"),
                            "notes": release_notes(rel.get("body")), "asset": asset,
                            "token": None})
    except urllib.error.HTTPError as e:
        if e.code != 404:             # 404 = 還沒有發過任何版本
            errors.append(f"主程式：{e}")
    except Exception as e:
        errors.append(f"主程式：{e}")
    for a in ADDON_FOUND:
        if a["state"] == "off":
            continue
        info = addon_update_info(a["dir"])
        if not info or not info["repo"]:
            continue
        try:
            rel = github_get(f"https://api.github.com/repos/{info['repo']}/releases/latest",
                             info["token"] or None)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                errors.append(f"{a['title']}：{e}")
            continue
        except Exception as e:
            errors.append(f"{a['title']}：{e}")
            continue
        m = re.search(r"^\s*core\s*:\s*([0-9a-f]+)", rel.get("body") or "", re.M | re.I)
        if not m or m.group(1) != CORE_BUILD:
            continue          # 這一版外掛是配別版主程式的（主程式要先更新）
        tag = str(rel.get("tag_name") or "")
        if version_tuple(tag) <= version_tuple(a["version"]) and a["state"] != "old":
            continue
        # 安裝檔名結尾是 -self.exe / -friend.exe（GitHub 的檔名不能有中文）
        asset = next((x for x in rel.get("assets") or []
                      if x.get("name", "").endswith(".exe")
                      and (not info["edition"] or x["name"].endswith(f"-{info['edition']}.exe"))),
                     None)
        if asset:
            out.append({"kind": "addon", "name": a["title"],
                        "version": re.sub(r"^\D+", "", tag), "notes": release_notes(rel.get("body")),
                        "asset": asset, "token": info["token"] or None})
    return out, errors


def download_update(item, folder, progress, cancelled):
    """下載安裝檔，確認大小（和檢查碼）都對；回傳檔案位置"""
    import hashlib
    asset = item["asset"]
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, asset["name"])
    tmp = path + ".part"
    total = int(asset.get("size") or 0)
    h = hashlib.sha256()
    done = 0
    with github_get(asset["url"], item["token"], timeout=60, raw=True) as r, \
            open(tmp, "wb") as f:
        while True:
            if cancelled():
                raise RuntimeError("已取消")
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if total:
                progress(done / total * 100)
    if total and done != total:
        raise RuntimeError(f"下載不完整（{done} / {total} bytes）")
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:") and digest[7:].lower() != h.hexdigest():
        raise RuntimeError("檔案檢查碼不符，可能下載時損壞了")
    os.replace(tmp, path)
    return path


# ---------- 浮動提示框 ----------
class Tooltip:
    def __init__(self, root):
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.label = tk.Label(self.win, relief="solid", borderwidth=1, padx=8, pady=3,
                              justify="left", font=FONTS["tk9"])
        self.label.pack()

    def show(self, x, y, text):
        self.label.config(text=text, bg=T["card"], fg=T["tx"],
                          highlightbackground=T["bd"])
        self.win.geometry(f"+{x + 14}+{y - 44}")
        self.win.deiconify()
        self.win.lift()

    def hide(self):
        self.win.withdraw()


# ---------- 播放鍵圖示 ----------
_PLAY_ICONS = {}


def play_icon(paused, size):
    """播放鍵上的 ▶（paused=True）或 ⏸，白色、畫在正方形正中間。
    用字的話 ▶ ⏸ 會偏上或偏下（每種字型的基線不同），所以自己畫"""
    key = (paused, size)
    if key not in _PLAY_ICONS:
        from PIL import Image, ImageDraw
        n = size * 4
        im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        white = (255, 255, 255, 255)
        if paused:
            # 三角形的重心在左邊 1/3，整個往右挪一點看起來才是置中
            d.polygon([(n * 0.20, n * 0.08), (n * 0.20, n * 0.92), (n * 0.92, n * 0.50)],
                      fill=white)
        else:
            r = n * 0.05
            d.rounded_rectangle((n * 0.20, n * 0.10, n * 0.40, n * 0.90), r, fill=white)
            d.rounded_rectangle((n * 0.60, n * 0.10, n * 0.80, n * 0.90), r, fill=white)
        _PLAY_ICONS[key] = ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
    return _PLAY_ICONS[key]


def set_play_icon(btn, paused):
    """播放鍵換成 ▶ / ⏸（大小跟著「播放鍵」字大小，換字大小時也會跟著變）"""
    size = max(10, round(FONTS["play"].cget("size") * 0.8))
    key = (paused, size)
    if getattr(btn, "_icon", None) != key:
        btn.configure(text="", image=play_icon(paused, size))
        btn._icon = key


# ---------- 介面小零件 ----------
def ui_button(parent, text, command=None, kind="btn", width=0, height=32, on="card", font=None):
    b = ctk.CTkButton(parent, text=text, command=command, width=width or 28, height=height,
                      corner_radius=10, font=font or FONTS["b" if kind == "btn_primary" else "ui"])
    return styled(b, kind, on)


def ui_label(parent, text, kind="label", font=None, on="card", **kw):
    lb = ctk.CTkLabel(parent, text=text, font=font or FONTS["ui"], **kw)
    styled(lb, kind, on)
    if "text_color" in kw:      # 指定了顏色（例如錯誤用紅字）就用指定的
        lb.configure(text_color=kw["text_color"])
    return lb


def ui_frame(parent, on="card"):
    f = ctk.CTkFrame(parent, corner_radius=0, border_width=0)
    return styled(f, "in_card" if on == "card" else "in_bg", on)


def ui_card(parent, on="bg", radius=14):
    f = ctk.CTkFrame(parent, corner_radius=radius, border_width=1)
    return styled(f, "card", on)


_OPTIONS = []    # 建過的下拉選單（換字型、字大小時重新算寬度）


def fit_option(o, width=None):
    """下拉選單的寬度：至少是原本設定的寬度，字太寬時（大字、寬的字型）自動加寬"""
    if width is not None:
        o._base_w = width
        _OPTIONS.append(o)
    try:
        vals = list(o.cget("values")) + [o.get()]
        need = max((FONTS["ui"].measure(str(v)) for v in vals if v), default=0) + 46
        w = max(o._base_w, need)
        if int(o.cget("width")) != w:
            o.configure(width=w)
    except (tk.TclError, AttributeError):
        pass


def refit_options():
    alive = []
    for o in _OPTIONS:
        try:
            if o.winfo_exists():
                fit_option(o)
                alive.append(o)
        except tk.TclError:
            pass
    _OPTIONS[:] = alive


def ui_option(parent, values, value=None, command=None, width=110, on="card"):
    o = ctk.CTkOptionMenu(parent, values=values, command=command, width=width, height=32,
                          corner_radius=10, font=FONTS["ui"], dropdown_font=FONTS["ui"],
                          dynamic_resizing=False)
    styled(o, "option", on)
    if value is not None:
        o.set(value)
    fit_option(o, width)
    return o


def ui_switch(parent, text="", command=None, value=False, on="card"):
    s = ctk.CTkSwitch(parent, text=text, command=command, font=FONTS["ui"], switch_width=40,
                      switch_height=22, width=40)
    styled(s, "switch", on)
    if value:
        s.select()
    return s


def ui_check(parent, text, value=False, enabled=True, command=None, on="card"):
    c = ctk.CTkCheckBox(parent, text=text, command=command, font=FONTS["ui"], checkbox_width=20,
                        checkbox_height=20, corner_radius=6, border_width=2)
    styled(c, "check", on)
    if value:
        c.select()
    if not enabled:
        c.configure(state="disabled")
    return c


def ui_slider(parent, lo, hi, value, command=None, width=170, on="card"):
    s = ctk.CTkSlider(parent, from_=lo, to=hi, number_of_steps=max(1, int(hi - lo)),
                      width=width, height=16, command=command)
    styled(s, "slider", on)
    s.set(value)
    return s


def ui_menu(parent):
    """右鍵 / 下拉選單（tk 內建選單，配上主題色）"""
    return tk.Menu(parent, tearoff=False, font=FONTS["tk10"], bg=T["card"], fg=T["tx"],
                   activebackground=T["acs"], activeforeground=T["tx"], bd=1,
                   relief="solid", disabledforeground=T["mu"])


def monitor_area(x, y):
    """(x, y) 所在螢幕可以用的範圍（扣掉工作列）：(左, 上, 右, 下)；問不到就回傳 None"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class Info(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        u = ctypes.WinDLL("user32")      # 自己開一份，不影響別處的 windll 設定
        u.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        u.MonitorFromPoint.restype = ctypes.c_void_p
        u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info)]
        info = Info(cbSize=ctypes.sizeof(Info))
        if not u.GetMonitorInfoW(u.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2),
                                 ctypes.byref(info)):
            return None
        r = info.rcWork
        return r.left, r.top, r.right, r.bottom
    except Exception:
        return None


class PopupList:
    """自己畫的下拉選單：內建選單收不到右鍵，要用右鍵的地方用這個。
    make()：回傳每一列 {"text", "cmd"（沒有 = 灰字）, "remove"（右鍵「移除」要做的事）}，None = 分隔線
    點外面、按 Esc、切到別的程式就關掉"""

    def __init__(self, root, anchor, make, scale=1.0):
        self.root, self.anchor, self.make = root, anchor, make
        S = self.S = scale
        self.pad, self.row_h, self.sep_h = int(14 * S), int(28 * S), int(9 * S)
        self.font = tkfont.Font(root=root, font=FONTS["tk10"])
        self.row_h = max(self.row_h, self.font.metrics("linespace") + int(8 * S))
        self.menu_open = False       # 右鍵的小選單開著
        self.focused = False         # 拿到過焦點（之後失去焦點才要關掉）
        self.hot = None              # 滑鼠指到第幾列
        self.rows = []               # [(上, 下, 項目)]
        self.win = win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.transient(root)
        win.configure(bg=T["bd"])
        self.cv = tk.Canvas(win, bg=T["card"], highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True, padx=1, pady=1)
        self.cv.bind("<Motion>", self.on_motion)
        self.cv.bind("<Leave>", lambda e: self.set_hot(None))
        self.cv.bind("<ButtonRelease-1>", self.on_click)
        self.cv.bind("<ButtonRelease-3>", self.on_right)
        self.cv.bind("<MouseWheel>", self.on_wheel)
        win.bind("<ButtonPress>", self.on_press)
        win.bind("<Key>", self.on_key)
        win.bind("<FocusIn>", lambda e: setattr(self, "focused", True))
        win.bind("<FocusOut>", lambda e: win.after(30, self.check_focus))
        self.fill()
        win.deiconify()
        win.lift()
        win.focus_force()
        self.grab()
        self.home = (root.winfo_rootx(), root.winfo_rooty())
        self.watch()

    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def grab(self):
        """點程式裡的其他地方時，先收到這裡來（關掉選單）"""
        try:
            self.win.grab_set()
        except tk.TclError:
            pass

    def close(self):
        if self.alive():
            self.win.grab_release()
            self.win.destroy()

    def watch(self):
        """主視窗移動、縮小或按鈕不見了：關掉"""
        if not self.alive():
            return
        try:
            ok = self.root.state() != "iconic" and self.anchor.winfo_ismapped() and \
                (self.root.winfo_rootx(), self.root.winfo_rooty()) == self.home
        except tk.TclError:
            ok = False
        if not ok and not self.menu_open:
            self.close()
            return
        self.win.after(200, self.watch)

    def check_focus(self):
        if not self.alive() or self.menu_open or not self.focused:
            return
        # 只有整個程式失去焦點（切到別的程式）才關。焦點回到主視窗不算：
        # 主畫面的按鈕按完都會把焦點還給主視窗，點主畫面則由 on_press 處理
        try:
            if self.win.focus_displayof() is None:
                self.close()
        except KeyError:
            pass                    # 焦點在 tkinter 不認得的元件（內建選單等），還是自己的程式
        except tk.TclError:
            self.close()

    # ----- 內容 -----
    def fill(self):
        """重畫全部的列，照內容決定大小和位置（下面放不下就往上開）"""
        items, S, cv = self.make(), self.S, self.cv
        self.hot = None
        self.rows = []
        cv.delete("all")
        y = pad = int(4 * S)
        w = max([self.font.measure(it["text"]) for it in items if it] + [int(120 * S)])
        a = self.anchor
        ax, ay, ah = a.winfo_rootx(), a.winfo_rooty(), a.winfo_height()
        left, top, right, bottom = monitor_area(ax, ay) or (
            0, 0, self.win.winfo_screenwidth(), self.win.winfo_screenheight())
        w = min(w + self.pad * 2, right - left - 8)
        for it in items:
            if it is None:
                cv.create_line(self.pad // 2, y + self.sep_h // 2, w - self.pad // 2,
                               y + self.sep_h // 2, fill=T["bd"])
                y += self.sep_h
                continue
            n = len(self.rows)
            cv.create_rectangle(0, y, w, y + self.row_h, width=0, fill=T["card"], tags=f"r{n}")
            cv.create_text(self.pad, y + self.row_h // 2, text=it["text"], anchor="w",
                           font=self.font, fill=T["tx"] if it.get("cmd") else T["mu"])
            self.rows.append((y, y + self.row_h, it))
            y += self.row_h
        full = y + pad
        below, above = bottom - (ay + ah + 2), ay - 2 - top
        down = full + 2 <= below or below >= above
        h = min(full, (below if down else above) - 2)      # 太長：滾輪捲動
        cv.configure(width=w, height=h, scrollregion=(0, 0, w, full))
        self.can_scroll = h < full
        x = max(left, min(ax, right - w - 2))
        self.win.geometry(f"{w + 2}x{h + 2}+{x}+{ay + ah + 2 if down else ay - 2 - h - 2}")

    def row_at(self, e):
        """滑鼠在第幾列（不在選單裡、分隔線 = None）"""
        if not (0 <= e.x < self.cv.winfo_width() and 0 <= e.y < self.cv.winfo_height()):
            return None
        y = self.cv.canvasy(e.y)
        return next((i for i, (a, b, _) in enumerate(self.rows) if a <= y < b), None)

    def set_hot(self, i):
        if i is not None and not (self.rows[i][2].get("cmd") or self.rows[i][2].get("remove")):
            i = None
        if i == self.hot:
            return
        if self.hot is not None:
            self.cv.itemconfigure(f"r{self.hot}", fill=T["card"])
        if i is not None:
            self.cv.itemconfigure(f"r{i}", fill=T["acs"])
        self.hot = i

    # ----- 滑鼠、鍵盤 -----
    def on_motion(self, e):
        self.set_hot(self.row_at(e))

    def on_wheel(self, e):
        if self.can_scroll:
            self.cv.yview_scroll(-1 if e.delta > 0 else 1, "units")
            self.set_hot(self.row_at(e))

    def on_press(self, e):
        x, y = e.x_root - self.win.winfo_rootx(), e.y_root - self.win.winfo_rooty()
        if not (0 <= x < self.win.winfo_width() and 0 <= y < self.win.winfo_height()):
            self.close()

    def on_click(self, e):
        i = self.row_at(e)
        if i is not None:
            self.run(i)

    def run(self, i):
        cmd = self.rows[i][2].get("cmd")
        if cmd:
            self.close()
            self.root.after(10, cmd)

    def on_right(self, e):
        i = self.row_at(e)
        remove = self.rows[i][2].get("remove") if i is not None else None
        if not remove:
            return
        self.set_hot(i)

        def do():
            remove()
            if self.alive():
                self.fill()          # 留在選單裡，看得到那一列不見了

        m = ui_menu(self.win)
        m.add_command(label="移除（不會刪掉檔案）", command=do)
        self.menu_open = True
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
            self.win.after(50, self.after_menu)

    def after_menu(self):
        self.menu_open = False
        if self.alive():
            self.grab()
            self.check_focus()

    def on_key(self, e):
        if e.keysym == "Escape":
            self.close()
        elif e.keysym in ("Up", "Down"):
            usable = [i for i, r in enumerate(self.rows) if r[2].get("cmd")]
            if usable:
                step = 1 if e.keysym == "Down" else -1
                n = usable.index(self.hot) + step if self.hot in usable else \
                    (0 if step > 0 else -1)
                self.set_hot(usable[n % len(usable)])
        elif e.keysym in ("Return", "space") and self.hot is not None:
            self.run(self.hot)
        return "break"


class Pill(tk.Canvas):
    """膠囊形切換：整塊自己畫（先畫 4 倍大再縮小，邊緣平滑、不會有接縫的痕跡），
    選中的那段用主色、白字"""
    SS = 4    # 放大倍數

    def __init__(self, parent, values, value=None, command=None, on="card", height=32):
        super().__init__(parent, highlightthickness=0, borderwidth=0, bg=T[on])
        self.on = on
        self._cmd = command
        self.values = list(values)
        if value not in self.values and self.values:
            value = self.values[0]
        self._value = value
        self._hover = None
        self._img = None
        try:
            self.k = ctk.ScalingTracker.get_widget_scaling(parent)
        except Exception:
            self.k = max(1.0, parent.winfo_fpixels("1i") / 96)
        base = FONTS["small"]
        self.font = tkfont.Font(family=base.cget("family"),
                                size=-max(8, round(abs(base.cget("size")) * self.k)))
        k = self.k
        self.h = round(height * k)
        self.pad = round(3 * k)
        # 每一段的寬度：至少 52，字太長就加寬
        self.segs = []
        x = self.pad
        for v in self.values:
            w = max(round(52 * k), self.font.measure(v) + round(24 * k))
            self.segs.append((x, x + w))
            x += w + self.pad
        self.wid = x
        self.configure(width=self.wid, height=self.h)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hover(None))
        self.bind("<Button-1>", self._press)
        self.restyle()

    def _at(self, x):
        for i, (x0, x1) in enumerate(self.segs):
            if x0 - self.pad / 2 <= x <= x1 + self.pad / 2:
                return i
        return None

    def _motion(self, e):
        self._set_hover(self._at(e.x))

    def _set_hover(self, i):
        if i != self._hover:
            self._hover = i
            self.draw()

    def _press(self, e):
        i = self._at(e.x)
        if i is not None:
            self._click(self.values[i])

    def _click(self, v):
        self.set(v)
        if self._cmd:
            self._cmd(v)

    def get(self):
        return self._value

    def set(self, value):
        if value in self.values:
            self._value = value
            self.draw()

    def restyle(self):
        self.configure(bg=T[self.on])
        self.draw()

    def draw(self):
        from PIL import Image, ImageDraw, ImageTk
        n = self.SS
        W, H, pad = self.wid * n, self.h * n, self.pad * n
        im = Image.new("RGB", (W, H), T[self.on])
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=T["so"])
        texts = []
        for i, v in enumerate(self.values):
            x0, x1 = self.segs[i]
            on = v == self._value
            hov = i == self._hover
            fill = (T["ac_h"] if hov else T["ac"]) if on else (T["so_h"] if hov else None)
            if fill:
                d.rounded_rectangle((x0 * n, pad, x1 * n - 1, H - pad - 1),
                                    radius=(H - 2 * pad) // 2, fill=fill)
            texts.append(((x0 + x1) / 2, v, "#ffffff" if on else T["tx"]))
        self._img = ImageTk.PhotoImage(im.resize((self.wid, self.h), Image.LANCZOS),
                                       master=self)
        self.delete("all")
        self.create_image(0, 0, image=self._img, anchor="nw")
        for x, v, c in texts:
            self.create_text(x, self.h / 2, text=v, fill=c, font=self.font)


# ---------- 對話框（共用外觀：米白底、置中、Esc 關閉） ----------
class Dialog(ctk.CTkToplevel):
    def __init__(self, parent, title, resizable=False, modal=True):
        super().__init__(parent, fg_color=T["bg"])
        self.parent = parent
        self.modal = modal
        self.focus_target = None
        self.title(title)
        self.transient(parent)
        self.resizable(resizable, resizable)
        self.body = ui_frame(self, on="bg")
        self.body.pack(fill="both", expand=True, padx=18, pady=(14, 10))
        self.bind("<Escape>", lambda e: self.destroy())
        # 先透明（不要用 withdraw，CustomTkinter 會自己藏起來再顯示，兩個會打架），
        # 內容排好、移到正中間再顯示
        self.attributes("-alpha", 0.0)
        self.after(60, self._show)

    def _windows_set_titlebar_color(self, color_mode):
        """CustomTkinter 換標題列顏色時，會把整個視窗藏起來、重畫一次再顯示（大視窗要 0.5 秒）。
        我們在 _show 裡用 titlebar_theme 直接設定就好，這裡什麼都不做"""
        return

    def _show(self):
        if not self.winfo_exists():
            return
        self.update_idletasks()
        p = self.parent
        w = max(self.winfo_reqwidth(), self.winfo_width())
        h = max(self.winfo_reqheight(), self.winfo_height())
        x = p.winfo_rootx() + max(0, (p.winfo_width() - w) // 2)
        y = p.winfo_rooty() + max(0, (p.winfo_height() - h) // 3)
        self.geometry(f"+{x}+{y}")
        titlebar_theme(self)
        try:     # 主視窗全螢幕或「最上層」時，對話框也要在最上層，才不會被蓋住
            top = p.winfo_toplevel()
            if top.attributes("-fullscreen") or top.attributes("-topmost"):
                self.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.deiconify()
        self.attributes("-alpha", 1.0)
        self.lift()
        self.focus_force()
        if self.focus_target is not None:
            self.focus_target.focus_set()
        if self.modal:
            try:
                self.grab_set()
            except tk.TclError:
                pass

    def section(self, title=None, parent=None):
        """一張圓角小卡片，回傳卡片裡面放東西的框"""
        card = ui_card(parent or self.body, on="bg", radius=12)
        card.pack(fill="x", pady=(0, 10))
        if title:
            ui_label(card, title, font=FONTS["sec"]).pack(anchor="w", padx=14, pady=(10, 2))
        inner = ui_frame(card)
        inner.pack(fill="x", padx=14, pady=(2, 12))
        return inner

    def buttons(self, items, parent=None):
        """最下面一排按鈕（由右往左排）：[(文字, 動作, 種類)]"""
        row = ui_frame(parent or self.body, on="bg")
        row.pack(fill="x", pady=(4, 0))
        for text, cmd, kind in reversed(items):
            ui_button(row, text, cmd, kind=kind, on="bg", width=84).pack(side="right",
                                                                          padx=(8, 0))
        return row


class AskString(Dialog):
    """問一行文字（取代 tkinter 內建的輸入框，配上主題色）"""

    def __init__(self, parent, title, prompt, initial=""):
        super().__init__(parent, title)
        self.result = None
        ui_label(self.body, prompt, justify="left", on="bg").pack(anchor="w")
        self.entry = ctk.CTkEntry(self.body, width=380, height=34, font=FONTS["ui"],
                                  corner_radius=10)
        styled(self.entry, "entry", on="bg")
        self.entry.pack(fill="x", pady=(8, 12))
        if initial:
            self.entry.insert(0, initial)
            self.entry.select_range(0, "end")
        self.focus_target = self.entry
        self.buttons([("取消", self.destroy, "btn"), ("確定", self.ok, "btn_primary")])
        self.entry.bind("<Return>", lambda e: self.ok())
        self.wait_window(self)

    def ok(self):
        self.result = self.entry.get()
        self.destroy()


def ask_string(parent, title, prompt, initial=""):
    return AskString(parent, title, prompt, initial).result


# ---------- 更新提示 ----------
class UpdateDialog(Dialog):
    """有新版：顯示版本和更新內容，按「更新」才更新"""

    def __init__(self, parent, item, more=0):
        super().__init__(parent, "有新版")
        self.result = False
        ui_label(self.body, f"{item['name']} 有新版 {item['version']}", font=FONTS["sec"],
                 on="bg").pack(anchor="w")
        if item["kind"] == "core":
            ui_label(self.body, f"目前是 {APP_VERSION}。按「更新」會下載新版，裝好後自動重新開啟。",
                     kind="muted", font=FONTS["small"], on="bg").pack(anchor="w", pady=(2, 8))
        else:
            ui_label(self.body, "按「更新」會下載新版並安裝，裝好後重新開啟 XuanFrame 就會生效。",
                     kind="muted", font=FONTS["small"], on="bg").pack(anchor="w", pady=(2, 8))
        box = ctk.CTkTextbox(self.body, width=460, height=200, font=FONTS["small"],
                             corner_radius=10, wrap="word", border_width=1,
                             fg_color=T["card"], border_color=T["bd"], text_color=T["tx"],
                             bg_color=T["bg"])
        box.insert("1.0", item["notes"])
        box.configure(state="disabled")
        box.pack(fill="both", expand=True)
        if more:
            ui_label(self.body, "外掛的新版會在主程式更新後接著提醒。", kind="muted",
                     font=FONTS["small"], on="bg").pack(anchor="w", pady=(6, 0))
        self.buttons([("之後再說", self.destroy, "btn"), ("更新", self.ok, "btn_primary")])
        self.wait_window(self)

    def ok(self):
        self.result = True
        self.destroy()


# ---------- 錯誤視窗（白話說明 + 可以展開詳細訊息） ----------
class ErrorDialog(Dialog):
    def __init__(self, parent, title, headline, explain, detail="", action=None):
        """action：(按鈕文字, 動作)，例如「重試」"""
        super().__init__(parent, title)
        ui_label(self.body, headline, font=FONTS["sec"], on="bg",
                 text_color=T["danger"]).pack(anchor="w")
        ui_label(self.body, explain, wraplength=460, justify="left", on="bg").pack(
            anchor="w", pady=(6, 0))
        self.detail = detail
        self.detail_box = ctk.CTkTextbox(self.body, width=520, height=170, font=FONTS["mono_s"],
                                         corner_radius=10, border_width=1, wrap="word")
        styled(self.detail_box, "textbox", on="bg")
        self.detail_box.insert("1.0", detail or "（沒有其他訊息）")
        self.detail_box.configure(state="disabled")
        self.btns = ui_frame(self.body, on="bg")
        self.btns.pack(fill="x", pady=(14, 0))
        self.toggle_btn = ui_button(self.btns, "顯示詳細訊息", self.toggle, on="bg")
        self.toggle_btn.pack(side="left")
        ui_button(self.btns, "複製訊息", self.copy, on="bg").pack(side="left", padx=6)
        ui_button(self.btns, "確定", self.destroy, kind="btn_primary", on="bg",
                  width=72).pack(side="right")
        if action:
            text, cmd = action
            ui_button(self.btns, text, lambda: (self.destroy(), cmd()), kind="btn_primary",
                      on="bg").pack(side="right", padx=6)
        self.shown = False
        self.bind("<Return>", lambda e: self.destroy())

    def toggle(self):
        self.shown = not self.shown
        if self.shown:
            self.detail_box.pack(fill="both", expand=True, pady=(10, 0), before=self.btns)
            self.toggle_btn.configure(text="隱藏詳細訊息")
        else:
            self.detail_box.pack_forget()
            self.toggle_btn.configure(text="顯示詳細訊息")

    def copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.detail or "")


# ---------- 時間軸（獨立的框，含時間尺、▼ 書籤、[ ] 片段框、已緩衝範圍、捲動條） ----------
class Timeline(tk.Canvas):
    # 以下尺寸是「100% 縮放」時的大小，會乘上螢幕縮放比例
    PAD = 14               # 框內左右留白
    HEIGHT = 92
    STAR_Y = 9             # ▼ 的中心（在框的外面，比較好點）
    STAR_R = 7
    BOX_Y = (22, 71)       # 時間軸框的上下緣
    CLIP_Y = (27, 47)      # [ ] 藍框的上下緣
    TRACK_Y = (34, 40)     # 進度條
    RULER_Y = 50           # 時間尺從這裡往下畫
    SB_Y = (78, 86)        # 捲動條
    SB_LABEL_W = 54        # 捲動條右邊顯示倍率的寬度
    GRAB = 6               # 滑鼠離 [ ] 幾個像素以內算抓到
    ARM = 7                # [ ] 上下短邊的長度
    MIN_VIEW = 0.05        # 最多放大到整條時間軸只顯示 0.05 秒
    ROW2 = 20              # 書籤太擠時，標籤多出來的上面那一層有多高
    # 多出上面那層時，這些位置要整個往下移
    LIFTED = ("HEIGHT", "STAR_Y", "BOX_Y", "CLIP_Y", "TRACK_Y", "RULER_Y", "SB_Y")

    def __init__(self, master, app, bg, scale=1.0):
        # 依照螢幕縮放比例放大所有尺寸
        self.scale = scale
        self.lift = 0          # 目前往下移了多少（0 = 沒有上面那層）
        for name in ("PAD", "HEIGHT", "STAR_Y", "STAR_R", "BOX_Y", "CLIP_Y", "TRACK_Y",
                     "RULER_Y", "SB_Y", "SB_LABEL_W", "GRAB", "ARM", "ROW2"):
            v = getattr(Timeline, name)
            setattr(self, name, tuple(round(x * scale) for x in v) if isinstance(v, tuple)
                    else round(v * scale))
        super().__init__(master, height=self.HEIGHT, highlightthickness=0, bg=bg,
                         cursor="hand2")
        self.app = app
        self.duration = 0.0
        self.pos = 0.0
        self.marks = []        # 我的書籤（紅色 ▼）
        self.site_marks = []   # 影片本身的章節（藍色 ▼）
        self.ranges = []       # 已緩衝的範圍 [(開始, 結束)]
        self.clip_a = None
        self.clip_b = None
        self.view_start = 0.0
        self.view_len = 0.0    # 0 = 顯示整部影片
        self.drag = None       # 正在拖曳的東西："seek"、"mark"、"a"、"b"、"sb"
        self.drag_mark = None
        self.press_x = 0
        self.bubbles = []      # 書籤氣泡：[(x0, y0, x1, y1, (書籤, 是不是章節), 標籤)]，照畫的順序
        self.mark_tag = {}     # id(書籤) → 那個 ▼ 和氣泡共用的畫布標籤
        self.raised = None     # 滑鼠指到、拉到最上面的那個書籤（id）
        self.sb_x0 = 0
        self.sb_s0 = 0.0
        self.tip = Tooltip(app.root)
        self.ruler_font = tkfont.Font(family="Consolas", size=8)
        self.zoom_font = tkfont.Font(family="Consolas", size=9)
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<Motion>", self.on_motion)
        self.bind("<Leave>", lambda e: (self.tip.hide(), self.app.preview_hide(),
                                        self.raise_mark(None)))
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Shift-MouseWheel>", self.on_shift_wheel)

    def show_marks(self):
        return self.app.mod("bookmark")

    def show_clip(self):
        return self.app.mod("clip")

    def show_bubbles(self):
        return self.show_marks() and bool(self.app.settings.get("mark_bubble", True))

    def bubble_text(self, m):
        """氣泡上的字：備註（太長截斷），沒寫備註就顯示時間"""
        note = " ".join((m.get("note") or "").split())
        if not note:
            t = int(m["time"])
            h, rem = divmod(t, 3600)
            return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"
        n = int(self.app.settings.get("mark_bubble_chars", 8))
        return note if len(note) <= n else note[:n] + "…"

    @staticmethod
    def mark_colors(site, main=None):
        """書籤（預設紅，可以換色）/ 章節（藍）的顏色：主色、標籤底、標籤框、標籤字、陰影、亮線"""
        main = C_SITE if site else (main or C_STAR)
        card, dark = T["card"], T.get("dark")
        if dark:
            bg = _mix(main, card, 0.72)
            return dict(main=main, bg=bg, line=_mix(main, card, 0.35),
                        text=_mix(main, "#ffffff", 0.55), shadow=_mix(card, "#000000", 0.45),
                        shine=_mix(bg, "#ffffff", 0.18))
        bg = _mix(main, card, 0.86)
        return dict(main=main, bg=bg, line=_mix(main, card, 0.5),
                    text=_mix(main, "#000000", 0.42), shadow=_mix(bg, "#000000", 0.13),
                    shine="#ffffff")

    def fit_text(self, text, room):
        """字放不下 room 寬就縮短加「…」；連一個字都放不下回傳空字串"""
        font = FONTS["tk9"]
        if font.measure(text) <= room:
            return text
        body = text.rstrip("…")
        while body:
            body = body[:-1]
            if font.measure(body + "…") <= room:
                return body + "…" if body else ""
        return ""

    def set_top_row(self, on):
        """書籤標籤要不要多上面那一層：要的話整個時間軸往下移一層（高度也跟著變）"""
        dy = self.ROW2 if on else 0
        if dy == self.lift:
            return
        self.lift = dy
        for name in self.LIFTED:
            v = getattr(Timeline, name)
            setattr(self, name, tuple(round(x * self.scale) + dy for x in v)
                    if isinstance(v, tuple) else round(v * self.scale) + dy)
        self.configure(height=self.HEIGHT)

    def bubble_sizes(self):
        font = FONTS["tk9"]
        return font, max(4, round(self.STAR_R * 0.7)), self.STAR_R + 2

    def upper_rows(self, pts):
        """pts：[(x, 書籤)]。下面那層放不下完整備註的書籤，標籤改放上面那層。
        回傳 {id(書籤): (上面那層標籤的左邊 x, 最多畫到哪裡)}。
        上面那層被前一個佔走時，前一個縮短讓出位置（至少留一個字）；連這樣都放不下就留在下面"""
        font, pad, gap = self.bubble_sizes()
        r = self.STAR_R
        right_end = self.winfo_width() - 3
        least = font.measure("字…") + 2 * pad      # 一個標籤最少要這麼寬
        pts = sorted(pts, key=lambda v: v[0])
        up, prev, used = {}, None, -1e9           # used：上面那層已經畫到哪裡
        for k, (x, m) in enumerate(pts):
            if k + 1 >= len(pts):
                break                 # 最後一個：右邊沒有別的書籤，照原本的畫法
            nxt = pts[k + 1][0]
            w = font.measure(self.bubble_text(m)) + 2 * pad
            if x + gap + w <= nxt - gap:
                continue              # 下面放得下
            x0 = min(x - r, right_end - w)
            if x0 < used + 4:         # 跟前一個重疊
                if nxt - gap - (x + gap) - 2 * pad >= least:
                    continue          # 下面還放得下幾個字：留在下面（縮短），上面那個保持完整
                if prev is None or x0 - 4 - up[prev][0] < least:
                    continue          # 真的太擠：只留水滴，滑鼠指到才展開
                # 前一個縮短讓出位置
                up[prev] = (up[prev][0], x0 - 4)
            up[id(m)] = (x0, right_end)
            prev, used = id(m), x0 + w
        return up

    def draw_bubble(self, mx, m, col, tag, left_x, right_x, full=False, up=None):
        """▼ 旁邊的淡色小標籤（右邊放不下就放左邊）。
        left_x / right_x：左右兩邊下一個書籤的位置，標籤只畫到那裡（full=True 時完整畫出）。
        up：放在上面那層時，(標籤的左邊 x, 最多畫到哪裡)。
        回傳標籤的範圍，沒畫（太擠）回傳 None"""
        font, pad, gap = self.bubble_sizes()
        text = self.bubble_text(m)
        S = self.STAR_R / 7
        r = self.STAR_R
        w = font.measure(text) + 2 * pad
        yc = self.STAR_Y - (self.ROW2 if up is not None else 0)
        y0, y1 = max(0, yc - r - 2), yc + r + 2
        x0 = mx + gap
        if up is not None:                           # 上面那層：從水滴正上方開始往右畫
            x0, limit = up
            if full:                                 # 滑鼠指到：完整畫出，右邊放不下就往左挪
                x0 = max(3, min(x0, self.winfo_width() - 3 - w))
            else:
                text = self.fit_text(text, limit - x0 - 2 * pad)
                if not text:
                    return None
                w = font.measure(text) + 2 * pad
            self.create_line(mx, y1, mx, self.STAR_Y - r * 0.8, fill=col["line"],
                             width=max(1, round(S)), tags=(tag,))
        elif x0 + w > self.winfo_width() - 3:
            x0 = mx - gap - w
            if not full and left_x is not None:      # 往左畫：只畫到左邊那個書籤的右邊
                room = mx - gap - (left_x + gap) - 2 * pad
                text = self.fit_text(text, room)
                if not text:
                    return None
                w = font.measure(text) + 2 * pad
                x0 = mx - gap - w
        elif not full and right_x is not None:       # 往右畫：只畫到右邊那個書籤的左邊
            room = right_x - gap - x0 - 2 * pad
            text = self.fit_text(text, room)
            if not text:
                return None
            w = font.measure(text) + 2 * pad
        x1 = x0 + w
        rr = max(3, round(5 * S))
        sh = max(1, round(1.5 * S))
        self.round_rect(x0 + 1, y0 + sh, x1 + 1, y1 + sh, rr, fill=col["shadow"], outline="",
                        tags=(tag,))
        self.round_rect(x0, y0, x1, y1, rr, fill=col["bg"], outline=col["line"], tags=(tag,))
        self.create_line(x0 + rr, y0 + 1.5, x1 - rr, y0 + 1.5, fill=col["shine"],
                         width=max(1, round(S)), tags=(tag,))
        self.create_text(x0 + pad, (y0 + y1) / 2, text=text, anchor="w", fill=col["text"],
                         font=font, tags=(tag,))
        return x0, y0, x1, y1

    def drop(self, cx, cy, col, tag):
        """書籤記號：圓角水滴（像地圖定位點），尖端朝下指著時間點"""
        r = self.STAR_R * 0.82
        hy = cy - r * 0.15
        tip = hy + r * 2.05
        pts = []
        for a in range(-38, 219, 12):
            rad = math.radians(a)
            pts += [cx + r * math.cos(rad), hy - r * math.sin(rad)]
        pts += [cx, tip]
        ring = T["card"]
        self.create_polygon(pts, fill=col["main"], outline=ring,
                            width=max(1, round(self.STAR_R / 5)), joinstyle="round",
                            tags=(tag,))
        d = r * 0.36
        self.create_oval(cx - d, hy - d, cx + d, hy + d, fill=ring, outline="", tags=(tag,))
        return tip

    def raise_mark(self, mark):
        """滑鼠指到的書籤：標籤完整展開、拉到最上面；移開就縮回去"""
        key = id(mark[0]) if mark else None
        if key == self.raised:
            return
        self.raised = key
        if self.bubbles or key is None:
            self.redraw()
        else:
            tag = self.mark_tag.get(key)
            if tag:
                self.tag_raise(tag)

    def bubble_at(self, x, y):
        """滑鼠指到哪個氣泡（最上面的優先）"""
        hits = [b for b in self.bubbles if b[0] <= x <= b[2] and b[1] <= y <= b[3]]
        if not hits:
            return None
        for b in hits:
            if id(b[4][0]) == self.raised:
                return b[4]
        return hits[-1][4]

    def all_marks(self):
        """[(書籤, 是不是影片章節)]"""
        return [(m, False) for m in self.marks] + [(m, True) for m in self.site_marks]

    # ----- 目前畫面顯示的時間範圍 -----
    def view(self):
        """回傳（畫面最左邊的時間, 畫面顯示幾秒）"""
        d = self.duration
        if not d:
            return 0.0, 1.0
        if self.view_len <= 0 or self.view_len >= d:
            return 0.0, d
        return max(0.0, min(self.view_start, d - self.view_len)), self.view_len

    def zoomed(self):
        return bool(self.duration) and 0 < self.view_len < self.duration

    def zoom_factor(self):
        return self.duration / self.view()[1] if self.duration else 1.0

    def set_view(self, start, length):
        d = self.duration
        if not d:
            return
        if length >= d:
            self.view_start, self.view_len = 0.0, 0.0
        else:
            self.view_len = max(self.MIN_VIEW, length)
            self.view_start = max(0.0, min(start, d - self.view_len))
        self.redraw()

    def zoom(self, factor, center=None):
        """factor < 1 放大、> 1 縮小；center 是縮放時固定不動的時間點"""
        if not self.duration:
            return
        s, L = self.view()
        if center is None:
            center = self.pos if s <= self.pos <= s + L else s + L / 2
        new_len = max(self.MIN_VIEW, min(self.duration, L * factor))
        frac = (center - s) / L
        self.set_view(center - frac * new_len, new_len)
        self.app.on_zoom()

    def zoom_all(self):
        self.set_view(0, self.duration)
        self.app.on_zoom()

    # ----- 座標換算 -----
    def inner_w(self):
        return max(1, self.winfo_width() - 2 * self.PAD)

    def x_of(self, t):
        s, L = self.view()
        return self.PAD + (t - s) / L * self.inner_w()

    def t_of(self, x):
        s, L = self.view()
        return s + max(0.0, min(1.0, (x - self.PAD) / self.inner_w())) * L

    def clamp_x(self, x):
        return max(self.PAD, min(self.winfo_width() - self.PAD, x))

    def on_screen(self, x):
        return self.PAD - 1 <= x <= self.winfo_width() - self.PAD + 1

    def sb_range(self):
        return self.PAD, max(self.PAD + 20, self.winfo_width() - self.PAD)

    def thumb_range(self):
        x0, x1 = self.sb_range()
        if not self.duration:
            return x0, x1
        s, L = self.view()
        tx0 = x0 + s / self.duration * (x1 - x0)
        tx1 = x0 + (s + L) / self.duration * (x1 - x0)
        min_w = 2 * self.GRAB
        if tx1 - tx0 < min_w:  # 太細抓不到
            mid = (tx0 + tx1) / 2
            tx0, tx1 = max(x0, mid - min_w / 2), min(x1, mid + min_w / 2)
        return tx0, tx1

    def mark_near(self, x):
        """回傳 (書籤, 是不是影片章節)；我的書籤優先"""
        best, best_d = None, self.STAR_R + 2
        for m, site in self.all_marks():
            d = abs(self.x_of(m["time"]) - x) + (0.5 if site else 0)
            if d <= best_d:
                best, best_d = (m, site), d
        return best

    # ----- 設定資料 -----
    def set_duration(self, d):
        d = d or 0.0
        if abs(d - self.duration) > 0.01:
            self.duration = d
            self.view_start, self.view_len = 0.0, 0.0
            self.redraw()

    def set_marks(self, marks, site_marks=None):
        self.marks = list(marks)
        if site_marks is not None:
            self.site_marks = list(site_marks)
        self.redraw()

    def set_clip(self, a, b):
        self.clip_a, self.clip_b = a, b
        self.redraw()

    def set_ranges(self, ranges):
        ranges = [(round(a, 1), round(b, 1)) for a, b in ranges]
        if ranges != self.ranges:
            self.ranges = ranges
            self.redraw()

    def set_position(self, pos):
        pos = pos or 0.0
        moved = abs(pos - self.pos) > 1e-6
        self.pos = pos
        # 放大時，播放位置跑出畫面就自動翻頁跟上
        if moved and self.drag is None and self.zoomed():
            s, L = self.view()
            if pos < s or pos > s + L:
                self.set_view(pos - L * 0.1, L)
                return
        self.move_head()

    def move_head(self):
        x = self.x_of(self.pos)
        t0, t1 = self.TRACK_Y
        r = self.GRAB
        self.coords("played", self.PAD, t0, self.clamp_x(x), t1)
        if self.on_screen(x):
            self.coords("headline", x, self.BOX_Y[0] + 2, x, self.RULER_Y)
            self.coords("head", x - r, t0 - r / 2, x + r, t1 + r / 2)
            self.itemconfig("headline", state="normal")
            self.itemconfig("head", state="normal")
        else:
            self.itemconfig("headline", state="hidden")
            self.itemconfig("head", state="hidden")
        if self.duration:
            x0, x1 = self.sb_range()
            sx = x0 + min(1.0, self.pos / self.duration) * (x1 - x0)
            self.coords("sbhead", sx, self.SB_Y[0] - 2, sx, self.SB_Y[1] + 2)

    # ----- 繪製 -----
    def round_rect(self, x0, y0, x1, y1, r, **kw):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return self.create_polygon(pts, smooth=True, **kw)

    def redraw(self):
        self.delete("all")
        w = self.winfo_width()
        p = self.PAD
        if w <= 2 * p + 20:
            return
        # 書籤太擠時多一層標籤：照「整部影片」的位置判斷，放大縮小時高度才不會跳來跳去
        up_rows = {}
        if self.duration and self.show_bubbles():
            pts = [(self.x_of(m["time"]), m) for m, _ in self.all_marks()]
            up_rows = self.upper_rows([v for v in pts if self.on_screen(v[0])])
            iw = self.inner_w()
            full = [(p + m["time"] / self.duration * iw, m) for m, _ in self.all_marks()]
            self.set_top_row(bool(up_rows) or bool(self.upper_rows(full)))
        else:
            self.set_top_row(False)
        b0, b1 = self.BOX_Y
        t0, t1 = self.TRACK_Y
        # 時間軸的獨立框
        self.round_rect(2, b0, w - 2, b1, self.ARM + 3, fill=C_PANEL, outline=C_PANEL_LINE)
        self.draw_ruler(w)

        if self.duration and self.show_clip() and \
                self.clip_a is not None and self.clip_b is not None:
            xa, xb = self.clamp_x(self.x_of(self.clip_a)), self.clamp_x(self.x_of(self.clip_b))
            if xb > xa:
                y0, y1 = self.CLIP_Y
                self.create_rectangle(xa, y0, xb, y1, fill=C_CLIP_BG, outline="")

        self.create_rectangle(p, t0, w - p, t1, fill=C_TRACK, outline="")
        if self.duration:   # 已緩衝（可以直接匯出）的範圍
            for a, b in self.ranges:
                xa, xb = self.clamp_x(self.x_of(a)), self.clamp_x(self.x_of(b))
                if xb > xa:
                    self.create_rectangle(xa, t0, xb, t1, fill=C_BUFFER, outline="")
        self.create_rectangle(p, t0, p, t1, fill=C_PLAYED, outline="", tags="played")
        if self.duration and self.show_clip():
            self.draw_clip(w)
        if self.duration and self.show_marks():
            # 書籤：一條豎線從進度條往上穿出框外，尾端是 ▼（影片章節是藍色，先畫在下面）；
            # 旁邊的氣泡寫備註，後面的書籤會蓋住前面的，滑鼠指到的拉到最上面
            self.bubbles, self.mark_tag = [], {}
            bubbles = self.show_bubbles()
            shown = [(self.x_of(m["time"]), m, site) for m, site in self.all_marks()]
            shown = [v for v in shown if self.on_screen(v[0])]
            xs = sorted(v[0] for v in shown)
            lw = max(1, round(self.STAR_R / 5))
            for n, (mx, m, site) in enumerate(sorted(shown, key=lambda v: not v[2])):
                col = self.mark_colors(site, None if site else mark_color(m))
                tag = f"mk{n}"
                self.mark_tag[id(m)] = tag
                self.create_line(mx, self.STAR_Y + self.STAR_R, mx, t1,
                                 fill=col["main"], width=lw, tags=(tag,))
                if bubbles:
                    right = next((x for x in xs if x > mx + 0.5), None)
                    left = next((x for x in reversed(xs) if x < mx - 0.5), None)
                    box = self.draw_bubble(mx, m, col, tag, left, right,
                                           full=(id(m) == self.raised), up=up_rows.get(id(m)))
                    if box:
                        self.bubbles.append((*box, (m, site), tag))
                self.drop(mx, self.STAR_Y, col, tag)
            if self.raised in self.mark_tag:
                self.tag_raise(self.mark_tag[self.raised])
        if self.duration and self.show_clip():
            self.draw_clip_flags()

        self.create_line(0, 0, 0, 0, fill=C_HEAD, width=2, tags="headline")
        self.create_oval(0, 0, 0, 0, fill="white", outline=C_HEAD, width=2, tags="head")
        self.draw_scrollbar(w)
        self.move_head()

    def draw_clip(self, w):
        """[ 和 ] 本身就是藍框的左右兩邊；豎線正好壓在切點的時間上，
        上下兩條線把它們連起來，合起來就是一個完整的框"""
        b0, b1 = self.CLIP_Y
        arm = self.ARM
        lo, hi = self.PAD, w - self.PAD
        xa = self.x_of(self.clip_a) if self.clip_a is not None else None
        xb = self.x_of(self.clip_b) if self.clip_b is not None else None
        if xa is not None and xb is not None:
            left, right = max(lo, xa), min(hi, xb)
            if right > left:
                for y in (b0, b1):
                    self.create_line(left, y, right, y, fill=C_CLIP, width=1)
        if xa is not None and self.on_screen(xa):
            self.create_line(xa + arm, b0, xa, b0, xa, b1, xa + arm, b1,
                             fill=C_CLIP, width=3, joinstyle="miter")
        if xb is not None and self.on_screen(xb):
            self.create_line(xb - arm, b0, xb, b0, xb, b1, xb - arm, b1,
                             fill=C_CLIP, width=3, joinstyle="miter")

    def flag_box(self, which):
        """框上方起點 / 終點小旗子的範圍 (x0, x1, 旗桿的 x)；不在畫面上就回傳 None"""
        t = self.clip_a if which == "a" else self.clip_b
        if t is None:
            return None
        x = self.x_of(t)
        if not self.on_screen(x):
            return None
        fw = self.STAR_R * 1.7
        return (x, x + fw, x) if which == "a" else (x - fw, x, x)

    def draw_clip_flags(self):
        """跟書籤 ▼ 一樣標在框上方：起點的旗子朝右、終點的旗子朝左，旗桿往下接到 [ ]"""
        r = self.STAR_R
        top = self.STAR_Y - r * 0.75
        for which in ("a", "b"):
            box = self.flag_box(which)
            if box is None:
                continue
            x0, x1, x = box
            tip = x1 if which == "a" else x0
            self.create_line(x, top, x, self.CLIP_Y[0], fill=C_CLIP, width=2)
            self.create_polygon(x, top, tip, top + r * 0.85, x, top + r * 1.7,
                                fill=C_CLIP, outline=C_CLIP, joinstyle="round")

    def flag_near(self, x):
        """滑鼠在框上方時，指到哪一面旗子：'a'、'b' 或 None"""
        best, best_d = None, None
        for which in ("a", "b"):
            box = self.flag_box(which)
            if box and box[0] - 3 <= x <= box[1] + 3:
                d = abs((box[0] + box[1]) / 2 - x)
                if best_d is None or d < best_d:
                    best, best_d = which, d
        return best, best_d

    def draw_ruler(self, w):
        y = self.RULER_Y
        self.create_line(self.PAD, y, w - self.PAD, y, fill=C_RULER)
        if not self.duration:
            return
        s, L = self.view()
        px_per_sec = self.inner_w() / L
        label_gap = self.ruler_font.measure("0:00:00.000") * 0.9
        # 有文字的大刻度：間隔要夠寬，文字才不會擠在一起
        major = next((st for st in TICK_STEPS if st * px_per_sec >= label_gap), TICK_STEPS[-1])
        # 沒文字的小刻度：能整除大刻度、而且間隔夠寬的最細刻度
        minor = major
        for st in TICK_STEPS:
            if st >= major:
                break
            ratio = major / st
            if st * px_per_sec >= self.GRAB and abs(ratio - round(ratio)) < 1e-6:
                minor = st
                break
        per = max(1, round(major / minor))
        k0 = math.ceil(s / minor - 1e-9)
        k1 = math.floor((s + L) / minor + 1e-9)
        big, small = self.ARM, max(3, self.ARM // 2)
        for k in range(k0, k1 + 1):
            t = k * minor
            x = self.x_of(t)
            if k % per == 0:
                self.create_line(x, y, x, y + big, fill=C_RULER_TEXT)
                text = ruler_label(t, major, self.duration)
                # 最左、最右的文字往內推一點，才不會超出框
                half = self.ruler_font.measure(text) / 2 + 1
                tx = min(max(x, half + 6), w - half - 6)
                self.create_text(tx, y + big + 1, text=text, anchor="n", fill=C_RULER_TEXT,
                                 font=self.ruler_font)
            else:
                self.create_line(x, y, x, y + small, fill=C_RULER)

    def draw_scrollbar(self, w):
        """框下方的捲動條：深色那段 = 目前畫面顯示的範圍，可以拖曳（放大倍率顯示在時間卡）"""
        x0, x1 = self.sb_range()
        y0, y1 = self.SB_Y
        r = max(2, (y1 - y0) // 2)
        self.round_rect(x0, y0, x1, y1, r, fill=C_SB, outline="")
        if self.duration:
            tx0, tx1 = self.thumb_range()
            self.round_rect(tx0, y0, tx1, y1, r, fill=C_SB_THUMB, outline="", tags="thumb")
        self.create_line(0, 0, 0, 0, fill=C_HEAD, width=2, tags="sbhead")

    # ----- 滑鼠 -----
    def hit(self, x, y):
        """滑鼠指到什麼：'a'（起點 [）、'b'（終點 ]）、'mark'（▼）、'sb'（捲動條）、'ruler' 或 None"""
        if not self.duration:
            return None, None
        if y >= self.SB_Y[0] - 4:
            return "sb", None
        if y <= self.BOX_Y[0] + 1:
            flag, fd = self.flag_near(x) if self.show_clip() else (None, None)
            m = self.mark_near(x) if self.show_marks() else None
            if self.bubbles:     # 氣泡上（▼ 本身優先，才不會被旁邊的氣泡搶走）
                b = self.bubble_at(x, y)
                if b and not (m and m[0] is not b[0] and
                              abs(self.x_of(m[0]["time"]) - x) <= self.STAR_R):
                    m = b
            if flag and m:   # 旗子跟書籤疊在一起：看滑鼠比較靠近哪個
                if abs(self.x_of(m[0]["time"]) - x) < fd:
                    flag = None
            if flag:   # 旗子只能點（跳過去），不能拖；要調整就拖框裡的 [ ]
                return "flag", flag
            if m:
                return "mark", m
            return None, None
        if self.show_clip():
            near = []
            for which, t in (("a", self.clip_a), ("b", self.clip_b)):
                if t is not None and self.on_screen(self.x_of(t)):
                    d = abs(self.x_of(t) - x)
                    if d <= self.GRAB:
                        near.append((d, which))
            if len(near) == 2 and abs(near[0][0] - near[1][0]) < 1:
                # [ ] 疊在一起時：滑鼠在右邊抓 ]，在左邊抓 [
                return ("b" if x >= self.x_of(self.clip_a) else "a"), None
            if near:
                return min(near)[1], None
        if y >= self.RULER_Y - 2:
            return "ruler", None
        return None, None

    def tip_text(self, kind, mark, x):
        if kind == "a":
            return f"起點 [ {fmt_time(self.clip_a)}\n可以左右拖曳調整"
        if kind == "b":
            return f"終點 ] {fmt_time(self.clip_b)}\n可以左右拖曳調整"
        if kind == "flag":
            name, t = ("起點 [", self.clip_a) if mark == "a" else ("終點 ]", self.clip_b)
            return f"{name} {fmt_time(t)}\n點一下跳到這裡（要調整請拖時間軸裡的 [ ]）"
        if kind == "mark":
            m, site = mark
            title = self.app.chapter_label() if site else "書籤"
            return f"▼ {title} {fmt_time(m['time'])}\n{m['note'] or '（沒有備註）'}"
        if kind == "sb":
            return f"放大 {self.zoom_factor():.1f} 倍\n拖曳可以左右移動"
        t = self.t_of(x)
        text = fmt_time(t)
        if self.ranges and any(a <= t <= b for a, b in self.ranges):
            text += "（已緩衝）"
        if kind == "ruler":
            text += "\n滾輪可以縮放"
        return text

    def on_motion(self, e):
        if self.drag:
            return
        if not self.duration:
            self.app.preview_hide()
            return self.tip.hide()
        kind, mark = self.hit(e.x, e.y)
        self.raise_mark(mark if kind == "mark" else None)
        if kind in ("a", "b") or (kind == "sb" and self.zoomed()):
            self.config(cursor="sb_h_double_arrow")
        else:
            self.config(cursor="hand2")
        if kind is None and e.y <= self.BOX_Y[0]:
            self.app.preview_hide()
            return self.tip.hide()
        # 一般的時間軸位置：有預覽圖就顯示預覽圖（含時間），不用另外的提示
        if kind in (None, "ruler") and self.app.preview_hover(
                e.x_root, self.winfo_rooty(), max(0.0, min(self.duration, self.t_of(e.x)))):
            return self.tip.hide()
        self.app.preview_hide()
        self.tip.show(e.x_root, e.y_root, self.tip_text(kind, mark, e.x))

    def on_press(self, e):
        if not self.duration:
            return
        self.app.preview_hide()
        kind, mark = self.hit(e.x, e.y)
        if kind == "sb":
            if not self.zoomed():
                return
            tx0, tx1 = self.thumb_range()
            if not (tx0 <= e.x <= tx1):
                # 點在捲動條空白處：直接把畫面移到那裡
                x0, x1 = self.sb_range()
                t = (e.x - x0) / (x1 - x0) * self.duration
                L = self.view()[1]
                self.set_view(t - L / 2, L)
            self.drag, self.sb_x0, self.sb_s0 = "sb", e.x, self.view()[0]
            return
        if kind is None and e.y <= self.BOX_Y[0]:
            return  # 框上方的空白處，不做事
        if kind == "flag":   # 點旗子：直接跳到起點 / 終點
            self.tip.hide()
            self.app.seek_to(self.clip_a if mark == "a" else self.clip_b)
            self.app.root.focus_set()
            return
        if kind in ("a", "b"):
            self.drag = kind
        elif kind == "mark":
            self.drag, self.drag_mark, self.press_x = "mark", mark, e.x
        else:
            self.drag = "seek"
        self.on_drag(e)

    def on_drag(self, e):
        if not self.drag:
            return
        if self.drag == "sb":
            x0, x1 = self.sb_range()
            L = self.view()[1]
            self.set_view(self.sb_s0 + (e.x - self.sb_x0) / (x1 - x0) * self.duration, L)
            return
        if self.drag == "mark" and abs(self.press_x - e.x) > 9:
            self.drag = "seek"  # 拖離書籤就當一般拖曳
        if self.drag in ("a", "b"):
            t = self.app.drag_clip(self.drag, self.t_of(e.x))
            tip = self.tip_text(self.drag, None, e.x)
        elif self.drag == "mark":
            t = self.drag_mark[0]["time"]
            tip = self.tip_text("mark", self.drag_mark, e.x)
        else:
            t = self.t_of(e.x)
            tip = fmt_time(t)
        self.pos = t
        self.move_head()
        self.app.show_time(t)
        self.app.preview_seek(t)
        self.tip.show(e.x_root, e.y_root, tip)

    def on_release(self, e):
        if not self.drag:
            return
        kind, self.drag = self.drag, None
        if kind == "sb":
            pass
        elif kind == "a":
            self.app.seek_to(self.clip_a)
        elif kind == "b":
            self.app.seek_to(self.clip_b)
        elif kind == "mark":
            self.app.seek_to(self.drag_mark[0]["time"])
        else:
            self.app.seek_to(self.t_of(e.x))
        self.drag_mark = None
        self.app.root.focus_set()

    def on_wheel(self, e):
        if not self.duration:
            return "break"
        if e.y >= self.SB_Y[0] - 4:  # 在捲動條上滾 = 左右移動
            return self.on_shift_wheel(e)
        self.zoom(0.8 if e.delta > 0 else 1.25, self.t_of(e.x))
        kind, mark = self.hit(e.x, e.y)
        self.tip.show(e.x_root, e.y_root, self.tip_text(kind, mark if kind == "flag" else None, e.x))
        return "break"

    def on_shift_wheel(self, e):
        if self.zoomed():
            s, L = self.view()
            self.set_view(s + (-L if e.delta > 0 else L) * 0.15, L)
        return "break"


# ---------- 匯出設定視窗 ----------
MODE_NAMES = {"fast": "快速", "precise": "精準", "gif": "GIF"}
MODE_DESC = {
    "fast": "不重新壓縮，幾秒完成、畫質不變（起點可能提早 1~2 秒）",
    "precise": "重新壓縮，時間點準確，可以改解析度",
    "gif": "GIF 動圖：沒有聲音，字幕要勾「把字幕放進畫面」才會有，適合短片段（建議 10 秒以內）",
}


class ExportPanel:
    """匯出選項（輸出方式、格式、解析度、一起放進去的東西），可以放在任何視窗裡"""

    def __init__(self, dlg, parent, src_size, modes, formats, info="", extras=None,
                 default_ext=None):
        """src_size：影片畫面的（寬, 高）；沒有畫面（例如音樂檔）就傳 None
        modes：可以選的輸出方式（"fast"、"precise"、"gif"）
        formats：{輸出方式: [(顯示名稱, 副檔名)]}
        extras：[(代號, 文字, 可不可以選, 預設打勾)]，例如書籤章節、字幕"""
        self.has_video = bool(src_size)
        self.formats = formats
        self.default_ext = default_ext
        short = min(src_size) if self.has_video else None
        if not self.has_video:
            modes = [m for m in modes if m != "gif"]

        if info:
            ui_label(parent, info, kind="muted", wraplength=520, justify="left",
                     on="bg").pack(anchor="w", pady=(0, 10))

        box = dlg.section("輸出方式", parent=parent)
        row = ui_frame(box)
        row.pack(fill="x")
        names = [MODE_NAMES[m] for m in modes]
        self.modes = dict(zip(names, modes))
        self.mode_pill = Pill(row, names, names[0], command=lambda v: self.update_state())
        self.mode_pill.pack(side="left")
        self.mode_desc = ui_label(box, "", kind="muted", font=FONTS["small"], wraplength=480,
                                  justify="left")
        self.mode_desc.pack(anchor="w", pady=(6, 0))

        grid = ui_frame(box)
        grid.pack(anchor="w", pady=(10, 0))
        ui_label(grid, "檔案格式").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.fmt_box = ui_frame(grid)
        self.fmt_box.grid(row=0, column=1, columnspan=2, sticky="w")
        self.fmt_pill = None
        self._fmt_mode = None
        ui_label(grid, "解析度").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(8, 0))
        self.res_items = [(n, h) for n, h in RESOLUTIONS
                          if h is None or not short or h <= short]
        self.res = ui_option(grid, [n for n, _ in self.res_items], self.res_items[0][0],
                             width=150)
        self.res.grid(row=1, column=1, sticky="w", pady=(8, 0))
        src_text = f"原始 {src_size[0]}x{src_size[1]}" if self.has_video else "沒有畫面"
        ui_label(grid, src_text, kind="muted", font=FONTS["small"]).grid(
            row=1, column=2, sticky="w", padx=8, pady=(8, 0))
        self.fps = None
        if "gif" in modes:
            ui_label(grid, "GIF 每秒張數").grid(row=2, column=0, sticky="w", padx=(0, 10),
                                             pady=(8, 0))
            self.fps = ui_option(grid, ["8", "10", "12", "15", "20", "24"], "12", width=150)
            self.fps.grid(row=2, column=1, sticky="w", pady=(8, 0))

        self.extra_boxes = {}
        self.extra_ok = {}       # 一開始就能不能選（例如沒有字幕就不能放進畫面）
        if extras:
            box = dlg.section("一起放進去", parent=parent)
            for key, text, enabled, default in extras:
                cb = ui_check(box, text, enabled and default, enabled,
                              command=self.update_state)
                cb.pack(anchor="w", pady=3)
                self.extra_boxes[key] = cb
                self.extra_ok[key] = enabled

        self.hint = ui_label(parent, "", kind="accent", font=FONTS["small"], wraplength=520,
                             justify="left", on="bg")
        self.hint.pack(anchor="w", pady=(0, 6))
        # 要改畫面（畫面調整、框選）的話，預設用精準模式（快速模式不重新壓縮，改不了畫面）
        if any(k in VIEW_EXTRAS for k in self.extra_boxes) and "precise" in modes:
            self.mode_pill.set(MODE_NAMES["precise"])
        self.update_state()

    def mode(self):
        return self.modes[self.mode_pill.get()]

    def ext(self):
        items = self.formats.get(self.mode(), [])
        names = dict(items)
        if self.fmt_pill is not None and self.fmt_pill.get() in names:
            return names[self.fmt_pill.get()]
        return items[0][1] if items else ".mp4"

    def rebuild_formats(self):
        items = self.formats.get(self.mode(), [])
        cur = self.ext() if self.fmt_pill is not None else self.default_ext
        if self.fmt_pill is not None:
            self.fmt_pill.destroy()
        names = [n for n, _ in items]
        pick = next((n for n, e in items if e == cur), names[0] if names else None)
        self.fmt_pill = Pill(self.fmt_box, names, pick, command=lambda v: self.update_state())
        self.fmt_pill.pack(side="left")
        self._fmt_mode = self.mode()

    def update_state(self):
        mode = self.mode()
        if self._fmt_mode != mode:
            self.rebuild_formats()
        ext = self.ext()
        self.mode_desc.configure(text=MODE_DESC[mode])
        audio_out = ext in AUDIO_EXTS
        self.res.configure(state="normal" if self.has_video and mode != "fast" and not audio_out
                           else "disabled")
        if self.fps is not None:
            self.fps.configure(state="normal" if mode == "gif" else "disabled")
        hints = []
        if not self.has_video:
            hints.append("音樂檔沒有畫面，所以不能選 GIF，也不能改解析度。")
        elif mode == "fast":
            self.res.set(self.res_items[0][0])
            hints.append("快速模式不重新壓縮，所以不能改解析度。")
        elif mode == "gif":
            names = [n for n, _ in self.res_items]
            if self.res.get() == names[0] and "480p" in names:
                self.res.set("480p")   # GIF 預設 480p，檔案才不會太大
            hints.append("GIF 檔案通常很大，解析度和張數越低，檔案越小。")
        burn_cb = self.extra_boxes.get("burn")
        burn_on = bool(burn_cb is not None and self.extra_ok["burn"] and mode != "fast"
                       and not audio_out and burn_cb.get())
        for key, cb in self.extra_boxes.items():
            if key == "burn" and self.extra_ok[key]:
                cb.configure(state="disabled" if mode == "fast" or audio_out else "normal")
                if mode == "fast" and not audio_out and cb.get():
                    hints.append("快速模式不重新壓縮，所以不能把字幕放進畫面（要放請選「精準」或 GIF）。")
            if key == "subs":
                if self.extra_ok[key]:     # 沒有字幕的話一直不能選
                    cb.configure(state="disabled" if mode == "gif" or audio_out or burn_on
                                 else "normal")
                if burn_on and mode != "gif" and self.extra_ok[key]:
                    hints.append("字幕會直接畫在畫面上，所以不再另外放可以開關的字幕軌。")
            elif key in TRACK_EXTRAS:
                cb.configure(state="disabled" if mode == "gif" or audio_out else "normal")
            if key in VIEW_EXTRAS:
                cb.configure(state="disabled" if mode == "fast" or audio_out else "normal")
                if mode == "fast" and not audio_out and cb.get():
                    hints.append("快速模式不重新壓縮，所以不會套用畫面調整"
                                 + ("和框選" if "crop" in self.extra_boxes else "")
                                 + "（要套用請選「精準」或 GIF）。")
        on = {k: bool(cb.get()) and cb.cget("state") != "disabled"
              for k, cb in self.extra_boxes.items()}
        if mode != "gif" and not audio_out:
            if on.get("subs") and ext == ".webm":
                hints.append("WebM 只能放文字字幕，圖片字幕會略過。")
        self.hint.configure(text="\n".join(hints))

    def result(self):
        height = dict(self.res_items).get(self.res.get()) if self.has_video else None
        extras = {k: bool(cb.get()) and cb.cget("state") != "disabled"
                  for k, cb in self.extra_boxes.items()}
        return {"mode": self.mode(), "height": height,
                "fps": int(self.fps.get()) if self.fps is not None else 12,
                "ext": self.ext(), "extras": extras}


class ExportDialog(Dialog):
    """匯出片段的視窗（選項見 ExportPanel）"""

    def __init__(self, parent, title, src_size, modes, formats, info="", extras=None,
                 default_ext=None):
        super().__init__(parent, title)
        self.result = None
        self.panel = ExportPanel(self, self.body, src_size, modes, formats, info, extras,
                                 default_ext)
        self.buttons([("取消", self.destroy, "btn"), ("下一步", self.ok, "btn_primary")])
        self.wait_window(self)

    def ok(self):
        self.result = self.panel.result()
        self.destroy()


def video_formats(has_video):
    if has_video:
        return [("MP4", ".mp4"), ("MKV", ".mkv"), ("WebM", ".webm"), ("MOV", ".mov"),
                ("只要聲音 MP3", ".mp3")]
    return [("MP3", ".mp3"), ("M4A", ".m4a"), ("WAV", ".wav")]


class TabDialog(Dialog):
    """上面有分頁的視窗（匯出整部用）：不能用的分頁變暗，下面寫原因"""

    def __init__(self, parent, title, tabs, current):
        """tabs：[(代號, 名稱, 可不可以用, 不能用的原因, 建立內容的函式(視窗, 框) → 選項物件)]"""
        super().__init__(parent, title)
        self.result = None
        self.tabs = {t[0]: t for t in tabs}
        self.key = None
        self.panel = None
        bar = ui_frame(self.body, on="bg")
        bar.pack(fill="x")
        self.tab_btns = {}
        for key, label, enabled, why, build in tabs:
            b = ui_button(bar, label, lambda k=key: self.show(k), on="bg", height=34, width=110)
            b.pack(side="left", padx=(0, 6))
            if not enabled:
                b.configure(state="disabled")
            self.tab_btns[key] = b
        whys = [f"{label}：{why}" for key, label, enabled, why, build in tabs if not enabled]
        ui_label(self.body, "變暗的分頁現在不能用 — " + "；".join(whys) if whys else "",
                 kind="muted", font=FONTS["small"], wraplength=520, justify="left",
                 on="bg").pack(anchor="w", pady=(6, 10))
        self.content = ui_frame(self.body, on="bg")
        self.content.pack(fill="both", expand=True)
        self.buttons([("取消", self.destroy, "btn"), ("下一步", self.ok, "btn_primary")])
        self.show(current)
        self.wait_window(self)

    def show(self, key):
        if key == self.key:
            return
        for w in self.content.winfo_children():
            w.destroy()
        self.key = key
        self.panel = self.tabs[key][4](self, self.content)
        for k, b in self.tab_btns.items():
            if b.cget("state") == "disabled":
                continue
            styled(b, "btn_primary" if k == key else "btn", "bg")

    def ok(self):
        self.result = dict(self.panel.result(), tab=self.key)
        self.destroy()


class ExportRangeDialog(Dialog):
    """匯出視窗：最上面選範圍（片段 / 整部），下面的選項跟著範圍換。
    同一個範圍有好幾種做法時，上面再多一排分頁"""

    def __init__(self, parent, title, ranges, current):
        """ranges：[(代號, 顯示文字, 可不可以選, 分頁, 預設分頁)]
        分頁：[(代號, 名稱, 可不可以用, 不能用的原因, 建立內容的函式(視窗, 框) → 選項物件)]"""
        super().__init__(parent, title)
        self.result = None
        self.ranges = {r[0]: r for r in ranges}
        self.range_key = self.key = self.panel = None
        self.tabs, self.tab_btns = {}, {}
        box = self.section("範圍")
        self.range_var = tk.StringVar(value=current)
        self.range_btns = {}
        for key, text, enabled, _tabs, _default in ranges:
            rb = ctk.CTkRadioButton(box, text=text, value=key, variable=self.range_var,
                                    font=FONTS["ui"], radiobutton_width=18,
                                    radiobutton_height=18,
                                    command=lambda: self.show_range(self.range_var.get()))
            styled(rb, "radio")
            if not enabled:
                rb.configure(state="disabled")
            rb.pack(anchor="w", pady=2)
            self.range_btns[key] = rb
        # 用 tk 的框：CTk 的空框預設有 200 高，沒有分頁時會空出一大塊
        self.tab_area = styled(tk.Frame(self.body, bd=0, highlightthickness=0), "tkbg")
        self.tab_area.pack(fill="x")
        self.content = ui_frame(self.body, on="bg")
        self.content.pack(fill="both", expand=True)
        self.buttons([("取消", self.destroy, "btn"), ("下一步", self.ok, "btn_primary")])
        self.show_range(current)
        self.wait_window(self)

    def show_range(self, rk):
        if rk == self.range_key:
            return
        self.range_key = rk
        self.range_var.set(rk)
        _key, _text, _enabled, tabs, default = self.ranges[rk]
        self.tabs = {t[0]: t for t in tabs}
        for w in self.tab_area.winfo_children():
            w.destroy()
        self.tab_btns = {}
        if len(tabs) > 1:
            bar = ui_frame(self.tab_area, on="bg")
            bar.pack(fill="x")
            for key, label, enabled, why, build in tabs:
                b = ui_button(bar, label, lambda k=key: self.show(k), on="bg", height=34,
                              width=110)
                b.pack(side="left", padx=(0, 6))
                if not enabled:
                    b.configure(state="disabled")
                self.tab_btns[key] = b
            whys = [f"{label}：{why}" for key, label, enabled, why, build in tabs if not enabled]
            ui_label(self.tab_area, "變暗的分頁現在不能用 — " + "；".join(whys) if whys else "",
                     kind="muted", font=FONTS["small"], wraplength=520, justify="left",
                     on="bg").pack(anchor="w", pady=(6, 10))
        self.key = None
        self.show(default)

    def show(self, key):
        if key == self.key:
            return
        for w in self.content.winfo_children():
            w.destroy()
        self.key = key
        self.panel = self.tabs[key][4](self, self.content)
        for k, b in self.tab_btns.items():
            if b.cget("state") == "disabled":
                continue
            styled(b, "btn_primary" if k == key else "btn", "bg")

    def ok(self):
        self.result = dict(self.panel.result(), tab=self.key, range=self.range_key)
        self.destroy()


# ---------- 匯出字幕視窗 ----------
class SubExportDialog(Dialog):
    def __init__(self, parent, sources, clip):
        """sources：[{key, label, bitmap, extra, selected}]"""
        super().__init__(parent, "匯出字幕")
        self.result = None
        box = self.section("要匯出哪些（可以選好幾條）")
        self.boxes = {}
        any_selected = any(s.get("selected") for s in sources)
        for i, s in enumerate(sources):
            text = s["label"]
            if s.get("bitmap"):
                text += "　— 圖片字幕，只能存成 .sup"
            default = s.get("selected") or (not any_selected and i == 0)
            cb = ui_check(box, text, default)
            cb.pack(anchor="w", pady=3)
            self.boxes[s["key"]] = cb

        box = self.section("格式與範圍")
        grid = ui_frame(box)
        grid.pack(anchor="w")
        ui_label(grid, "格式").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.fmt = Pill(grid, [n for n, _ in SUB_FORMATS], "SRT")
        self.fmt.grid(row=0, column=1, sticky="w")
        ui_label(grid, "SRT 最通用；ASS 保留字幕樣式；VTT 給網頁用", kind="muted",
                 font=FONTS["small"]).grid(row=1, column=1, sticky="w", pady=(4, 0))
        ui_label(grid, "範圍").grid(row=2, column=0, sticky="nw", padx=(0, 10), pady=(10, 0))
        rbox = ui_frame(grid)
        rbox.grid(row=2, column=1, sticky="w", pady=(10, 0))
        self.range = tk.StringVar(value="whole")
        ctext = (f"只要 [ ] 片段（{fmt_time(clip[0])} → {fmt_time(clip[1])}，時間從 0 開始）"
                 if clip else "只要 [ ] 片段（還沒設定片段）")
        for value, t, enabled in (("whole", "整部", True), ("clip", ctext, bool(clip))):
            rb = ctk.CTkRadioButton(rbox, text=t, value=value, variable=self.range,
                                    font=FONTS["ui"], radiobutton_width=18,
                                    radiobutton_height=18)
            styled(rb, "radio")
            if not enabled:
                rb.configure(state="disabled")
            rb.pack(anchor="w", pady=2)
        self.buttons([("取消", self.destroy, "btn"), ("匯出", self.ok, "btn_primary")])
        self.wait_window(self)

    def ok(self):
        keys = [k for k, cb in self.boxes.items() if cb.get()]
        if not keys:
            messagebox.showinfo("匯出字幕", "請至少勾一條字幕。", parent=self)
            return
        self.result = {"keys": keys, "ext": dict(SUB_FORMATS)[self.fmt.get()],
                       "range": self.range.get()}
        self.destroy()


# ---------- 字幕外觀預覽：目前播放的畫面（沒有就用一張亮的漸層）＋字幕 ----------
class SubPreview(tk.Canvas):
    TEXT = "字幕預覽：這是一行字幕 Subtitle 123"

    def __init__(self, parent, dlg):
        S = dlg.app.S
        self.W, self.H = int(540 * S), int(120 * S)
        super().__init__(parent, width=self.W, height=self.H, highlightthickness=1,
                         highlightbackground=T["bd"], bd=0, bg="black")
        self.base, self.frame_h = self.background(dlg.app)
        self._img = None

    def background(self, app):
        """背景：影片目前的畫面最下面那段（字幕在那裡）；沒開影片就畫一張亮的漸層"""
        from PIL import Image, ImageDraw
        im = None
        if app.path and app.loaded and (app.get_media() or {}).get("video"):
            tmp = os.path.join(CACHE_DIR, "sub_preview.png")
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                app.mpv.command("screenshot-to-file", tmp, "video")
                im = Image.open(tmp).convert("RGB")
                im.load()
                os.remove(tmp)
            except Exception:
                im = None
        if im is None:      # 亮的天空 + 白雲：最容易看不清楚的情況
            im = Image.new("RGB", (1280, 720))
            d = ImageDraw.Draw(im)
            for y in range(720):
                c = int(150 + 100 * y / 720)
                d.line([(0, y), (1280, y)], fill=(c, min(255, c + 30), 255))
            for x, y, r in ((200, 600, 160), (640, 660, 200), (1050, 610, 170)):
                d.ellipse([x - r * 2, y - r, x + r * 2, y + r], fill=(250, 250, 250))
        fh = round(im.height * self.W / im.width)
        im = im.resize((self.W, fh), Image.LANCZOS)
        if fh >= self.H:
            im = im.crop((0, fh - self.H, self.W, fh))
        else:
            pad = Image.new("RGB", (self.W, self.H), "black")
            pad.paste(im, (0, self.H - fh))
            im = pad
        return im, fh

    def draw(self, st):
        from PIL import Image, ImageDraw, ImageTk
        k = self.frame_h / 720                       # 預覽畫面對上 720p 的比例
        size = max(8, round(SUB_FONT_PX * k * st["scale"] / 100))
        font = tkfont.Font(family=st["font"] or "Microsoft JhengHei UI", size=-size,
                           weight="bold" if st["bold"] else "normal")
        tw, th = font.measure(self.TEXT), font.metrics("linespace")
        border = st["border"] * k * st["scale"] / 100
        cx = self.W / 2
        bottom = self.H - max(2, SUB_MARGIN_Y * k) - border
        top = bottom - th
        im = self.base.copy()
        if st["bg"]:
            pad = max(2.0, border)
            box = Image.new("RGBA", im.size, (0, 0, 0, 0))
            ImageDraw.Draw(box).rectangle([cx - tw / 2 - pad, top - pad, cx + tw / 2 + pad,
                                           bottom + pad],
                                          fill=(0, 0, 0, round(st["alpha"] * 2.55)))
            im = Image.alpha_composite(im.convert("RGBA"), box).convert("RGB")
        self._img = ImageTk.PhotoImage(im)
        self.delete("all")
        self.create_image(0, 0, image=self._img, anchor="nw")
        if border >= 0.5:                            # 外框：往四周偏移畫幾次黑字
            r = border
            steps = max(8, int(r * 6))
            for i in range(steps):
                a = 2 * math.pi * i / steps
                for f in (1.0, 0.5):
                    self.create_text(cx + math.cos(a) * r * f, bottom + math.sin(a) * r * f,
                                     text=self.TEXT, font=font, fill="black", anchor="s")
        self.create_text(cx, bottom, text=self.TEXT, font=font, fill=st["color"], anchor="s")
        self._font = font


# ---------- 設定視窗（一整頁，可以上下捲動，每一區是一張卡片） ----------
class SettingsDialog(Dialog):
    DIRS = [  # (設定名稱, 顯示名稱, 空白時代表什麼)
        ("screenshot_dir", "截圖", "每次都問我"),
        ("export_dir", "匯出片段", "每次都問我"),
        ("convert_dir", "匯出整部", "每次都問我"),
    ]

    def __init__(self, app):
        super().__init__(app.root, "設定", resizable=True)
        self.app = app
        self.s = copy.deepcopy(app.settings)
        self.vals = {}
        self.geometry("880x720")
        self.minsize(700, 420)
        self.body.pack_configure(padx=0, pady=0)

        # 「儲存 / 取消」固定在最下面
        bottom = ui_frame(self.body, on="bg")
        bottom.pack(side="bottom", fill="x", padx=18, pady=(6, 12))
        ui_button(bottom, "取消", self.destroy, on="bg", width=84).pack(side="right")
        ui_button(bottom, "儲存", self.save, kind="btn_primary", on="bg",
                  width=84).pack(side="right", padx=8)

        # 左邊：分組的頁面清單；右邊：目前這一頁（一頁裡可以有好幾區）
        sub_page = "字幕"
        sub_secs = [("字幕", self.build_subtitle)]
        upd_page = "外掛與更新" if ADDON_FOUND else "更新與環境檢查"
        upd_secs = [("外掛", self.build_addons)] if ADDON_FOUND else []
        upd_secs += [("更新", self.build_update), ("環境檢查", self.build_env_card)]
        media = [(sub_page, sub_secs)]
        media += [("存檔與截圖", [("存檔位置", self.build_dirs), ("截圖", self.build_shot)])]
        self.groups = [
            ("一般", [("外觀", [("主題色", self.build_theme), ("自訂主題", self.build_custom),
                              ("字型與字大小", self.build_font), ("視窗", self.build_window)]),
                    ("功能與卡片", [("顯示哪些功能", self.build_modules),
                               ("全螢幕工具列", self.build_fs)]),
                    ("播放", [("播放", self.build_play)]),
                    ("播放清單", [("播放清單", self.build_playlist)])]),
            ("媒體", media),
            ("進階", [("快捷鍵", [("快捷鍵", self.build_hotkeys)]), (upd_page, upd_secs)]),
        ]
        self.upd_page = upd_page
        self.cards = {}       # 頁名 → 那一頁的框
        self.nav_btns = {}
        side = ui_frame(self.body, on="bg")
        side.pack(side="left", fill="y", padx=(14, 0), pady=(12, 0))
        for gi, (group, pages) in enumerate(self.groups):
            if gi:
                styled(tk.Frame(side, height=1, bd=0, highlightthickness=0), "tkdivider").pack(
                    fill="x", pady=(10, 4))
            ui_label(side, group, kind="muted", font=FONTS["head"], anchor="w", on="bg").pack(
                fill="x", padx=(10, 0), pady=(2, 2))
            for name, _secs in pages:
                b = ui_button(side, name, lambda t=name: self.jump(t), kind="btn_ghost",
                              on="bg", height=32, width=150)
                b.configure(anchor="w")
                b.pack(fill="x", pady=1)
                self.nav_btns[name] = b
        if getattr(app, "updates", None) or app.update_reminder():
            b = self.nav_btns[upd_page]
            d = int(8 * app.S)
            dot = tk.Canvas(side, width=d, height=d, highlightthickness=0, bd=0, bg=T["bg"])
            dot.create_oval(0, 0, d - 1, d - 1, fill="#e5484d", outline="")
            dot.place(in_=b, relx=1.0, rely=0.5, x=-int(10 * app.S), anchor="e")

        right = ui_frame(self.body, on="bg")
        right.pack(side="left", fill="both", expand=True, pady=(12, 0))
        self.page_title = ui_label(right, "", font=FONTS["title"], anchor="w", on="bg")
        self.page_title.pack(fill="x", padx=(20, 8))
        self.page = ctk.CTkScrollableFrame(right, corner_radius=0)
        styled(self.page, "scroll", on="bg")
        self.page.pack(side="top", fill="both", expand=True, padx=6, pady=(6, 0))

        # 一次建好 200 多個元件要 1 秒多：先建打開時看得到的第一頁就顯示視窗，
        # 其他頁在視窗出現後一頁一頁接著建（使用者幾乎感覺不到）
        self.todo = [pg for _g, pages in self.groups for pg in pages]
        self.current = self.todo[0][0]
        self.build_next()
        self.jump(self.current)

    def _show(self):
        super()._show()
        self.after(40, self.build_later)     # 視窗畫出來之後，才接著建其他區

    def build_next(self):
        """建好一整頁（裡面的每一區各是一張卡片；只有一區的頁就不再寫一次標題）"""
        name, secs = self.todo.pop(0)
        frame = ui_frame(self.page, on="bg")
        self.cards[name] = frame
        for title, fn in secs:
            fn(self.section(title if len(secs) > 1 else None, parent=frame))

    def build_later(self):
        """視窗出現後，一次建一區（中間讓畫面喘口氣，才不會卡住）"""
        if self.todo and self.winfo_exists():
            self.build_next()
            self.after(15, self.build_later)

    def build_all(self):
        while self.todo:
            self.build_next()

    def build_env_card(self, f):
        self.env_box = f
        self.build_env()

    def page_of(self, title):
        """頁名，或某一區的名字（例如「截圖」）→ 它所在的頁名"""
        for _g, pages in self.groups:
            for name, secs in pages:
                if title == name or any(t == title for t, _ in secs):
                    return name
        return None

    def jump(self, title):
        """切到某一頁（也可以給某一區的名字，會切到那一區所在的頁）"""
        name = self.page_of(title)
        if name is None:
            return
        self.current = name
        while self.todo and name not in self.cards:   # 還沒建好的話，建到這一頁為止
            self.build_next()
        for n, c in self.cards.items():
            if n != name:
                c.pack_forget()
        self.cards[name].pack(fill="x")
        self.page_title.configure(text=name)
        self.page._parent_canvas.yview_moveto(0)
        self.mark_nav()

    def mark_nav(self):
        """目前這一頁的按鈕用主色"""
        for t, b in self.nav_btns.items():
            on = t == self.current
            b.configure(**style("btn_primary" if on else "btn_ghost"),
                        font=FONTS["b" if on else "ui"])
            if not on:
                b.configure(text_color=T["tx"])

    def section(self, title=None, parent=None):
        card = ui_card(parent or self.body, on="bg", radius=12)
        card.pack(fill="x", pady=(0, 10), padx=(6, 8))
        if title:
            ui_label(card, title, font=FONTS["sec"]).pack(anchor="w", padx=16, pady=(12, 2))
        inner = ui_frame(card)
        inner.pack(fill="x", padx=16, pady=(2, 12))
        return inner

    def row(self, parent, label, hint=None):
        """一列：左邊是名稱（和小字說明），回傳右邊放元件的框"""
        r = ui_frame(parent)
        r.pack(fill="x", pady=4)
        left = ui_frame(r)
        left.pack(side="left", fill="x", expand=True)
        ui_label(left, label, anchor="w").pack(anchor="w")
        if hint:
            ui_label(left, hint, kind="muted", font=FONTS["tiny"], anchor="w", justify="left",
                     wraplength=300).pack(anchor="w")
        right = ui_frame(r)
        right.pack(side="right")
        return right

    def note(self, parent, text):
        ui_label(parent, text, kind="muted", font=FONTS["small"], wraplength=540,
                 justify="left", anchor="w").pack(anchor="w", fill="x", pady=(6, 0))

    def slider(self, parent, key, label, lo, hi, unit, hint=None, on_change=None):
        right = self.row(parent, label, hint)
        num = ui_label(right, f"{int(self.s[key])}{unit}", font=FONTS["mono_s"], width=56,
                       anchor="e")
        self.vals[key] = int(self.s[key])

        def changed(v):
            self.vals[key] = int(round(float(v)))
            num.configure(text=f"{self.vals[key]}{unit}")
            if on_change:
                on_change()
        sl = ui_slider(right, lo, hi, int(self.s[key]), changed)
        sl.pack(side="left")
        num.pack(side="left")
        return sl

    def switch(self, parent, key, label, hint=None, command=None):
        sw = ui_switch(self.row(parent, label, hint), value=bool(self.s[key]), command=command)
        sw.pack(side="right")
        self.vals[key] = sw
        return sw

    def option(self, parent, label, items, current, width=170, hint=None):
        names = [n for n, _ in items]
        cur = {v: n for n, v in items}.get(current, names[0])
        o = ui_option(self.row(parent, label, hint), names, cur, width=width)
        o.pack(side="right")
        return o

    # ----- 外觀：主題色 -----
    def build_theme(self, f):
        grid = ui_frame(f)
        grid.pack(anchor="w")
        self.theme = self.s.get("theme", DEFAULT_THEME)
        self.custom = dict(self.s.get("custom_theme") or {})
        if not valid_custom(self.custom):    # 還沒做過自訂主題：從目前的主題開始改
            base = THEMES.get(self.theme, THEMES[DEFAULT_THEME])
            self.custom = {k: base[k] for k, _, _ in CUSTOM_KEYS}
        self.theme_btns = {}
        names = list(THEMES) + [CUSTOM_THEME]
        for i, name in enumerate(names):
            b = ctk.CTkButton(grid, text=name, width=112, height=34, corner_radius=17,
                              font=FONTS["small"], border_color=T["tx"], bg_color=T["card"],
                              command=lambda n=name: self.pick_theme(n))
            b.grid(row=i // 4, column=i % 4, padx=(0, 8), pady=4, sticky="w")
            self.theme_btns[name] = b
            self.color_theme_btn(name)
        self.pick_theme(self.theme)
        self.note(f, "按「儲存」後整個程式會換成這組顏色。「自訂」用下面自己挑的顏色。")

    def color_theme_btn(self, name):
        """主題按鈕塗上那個主題的顏色（深色主題用深底色、亮色字，一看就知道是深色）"""
        c = derive_theme(self.custom) if name == CUSTOM_THEME else THEMES[name]
        dark = c.get("dark")
        fill = c["bg"] if dark else c["ac"]
        self.theme_btns[name].configure(
            fg_color=fill, hover_color=_mix(fill, "#000000", 0.15),
            text_color=c["ac"] if dark else
            ("#ffffff" if contrast("#ffffff", fill) >= 2.5 else c["tx"]))

    def pick_theme(self, name):
        self.theme = name
        for n, b in self.theme_btns.items():
            b.configure(border_width=3 if n == name else 0,
                        text=("✓ " + n) if n == name else n)

    # ----- 外觀：自訂主題 -----
    def build_custom(self, f):
        self.note(f, "挑五個顏色，其他顏色（外框、淡色底、次要文字…）會自動算好；"
                     "深色或淺色也會自動判斷。改了顏色會自動選用「自訂」。")
        cols = ui_frame(f)
        cols.pack(fill="x", pady=(8, 0))
        left = ui_frame(cols)
        left.pack(side="left", fill="y")
        self.swatches = {}
        for key, name, hint in CUSTOM_KEYS:
            r = ui_frame(left)
            r.pack(fill="x", pady=3)
            b = ctk.CTkButton(r, text="", width=96, height=30, corner_radius=8,
                              font=FONTS["mono_s"], border_width=1, border_color=T["bd"],
                              command=lambda k=key: self.pick_color(k))
            b.pack(side="left")
            self.swatches[key] = b
            box = ui_frame(r)
            box.pack(side="left", padx=(10, 0))
            ui_label(box, name, anchor="w").pack(anchor="w")
            ui_label(box, hint, kind="muted", font=FONTS["tiny"], anchor="w").pack(anchor="w")
        self.preview = tk.Frame(cols, bd=0, highlightthickness=0)
        self.preview.pack(side="left", fill="both", expand=True, padx=(18, 0))
        self.custom_warn = ui_label(f, "", font=FONTS["small"], anchor="w", justify="left",
                                    wraplength=520, text_color=T["danger"])
        self.custom_warn.pack(anchor="w", fill="x", pady=(8, 0))
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(8, 0))
        ui_button(bar, "從選的主題開始改", self.custom_from_theme).pack(side="left")
        ui_button(bar, "匯出主題檔…", self.export_theme).pack(side="right")
        ui_button(bar, "匯入主題檔…", self.import_theme).pack(side="right", padx=(0, 6))
        self.show_custom()

    def show_custom(self):
        """更新色塊、預覽、提醒"""
        c = self.custom
        for key, b in self.swatches.items():
            v = c[key]
            b.configure(text=v.upper(), fg_color=v, hover_color=_mix(v, "#000000", 0.12),
                        text_color="#000000" if luminance(v) > 0.4 else "#ffffff")
        d = derive_theme(c)
        p = self.preview
        for w in p.winfo_children():
            w.destroy()
        p.configure(bg=d["bg"])
        tk.Label(p, text="預覽", bg=d["bg"], fg=d["mu"], font=FONTS["tk9"]).pack(
            anchor="w", padx=10, pady=(6, 0))
        card = tk.Frame(p, bg=d["card"], highlightthickness=1, highlightbackground=d["bd"])
        card.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        tk.Label(card, text="影片標題", bg=d["card"], fg=d["tx"],
                 font=FONTS["tk10"]).pack(anchor="w", padx=10, pady=(8, 0))
        tk.Label(card, text="次要文字　00:12:34", bg=d["card"], fg=d["mu"],
                 font=FONTS["tk9"]).pack(anchor="w", padx=10)
        S = self.app.S
        bar = tk.Canvas(card, height=int(16 * S), bg=d["card"], highlightthickness=0)
        bar.pack(fill="x", padx=10, pady=6)

        def draw(e=None):
            bar.delete("all")
            w, h = bar.winfo_width(), bar.winfo_height()
            y = h / 2
            bar.create_line(4, y, w - 4, y, fill=_mix(d["so"], d["tx"], 0.07),
                            width=max(2, int(4 * S)))
            bar.create_line(4, y, w * 0.75, y, fill=_mix(d["pt"], d["card"], 0.25),
                            width=max(2, int(4 * S)))
            bar.create_line(4, y, w * 0.45, y, fill=d["ac"], width=max(2, int(4 * S)))
        bar.bind("<Configure>", draw)
        row = tk.Frame(card, bg=d["card"])
        row.pack(anchor="w", padx=10, pady=(0, 10))
        tk.Label(row, text=" ▶ 播放 ", bg=d["ac"], fg="#ffffff", font=FONTS["tk10"]).pack(
            side="left", padx=(0, 6))
        tk.Label(row, text=" 一般按鈕 ", bg=d["so"], fg=d["tx"], font=FONTS["tk10"]).pack(
            side="left", padx=(0, 6))
        tk.Label(row, text=" 標籤 ", bg=d["pts"], fg=d["ptt"], font=FONTS["tk9"]).pack(
            side="left")
        probs = theme_problems(c)
        self.custom_warn.configure(text="⚠ " + "；".join(probs) if probs else "")
        if CUSTOM_THEME in getattr(self, "theme_btns", {}):
            self.color_theme_btn(CUSTOM_THEME)

    def pick_color(self, key):
        from tkinter import colorchooser
        name = next(n for k, n, _ in CUSTOM_KEYS if k == key)
        got = colorchooser.askcolor(color=self.custom[key], parent=self, title=f"選「{name}」的顏色")
        if got and got[1]:
            self.custom[key] = got[1].lower()
            self.show_custom()
            self.pick_theme(CUSTOM_THEME)

    def custom_from_theme(self):
        name = self.theme if self.theme in THEMES else DEFAULT_THEME
        self.custom = {k: THEMES[name][k] for k, _, _ in CUSTOM_KEYS}
        self.show_custom()
        self.pick_theme(CUSTOM_THEME)

    def export_theme(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="匯出主題檔", initialfile="我的主題.xftheme",
            defaultextension=".xftheme", filetypes=[("XuanFrame 主題", "*.xftheme")])
        if not path:
            return
        try:
            save_json(path, {"app": "XuanFrame", "type": "theme", "version": 1,
                             "colors": {k: self.custom[k] for k, _, _ in CUSTOM_KEYS}})
        except OSError as e:
            messagebox.showerror("匯出失敗", str(e), parent=self)
            return
        messagebox.showinfo("匯出主題", f"已存成：\n{path}\n\n把這個檔案傳給朋友，"
                                    "對方在 設定 → 外觀 按「匯入主題檔…」就能用。", parent=self)

    def import_theme(self):
        path = filedialog.askopenfilename(parent=self, title="匯入主題檔",
                                          filetypes=[("XuanFrame 主題", "*.xftheme"),
                                                     ("全部檔案", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            colors = data.get("colors") if isinstance(data, dict) else None
        except (OSError, ValueError):
            colors = None
        if not valid_custom(colors):
            messagebox.showerror("匯入失敗", "這不是 XuanFrame 的主題檔，或檔案壞掉了。", parent=self)
            return
        self.custom = {k: colors[k].lower() for k, _, _ in CUSTOM_KEYS}
        self.show_custom()
        self.pick_theme(CUSTOM_THEME)

    # ----- 外觀：字型與字大小 -----
    def build_font(self, f):
        names = cjk_fonts()
        self.font_default = f"預設（{DEFAULT_FONT}）"
        cur = self.s.get("ui_font") or ""
        values = [self.font_default] + [n for n in names if n != DEFAULT_FONT]
        right = self.row(f, "字型", "只列出有中文字的字型")
        self.font_box = ui_option(right, values, cur if cur in values else self.font_default,
                                  command=lambda v: self.show_font_sample(), width=230)
        self.font_box.pack(side="right")
        right = self.row(f, "字大小", "大字時按鈕也會跟著變大")
        self.size_pill = Pill(right, [n for n, _ in FONT_SIZES], self.s.get("ui_size", "中"),
                              command=lambda v: self.show_font_sample())
        self.size_pill.pack(side="right")
        self.font_sample = ui_label(f, "", anchor="w")
        self.font_sample.pack(anchor="w", fill="x", pady=(8, 0))
        self.note(f, "時間數字固定用等寬字，比較好對齊。按「儲存」後整個程式一起換。")
        self.show_font_sample()

    def chosen_font(self):
        v = self.font_box.get()
        return "" if v == self.font_default else v

    def show_font_sample(self):
        scale = dict(FONT_SIZES).get(self.size_pill.get(), 1.0)
        fam = self.chosen_font() or DEFAULT_FONT
        self.font_sample.configure(text="預覽：XuanFrame 播放器　開啟檔案　快轉秒數　Aa 123",
                                   font=ctk.CTkFont(fam, round(13 * scale)))

    # ----- 外觀：視窗 -----
    def build_window(self, f):
        self.switch(f, "always_on_top", "視窗永遠在最上層",
                    "打開後，其他程式和資料夾不會蓋住播放器（一邊看影片一邊做別的事時好用）")

    # ----- 播放清單 -----
    def build_playlist(self, f):
        self.switch(f, "pl_edge", "滑鼠移到畫面右邊時，自動滑出播放清單",
                    "關掉的話，要按「播放清單」按鈕才會打開")
        self.switch(f, "pl_clear_on_close", "關掉程式時清空播放清單",
                    "想留下來的清單，可以先在播放清單按「保留」存到收藏")

    # ----- 存檔位置 -----
    def build_dirs(self, f):
        self.dir_labels = {}
        for key, label, empty in self.DIRS:
            right = self.row(f, label)
            lb = ctk.CTkLabel(right, text="", width=260, height=30, corner_radius=8, anchor="w",
                              font=FONTS["small"])
            styled(lb, "path")
            lb.pack(side="left", padx=(0, 6))
            ui_button(right, "選擇…", lambda k=key: self.pick_dir(k), width=60).pack(
                side="left", padx=(0, 6))
            ui_button(right, "預設", lambda k=key: self.set_dir(k, ""), width=60).pack(
                side="left")
            self.dir_labels[key] = (lb, empty)
            self.set_dir(key, self.s[key])
        self.note(f, "預設是每次都問我。選了資料夾就直接存進去（檔名重複會自動加編號），"
                     "不再跳出存檔視窗；按「預設」就變回每次都問我。")

    def set_dir(self, key, path):
        self.s[key] = path
        lb, empty = self.dir_labels[key]
        text = path or empty
        lb.configure(text=("…" + text[-34:]) if len(text) > 36 else text)

    def pick_dir(self, key):
        start = self.s[key] or SCREENSHOT_DIR
        d = filedialog.askdirectory(parent=self, title="選擇資料夾",
                                    initialdir=start if os.path.isdir(start) else None)
        if d:
            self.set_dir(key, os.path.normpath(d))

    # ----- 截圖 -----
    def build_shot(self, f):
        right = self.row(f, "格式", "PNG 不失真、檔案較大；JPG 檔案較小")
        self.fmt = Pill(right, ["PNG", "JPG"],
                        "JPG" if self.s["screenshot_format"] == "jpg" else "PNG",
                        command=lambda v: self.update_jpg())
        self.fmt.pack(side="right")
        self.q_slider = self.slider(f, "jpg_quality", "JPG 品質", 50, 100, "",
                                    "越高越清楚，檔案也越大")
        label = "截圖包含字幕"
        self.switch(f, "screenshot_subs", label)
        self.update_jpg()

    def update_jpg(self):
        self.q_slider.configure(state="normal" if self.fmt.get() == "JPG" else "disabled")

    # ----- 播放 -----
    def build_play(self, f):
        self.switch(f, "resume", "續播",
                    "開影片時從上次看到的地方接著播\n（1 分鐘內的短片、看完的影片不記）")
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(6, 0))
        self.resume_msg = ui_label(bar, f"目前記著 {len(self.app.resume)} 部",
                                   kind="muted", font=FONTS["small"], anchor="w")
        self.resume_msg.pack(side="left", fill="x", expand=True)
        ui_button(bar, "清除續播紀錄", self.clear_resume).pack(side="right")
        self.switch(f, "timeline_preview", "時間軸預覽",
                    "滑鼠移到時間軸上，顯示那個時間的小圖（只有電腦裡的影片）")
        self.switch(f, "mark_bubble", "時間軸顯示書籤備註",
                    "▼ 旁邊掛一個小氣泡寫備註（沒寫備註的顯示時間）；"
                    "疊在一起時，滑鼠指到的那個會跑到最上面")
        self.slider(f, "mark_bubble_chars", "氣泡最多顯示幾個字", 2, 30, " 字",
                    "超過的接「…」，滑鼠指到可以看完整備註")
        self.note(f, "放大 / 縮小影片：滑鼠在影片上按住 Ctrl 滾動滾輪，對著滑鼠指的地方放大；"
                     "放大後按住左鍵拖曳可以移動畫面。"
                     f"鍵盤用 {self.app.kname('vzoom_in')} / {self.app.kname('vzoom_out')}，"
                     f"{self.app.kname('vzoom_reset')} 回到原本大小。字幕會留在原本的位置。")

    def clear_resume(self):
        self.app.clear_resume()
        self.resume_msg.configure(text="已清除")

    # ----- 顯示功能 -----
    def build_modules(self, f):
        self.mod_switches = {}
        for key, name, desc in MODULES:
            disabled, extra = False, ""
            sw = ui_switch(self.row(f, name, desc + extra), value=self.s["modules"].get(key, True))
            sw.pack(side="right")
            if disabled:
                sw.configure(state="disabled")
            self.mod_switches[key] = sw
        self.note(f, "關掉的功能，卡片、按鈕和快捷鍵都會一起隱藏。")

    # ----- 全螢幕工具列 -----
    # ----- 更新 -----
    def build_update(self, f):
        self.upd_box = ui_frame(f)
        self.upd_box.pack(fill="x")
        self.fill_update()
        self.switch(f, "update_auto_check", "每天自動檢查新版",
                    "有新版時跳出提示、顯示更新內容，你按「更新」才會更新")

    def fill_update(self):
        f = self.upd_box
        for w in f.winfo_children():
            w.destroy()
        app = self.app
        rows = [("XuanFrame 主程式", APP_VERSION)]
        rows += [(a["title"], a["version"]) for a in ADDON_FOUND if a["state"] != "off"]
        new = {u["name"]: u["version"] for u in getattr(app, "updates", None) or []}
        for name, ver in rows:
            right = self.row(f, name, f"目前版本 {ver or '?'}")
            if name in new:
                chip = ctk.CTkLabel(right, text=f"有新版 {new[name]}", font=FONTS["head"],
                                    corner_radius=10, height=24, padx=10)
                styled(chip, "chip_ac")
            else:
                chip = ctk.CTkLabel(right, text="已是最新版" if app.settings.get("update_last_check")
                                    else "還沒檢查", font=FONTS["head"], corner_radius=10,
                                    height=24, padx=10)
                styled(chip, "chip_pt" if app.settings.get("update_last_check") else "chip")
            chip.pack(side="right")
        errs = getattr(app, "update_errors", None)
        if errs:
            self.note(f, "檢查時有問題：" + "；".join(e[:80] for e in errs[:2]))
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(8, 0))
        ui_button(bar, "立即檢查", self.check_update_now).pack(side="left")
        if getattr(app, "updates", None):
            ui_button(bar, "更新", lambda: (self.destroy(), app.ask_update()),
                      kind="btn_primary").pack(side="left", padx=8)

    def check_update_now(self):
        self.app.check_updates(ask=False, then=lambda: self.winfo_exists() and self.fill_update())

    # ----- 外掛 -----
    def build_addons(self, f):
        self.addon_switches = {}
        states = {"on": "已載入", "off": "已停用", "old": "跟這版主程式不相符，需要更新外掛",
                  "error": "載入失敗"}
        for a in ADDON_FOUND:
            hint = states.get(a["state"], "")
            if a["note"]:
                hint += f"：{a['note'][:80]}"
            name = a["title"] + (f"  {a['version']}" if a["version"] else "")
            right = self.row(f, name, hint)
            sw = ui_switch(right, value=a["name"] not in self.s["addons_off"])
            sw.pack(side="right")
            self.addon_switches[a["name"]] = sw
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(10, 0))
        ui_button(bar, "打開外掛資料夾", self.open_addon_dir).pack(side="left")
        self.note(f, "開關改了，要重新開啟程式才會生效。")

    def open_addon_dir(self):
        folder = ADDON_DIRS[0]
        try:
            os.makedirs(folder, exist_ok=True)
            os.startfile(folder)
        except OSError as e:
            messagebox.showerror("打不開資料夾", str(e), parent=self)

    # ----- 快捷鍵 -----
    def build_hotkeys(self, f):
        self.hk = self.app.hotkey_map()
        self.hk_btns = {}
        self.capturing = None
        self.note(f, "點右邊的按鍵，再按想要的新按鍵就換好了（按 Esc 取消）。"
                     "Esc 固定用來離開全螢幕；滑鼠滾輪調音量、雙擊畫面全螢幕也是固定的。")
        for group, rows in HOTKEYS:
            ui_label(f, group, font=FONTS["head"], kind="muted", anchor="w").pack(
                anchor="w", pady=(12, 0))
            for act, name, _ in rows:
                r = ui_frame(f)
                r.pack(fill="x", pady=2)
                ui_label(r, name, anchor="w").pack(side="left")
                b = ui_button(r, "", lambda a=act: self.start_capture(a), width=150)
                b.pack(side="right")
                self.hk_btns[act] = b
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(12, 0))
        self.hk_msg = ui_label(bar, "", kind="muted", font=FONTS["small"], anchor="w",
                               wraplength=380, justify="left")
        self.hk_msg.pack(side="left", fill="x", expand=True)
        ui_button(bar, "全部恢復預設", self.reset_hotkeys).pack(side="right")
        self.show_hotkeys()

    def show_hotkeys(self):
        for act, b in self.hk_btns.items():
            if self.capturing == act:
                b.configure(text="請按新的按鍵…", **style("btn_primary"))
            else:
                keys = self.hk.get(act) or []
                b.configure(text=" / ".join(combo_label(k) for k in keys) or "未設定",
                            **style("btn"))

    def start_capture(self, act):
        if self.capturing == act:
            self.stop_capture()
            return
        self.capturing = act
        self.hk_msg.configure(text=f"「{HOTKEY_NAMES[act]}」：請按新的按鍵（Esc 取消）")
        self.show_hotkeys()
        self.focus_set()
        self.bind("<Escape>", lambda e: (self.stop_capture(), "break")[1])
        self.bind("<KeyPress>", self.on_capture_key)

    def stop_capture(self):
        if getattr(self, "capturing", None) is None:
            return
        self.capturing = None
        self.unbind("<KeyPress>")
        self.bind("<Escape>", lambda e: self.destroy())
        self.show_hotkeys()

    def on_capture_key(self, e):
        act = self.capturing
        if act is None:
            return None
        combo = combo_from_event(e)
        if combo is None:
            return "break"            # 只按了 Ctrl / Shift，等下一個鍵
        if not combo:
            self.hk_msg.configure(text="這個按鍵不能用，請換一個（Esc 取消）")
            return "break"
        other = next((a for a, ks in self.hk.items() if a != act and combo in ks), None)
        if other is not None:
            self.stop_capture()
            if not messagebox.askyesno(
                    "快捷鍵重複", f"「{combo_label(combo)}」已經是「{HOTKEY_NAMES[other]}」的快捷鍵。\n"
                              f"要改給「{HOTKEY_NAMES[act]}」嗎？"
                              f"（「{HOTKEY_NAMES[other]}」就不能再用這個鍵）", parent=self):
                self.hk_msg.configure(text="沒有改")
                return "break"
            self.hk[other] = [k for k in self.hk[other] if k != combo]
        self.hk[act] = [combo]
        self.stop_capture()
        self.show_hotkeys()
        self.hk_msg.configure(text=f"「{HOTKEY_NAMES[act]}」改成 {combo_label(combo)}"
                                   "（按「儲存」後生效）")
        return "break"

    def reset_hotkeys(self):
        self.stop_capture()
        self.hk = {a: list(k) for a, k in HOTKEY_DEFAULTS.items()}
        self.show_hotkeys()
        self.hk_msg.configure(text="已全部恢復預設（按「儲存」後生效）")

    def build_fs(self, f):
        self.fs_checks = {}
        grid = ui_frame(f)
        grid.pack(fill="x", pady=(2, 0))
        for i, (key, name, _) in enumerate(FS_ITEMS):
            cb = ui_check(grid, name, self.s["fs_bar"].get(key, True))
            cb.grid(row=i // 4, column=i % 4, sticky="w", padx=(0, 18), pady=4)
            self.fs_checks[key] = cb
        self.note(f, f"按 {self.app.kname('fullscreen')} 或雙擊畫面進入全螢幕，按 Esc 離開。"
                     "滑鼠移到畫面最下面，工具列才會出現，移開就消失。")


    # ----- 字幕 -----
    def build_subtitle(self, f):
        s = self.s
        right = self.row(f, "優先語言", "開影片時，自動選排在越上面、\n而且這部影片有的語言")
        self.lang_list = tk.Listbox(right, height=len(LANG_NAMES), width=12, activestyle="none",
                                    exportselection=False, font=FONTS["tk10"], bd=0,
                                    highlightthickness=1, highlightbackground=T["bd"],
                                    bg=T["card"], fg=T["tx"], selectbackground=T["acs"],
                                    selectforeground=T["tx"], relief="flat")
        for name in s["sub_langs"]:
            self.lang_list.insert("end", name)
        self.lang_list.pack(side="left")
        arrows = ui_frame(right)
        arrows.pack(side="left", padx=(8, 0))
        ui_button(arrows, "▲ 往上", lambda: self.move_lang(-1), width=70).pack(pady=(0, 6))
        ui_button(arrows, "▼ 往下", lambda: self.move_lang(1), width=70).pack()
        self.slider(f, "sub_scale", "字幕大小", 50, 200, "%", on_change=self.sub_preview_soon)
        self.slider(f, "sub_pos", "字幕位置", 0, 100, "", "100 = 畫面最下面，0 = 畫面最上面")
        self.slider(f, "video_margin", "影片下方留空", 0, 20, "%",
                    "影片往上縮一點，下面空出黑邊放字幕，\n字幕位置 100 時就不會壓在影片上（全螢幕也一樣）")
        # ----- 字幕外觀 -----
        self.sub_preview = SubPreview(f, self)
        self.sub_preview.pack(anchor="w", pady=(10, 4))
        right = self.row(f, "字幕背景", "字後面加一塊半透明方塊，亮的畫面也看得清楚")
        self.sub_bg_pill = Pill(right, SUB_BG_MODES, SUB_BG_MODES[1 if self.s["sub_bg"] else 0],
                                command=lambda v: self.sub_preview_soon())
        self.sub_bg_pill.pack(side="right")
        self.slider(f, "sub_bg_alpha", "背景深淺", 0, 100, "%", "0 = 幾乎透明，100 = 全黑",
                    on_change=self.sub_preview_soon)
        self.sub_font_default = "預設"
        names = [self.sub_font_default] + cjk_fonts()
        right = self.row(f, "字幕字型", "只列出有中文字的字型")
        cur = self.s["sub_font"]
        self.sub_font_box = ui_option(right, names, cur if cur in names else self.sub_font_default,
                                      command=lambda v: self.sub_preview_soon(), width=230)
        self.sub_font_box.pack(side="right")
        self.switch(f, "sub_bold", "粗體", command=self.sub_preview_soon)
        right = self.row(f, "字的顏色")
        self.sub_color_box = ui_option(right, [n for n, _ in SUB_COLORS], self.s["sub_color"],
                                       command=lambda v: self.sub_preview_soon(), width=120)
        self.sub_color_box.pack(side="right")
        self.slider(f, "sub_border", "外框粗細", 0, 10, "", "字旁邊的黑邊，越粗越清楚（0 = 沒有外框）",
                    on_change=self.sub_preview_soon)
        self.switch(f, "sub_ass_force", "也套用到 ASS 字幕",
                    "ASS 字幕（常見於動畫字幕組）本來有自己設計的字型、顏色和位置；\n"
                    "打開後改成用上面的設定")
        self.sub_preview_soon()
        self.note(f, f"播放中按 {self.app.kname('sub_earlier')} / {self.app.kname('sub_later')} 可以讓字幕提早 / 延後 0.1 秒（字幕跟畫面對不上時用）。\n"
                     "載入過的字幕檔會記住，下次開同一部影片自動載入；影片旁邊檔名用影片名開頭的字幕檔也會自動載入。\n"
                     "匯出片段、匯出整部時，字幕會放進影片當成「可以開關的軌道」，不會燒進畫面。"
                     )

    def sub_style(self):
        """字幕頁目前選的外觀（預覽用）"""
        v = self.vals
        font = self.sub_font_box.get()
        return {"bg": self.sub_bg_pill.get() == SUB_BG_MODES[1],
                "alpha": int(v.get("sub_bg_alpha", self.s["sub_bg_alpha"])),
                "font": "" if font == self.sub_font_default else font,
                "bold": bool(v["sub_bold"].get()) if "sub_bold" in v else self.s["sub_bold"],
                "color": dict(SUB_COLORS)[self.sub_color_box.get()],
                "border": int(v.get("sub_border", self.s["sub_border"])),
                "scale": int(v.get("sub_scale", self.s["sub_scale"]))}

    def sub_preview_soon(self):
        if getattr(self, "_sub_prev_job", None):
            self.after_cancel(self._sub_prev_job)
        self._sub_prev_job = self.after(30, self.update_sub_preview)

    def update_sub_preview(self):
        self._sub_prev_job = None
        if getattr(self, "sub_preview", None) is not None and self.sub_preview.winfo_exists() \
                and getattr(self, "sub_color_box", None) is not None:
            self.sub_preview.draw(self.sub_style())

    def move_lang(self, d):
        sel = self.lang_list.curselection()
        if not sel:
            return
        i = sel[0]
        j = i + d
        if not 0 <= j < self.lang_list.size():
            return
        name = self.lang_list.get(i)
        self.lang_list.delete(i)
        self.lang_list.insert(j, name)
        self.lang_list.selection_set(j)

    # ----- 環境檢查 -----
    def build_env(self):
        f = self.env_box
        for w in f.winfo_children():
            w.destroy()
        env = self.app.env
        for key, name, effect in TOOLS:
            info = env.get(key)
            r = ui_frame(f)
            r.pack(fill="x", pady=3)
            ok = bool(info and info.get("path"))
            if not info:
                mark, color = "…", T["mu"]
            else:
                mark, color = ("✓", T["ac"]) if ok else ("✗", T["danger"])
            ui_label(r, mark, font=FONTS["b"], width=22, text_color=color).pack(side="left")
            left = ui_frame(r)
            left.pack(side="left", fill="x", expand=True)
            ui_label(left, name, anchor="w").pack(anchor="w")
            if not info:
                sub = "檢查中…"
            elif ok:
                sub = (info.get("version") or "版本不明") + "　" + info.get("where", "")
            else:
                sub = f"缺少，影響：{effect}"
            ui_label(left, sub, kind="muted", font=FONTS["tiny"], anchor="w",
                     wraplength=380, justify="left").pack(anchor="w")
        bar = ui_frame(f)
        bar.pack(fill="x", pady=(10, 0))
        ui_button(bar, "立即檢查", self.check_now).pack(side="left")

    def check_now(self):
        self.app.env = {}
        self.build_env()
        self.app.check_env(latest=True, then=lambda: self.winfo_exists() and self.build_env())


    def save(self):
        self.build_all()      # 還沒建好的區也要建好，才讀得到裡面的值
        s = self.s
        self.stop_capture()
        s["hotkeys"] = {a: list(k) for a, k in self.hk.items() if k != HOTKEY_DEFAULTS[a]}
        v = self.vals
        s["theme"] = self.theme
        s["custom_theme"] = dict(self.custom)
        s["ui_font"] = self.chosen_font()
        s["ui_size"] = self.size_pill.get()
        s["screenshot_format"] = "jpg" if self.fmt.get() == "JPG" else "png"
        for key, val in v.items():
            s[key] = bool(val.get()) if isinstance(val, ctk.CTkSwitch) else int(val)
        for key, sw in self.mod_switches.items():
            if sw.cget("state") != "disabled":
                s["modules"][key] = bool(sw.get())
        s["fs_bar"] = {k: bool(cb.get()) for k, cb in self.fs_checks.items()}
        s["sub_bg"] = self.sub_bg_pill.get() == SUB_BG_MODES[1]
        s["sub_font"] = "" if self.sub_font_box.get() == self.sub_font_default \
            else self.sub_font_box.get()
        s["sub_color"] = self.sub_color_box.get()
        s["sub_langs"] = list(self.lang_list.get(0, "end"))
        if getattr(self, "addon_switches", None):
            off = sorted(n for n, sw in self.addon_switches.items() if not sw.get())
            if off != sorted(self.app.settings.get("addons_off") or []):
                messagebox.showinfo("外掛", "外掛的開關要重新開啟程式才會生效。", parent=self)
            s["addons_off"] = off
        self.destroy()
        self.app.apply_settings(s)


class HelpDialog(Dialog):
    """使用說明（主畫面右下「？ 說明」或 F1）"""

    def __init__(self, app):
        super().__init__(app.root, "使用說明", resizable=True, modal=False)
        self.app = app
        self.geometry("660x640")
        self.minsize(480, 320)
        self.body.pack_configure(padx=0, pady=0)
        bottom = ui_frame(self.body, on="bg")
        bottom.pack(side="bottom", fill="x", padx=18, pady=(6, 12))
        ui_button(bottom, "關閉", self.destroy, on="bg", width=84).pack(side="right")
        page = ctk.CTkScrollableFrame(self.body, corner_radius=0)
        styled(page, "scroll", on="bg")
        page.pack(side="top", fill="both", expand=True, padx=6, pady=(10, 0))
        card = ui_card(page, on="bg", radius=12)
        card.pack(fill="x", pady=(0, 10), padx=(6, 8))
        inner = ui_frame(card)
        inner.pack(fill="x", padx=16, pady=12)
        self.build_help(inner)

    def build_help(self, f):
        k = self.app.kname
        sub_title = "字幕"
        ui_label(f, "點標題就能展開 / 收起。按 F1 隨時可以打開這裡。", kind="muted",
                 font=FONTS["small"], anchor="w").pack(anchor="w", fill="x", pady=(0, 4))
        for title, text in [
            ("開啟影片", f"・按「開啟檔案」（{k('open')}）可以一次選好幾部，全部會排進播放清單。\n"
                       "・「開啟檔案」旁邊的 ▾：開啟資料夾（整個資料夾的影片照檔名順序加進來，"
                       "不含子資料夾），還有最近開過的影片，點一下直接開。\n"
                       "・也可以直接把影片或資料夾拖進視窗：沒在播就直接播，正在播就只加進清單。\n"
                       "・續播：再開同一部影片時，會從上次看到的地方接著播（設定 → 播放 可以關掉）。"
             ),
            ("播放控制", f"・{k('pause')} 播放／暫停，{k('back')} / {k('fwd')} 往回 / 往前跳"
                       f"（跳幾秒在播放列 ⏭ 旁邊的下拉選單選），{k('back_big')} / {k('fwd_big')} 跳 10 倍。\n"
                       f"・{k('frame_back')} / {k('frame_fwd')} 一格一格看畫面。\n"
                       f"・{k('vol_up')} / {k('vol_down')} 或滑鼠滾輪調音量，點音量數字或按 {k('mute')} 靜音。\n"
                       f"・⏮ / ⏭（{k('prev')} / {k('next')}）換上一部 / 下一部。\n"
                       "・滑鼠在影片上按住 Ctrl 滾動滾輪：對著滑鼠指的地方放大 / 縮小影片；"
                       f"放大後按住左鍵拖曳可以移動畫面，{k('vzoom_reset')} 回到原本大小。\n"
                       "・右上角的「跳到」可以輸入時間：18.30 = 18 分 30 秒，18.30.125 = 再加 125 毫秒。"),
            ("播放清單", "・滑鼠移到影片畫面最右邊，播放清單會滑出來；按「固定」就一直顯示。\n"
                       "・不想要自動滑出來：設定 → 播放清單 可以關掉，改按「播放清單」按鈕打開。\n"
                       "・雙擊播放，長按可以選取（再點別部可以多選），拖曳可以排順序。\n"
                       "・「保留」把整個清單存到收藏；「自動播放」播完接下一部。\n"
                       "・「上一步、下一步」旁邊的選單選怎麼播：照順序或隨機、播完停或整個清單循環，"
                       "或單部循環。隨機時下一部、上一部、播完接下一部都照隨機順序"
                       "（每部輪過一次才會重複）。\n"
                       f"・{k('close')}：有下一部就關掉目前這部、改播下一部。\n"
                       "・設定 → 播放清單 可以選關掉程式時要不要清空。"),
            ("外觀", "・設定 → 外觀 可以換主題色、自己調五個顏色做「自訂主題」，"
                   "也可以匯出主題檔給朋友、匯入朋友的主題。\n"
                   "・字型和字大小（小 / 中 / 大）也在 設定 → 外觀；時間數字固定用等寬字。"),
            ("收藏", "・按 ☆ 把目前這部加進收藏，再按一次移除。\n"
                   "・「收藏清單」可以分組、拖曳整理；雙擊播放清單會展開，雙擊裡面某一部就從那一部開始播。"),
            ("剪輯、匯出", f"・按 {k('clip_a')} 設起點、{k('clip_b')} 設終點（也可以在時間軸上拖），"
                         "再按「匯出」。\n"
                         "・匯出視窗最上面選範圍：「片段」或「整部」（有設起點、終點會先選片段）。\n"
                         "・快速：不重新壓縮，幾秒完成；精準：剛好從起點開始；GIF：做成動圖（只有片段）。\n"
                         "・勾「把字幕放進畫面」：目前顯示的字幕直接畫在影片上（外觀照字幕設定、算進字幕延遲），GIF 也有字幕；只有精準、GIF 能用。\n"
                         "・整部可以轉檔或只取聲音（MP3 等）。"
             ),
            ("擴展畫布（AI 補畫面）", "・先在 設定 → 功能與卡片 打開「擴展畫布」（預設關著）。\n"
                                "・在影片外圍加灰色區域，交給 AI 補上被裁掉的畫面；原畫面不縮放、不裁切、不調色，"
                                "聲音原封不動，幀數和長度跟原片一樣。\n"
                                "・上下左右各自填像素，或在小預覽上拉邊、拉出灰色區域；按住畫面中間可以移動位置。\n"
                                "・選比例（16:9、9:16…）時，拉一邊，另一個方向會自動補到那個比例。\n"
                                "・可以「所有影片共用」，也可以只給這支影片自己的數值。\n"
                                "・打開「預覽」就能邊播邊看；可以另外輸出黑白遮罩，或補到 32 等倍數（只加在灰色區域）。\n"
                                "・「選資料夾」「選影片」（可以多選、分好幾次加）可以一次處理很多支，存成 原檔名_pad.mp4；處理時視窗裡也會顯示進度和剩餘時間。"),
            ("書籤、截圖", f"・按 {k('bookmark')} 加書籤，時間軸上會出現紅色 ▼；「書籤清單」可以跳轉、改備註。\n"
                         "・書籤清單裡按右鍵可以改備註、換顏色（8 種，時間軸跟著變）；按住 Ctrl 可以選好幾個一起換色或刪除。\n"
                         "・影片搬到別的資料夾後，打開時會照檔名自動找回原本的書籤（檔名不能改）。\n"
                         f"・按 {k('shot')} 截圖，格式（PNG / JPG）和存放位置在設定裡選。\n"
                         f"・「框選」（{k('crop')}）：影片先暫停、畫面變暗，在畫面上拖出要的範圍"
                         "（框裡是原色）。框可以拖著移動、拉邊角改大小，旁邊可以選比例"
                         "（16:9、1:1、9:16…）。框好才能播放；之後截圖、匯出（片段、整部、GIF）"
                         "都只輸出框裡的範圍。按 ✕ 或 Esc 取消，換影片也會自動取消。\n"
                         f"・時間軸可以用 {k('zoom_in')} / {k('zoom_out')} 放大縮小，{k('zoom_all')} 看全部。"),
            (sub_title, f"・{k('sub_toggle')} 開關字幕，「選擇字幕」可以換語言或載入字幕檔。\n"
                         "・載入過的字幕檔會記住，下次開同一部自動載入；影片旁邊檔名用影片名開頭的字幕檔"
                         "（例如 電影.srt、電影.中文.srt）也會自動載入。\n"
                         "・字幕檔可以直接拖進播放畫面載入。\n"
                         "・載錯了：按「選擇字幕」，在載入的字幕上按右鍵 →「移除」，以後開這部也不會再載入"
                         "（不會刪掉電腦裡的檔案，要用可以再載入）。\n"
                         "・設定 → 字幕 可以調位置（0 最上、100 最下）、在影片下方留空放字幕，"
                         "還有字幕背景方塊、字型、顏色、外框（有預覽）。\n"
                         f"・字幕跟畫面對不上時，按 {k('sub_earlier')} / {k('sub_later')} 提早 / 延後 0.1 秒。\n"
                         "・「列表」可以看全部字幕，點一下就跳到那個時間，也能搜尋。"
             ),
            ("聲音與畫面", f"・「音軌 ▾」選要聽哪一條聲音（電影、動畫常有好幾種語言），"
                         f"{k('audio_next')} 換下一條。\n"
                         f"・聲音跟畫面對不上時，按 － / ＋ 或 {k('audio_earlier')} / "
                         f"{k('audio_later')} 讓聲音提早 / 延後 0.1 秒；點中間的數字歸零。\n"
                         "・換影片時聲音延遲會自動歸零。\n"
                         "・只取聲音（MP3 等）匯出時，用的是目前選的那條音軌。\n"
                         "・「畫面調整」可以調亮度、對比、飽和度，還有旋轉、翻轉"
                         f"（{k('rotate')} 右轉 90°）。拉了馬上看得到，換影片時自動恢復；"
                         "截圖會照調整後的樣子，匯出時可以勾選要不要套用。\n"
                         f"・「影音資訊」（{k('info')}）看解析度、編碼、檔案大小、音軌，可以整個複製；"
                         "再按一次就關掉。\n"
                         "・滑鼠移到時間軸上會出現那個時間的小圖（設定 → 播放 可以關掉）。"),
            ("全螢幕", f"・按 {k('fullscreen')} 或雙擊畫面進入全螢幕，Esc 離開。\n"
                     "・滑鼠移到畫面最下面會出現工具列，要顯示哪些按鈕在 設定 → 功能與卡片 勾選。"),
            ("有問題時", "・設定 → 環境檢查 可以看缺了哪個配件、會影響什麼功能。"
             ),
        ]:
            self.help_section(f, title, text)

    def help_section(self, parent, title, text):
        box = ui_frame(parent)
        box.pack(fill="x", pady=(6, 0))
        body = ui_label(box, text, font=FONTS["small"], anchor="w", justify="left",
                        wraplength=560)
        head = ui_button(box, f"▸  {title}", None, kind="btn_ghost", height=30,
                         font=FONTS["b"])
        head.configure(anchor="w", text_color=T["tx"])

        def close():
            body.pack_forget()
            head.configure(text=f"▸  {title}")

        def toggle():
            if body.winfo_manager():
                close()
                self.help_open = None
                return
            other = getattr(self, "help_open", None)
            if other is not None:      # 一次只展開一個：先收起前一個
                other()
            body.pack(anchor="w", fill="x", padx=(22, 0), pady=(0, 4))
            head.configure(text=f"▾  {title}")
            self.help_open = close

        head.configure(command=toggle)
        head.pack(fill="x")


def _int_in(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def canvas_sides(d):
    """只取上下左右四個數字（壞掉的當 0）"""
    d = d if isinstance(d, dict) else {}
    return {k: _int_in(d.get(k), 0, CANVAS_MAX, 0) for k, _ in CANVAS_SIDES}


def canvas_own_clean(d):
    """某一支影片自己的數值：上下左右，加上這支自己的比例、補邊方式、模糊強度
    （舊紀錄沒有的就不加，用共用的）"""
    out = canvas_sides(d)
    if isinstance(d, dict):
        if d.get("ratio") in dict(CANVAS_RATIOS):
            out["ratio"] = d["ratio"]
        if d.get("fill") in CANVAS_FILLS:
            out["fill"] = d["fill"]
        if d.get("blur") in dict(CANVAS_BLURS):
            out["blur"] = d["blur"]
    return out


def canvas_clean(d):
    d = d if isinstance(d, dict) else {}
    out = canvas_sides(d)
    out["gray"] = _int_in(d.get("gray"), 0, 255, 128)
    out["align"] = d.get("align") if d.get("align") in dict(CANVAS_ALIGNS) else 0
    out["mask"] = bool(d.get("mask"))
    out["ratio"] = d.get("ratio") if d.get("ratio") in dict(CANVAS_RATIOS) else "自由"
    out["fill"] = d.get("fill") if d.get("fill") in CANVAS_FILLS else "灰色"
    out["blur"] = d.get("blur") if d.get("blur") in dict(CANVAS_BLURS) else "中"
    out["out_dir"] = d.get("out_dir") if isinstance(d.get("out_dir"), str) else ""
    return out


def canvas_ratio(w, h, sides, ratio, reset=None):
    """讓擴展後的大小符合比例 ratio=(寬, 高)：不夠寬就加左右、不夠高就加上下（只會加，不會裁），
    照原本兩邊的分配比例分（兩邊都沒有就平分），都是偶數。
    reset="h" / "v"：先清掉左右 / 上下再重算（使用者正在拉另一個方向的邊）；
    reset="all"：四邊都清掉，從原畫面重算（換比例時用），原本的位置（兩邊怎麼分）照舊"""
    s = canvas_sides(sides)
    if not ratio:
        return s
    for k, _ in CANVAS_SIDES:        # 先都變偶數，算出來的結果才會跟匯出時一樣
        s[k] += s[k] % 2

    def frac(a, b):
        return s[a] / (s[a] + s[b]) if s[a] + s[b] else 0.5
    fv, fh = frac("top", "bottom"), frac("left", "right")
    if reset in ("v", "all"):
        s["top"] = s["bottom"] = 0
    if reset in ("h", "all"):
        s["left"] = s["right"] = 0
    rw, rh = ratio

    def ceil_even(x):
        n = math.ceil(x - 1e-9)
        return n + n % 2
    W, H = w + s["left"] + s["right"], h + s["top"] + s["bottom"]
    want_w, want_h = ceil_even(H * rw / rh), ceil_even(W * rh / rw)
    if W in (want_w, want_w - 1) or H in (want_h, want_h - 1):
        return s               # 已經是這個比例了（只差偶數進位的 1、2 像素）
    if W < want_w:
        need = want_w - W
        a = int(round(need * fh / 2)) * 2
        s["left"] += a
        s["right"] += need - a
    elif H < want_h:
        need = want_h - H
        a = int(round(need * fv / 2)) * 2
        s["top"] += a
        s["bottom"] += need - a
    return s


def _spread(extra, a, b):
    """補到倍數多出來的 extra 像素：兩邊都有加就平分（保持偶數），只有一邊加就全給那邊，
    兩邊都沒加就給右邊 / 下面"""
    if not extra:
        return a, b
    if a and b:
        half = extra // 2 // 2 * 2
        return a + half, b + extra - half
    if a:
        return a + extra, b
    return a, b + extra


def canvas_plan(w, h, sides, align=0, ratio=None):
    """原本 w×h 的畫面，四邊各要加多少 → 實際加的像素（都是偶數，影片編碼需要）和新的大小。
    多補的部分只加在灰色區域，原畫面不動。回傳 {"w", "h", "top", "bottom", "left", "right", "notes"}"""
    s = canvas_ratio(w, h, sides, ratio)
    notes = []
    odd = [name for k, name in CANVAS_SIDES if s[k] % 2]
    for k, _ in CANVAS_SIDES:
        s[k] += s[k] % 2
    if odd:
        notes.append(f"{'、'.join(odd)}是奇數，各多補 1 像素（影片的寬高要是偶數）")
    if w % 2 or h % 2:
        s["right"] += w % 2
        s["bottom"] += h % 2
        notes.append("原片的寬或高是奇數，右邊或下面多補 1 像素")
    W, H = w + s["left"] + s["right"], h + s["top"] + s["bottom"]
    if align:
        ew, eh = -W % align, -H % align
        s["left"], s["right"] = _spread(ew, s["left"], s["right"])
        s["top"], s["bottom"] = _spread(eh, s["top"], s["bottom"])
        if ew or eh:
            notes.append(f"補到 {align} 的倍數：寬多補 {ew}、高多補 {eh}（只加在灰色區域）")
        W, H = W + ew, H + eh
    return dict(s, w=W, h=H, notes=notes)


def canvas_sigma(w, h, blur):
    """邊緣延伸的模糊程度（像素）：照原畫面短邊的比例，大小影片看起來一樣糊"""
    return max(1.0, round(min(w, h) * dict(CANVAS_BLURS).get(blur, 0.04), 1))


def canvas_filter(plan, gray, blur=None, inp="", out=""):
    """FFmpeg 的補邊濾鏡：原畫面放在 (左, 上)，外面填灰色。
    blur 有給（弱 / 中 / 強）= 邊緣延伸：原畫面最外圈的像素往外拉滿補邊區域，再高斯模糊，
    最後把清楚的原畫面疊回去（原畫面本身不會被模糊到）。
    inp / out：前後接的標籤（例如 "[a]"、"[v]"），放進更大的濾鏡串用"""
    g = f"{gray:02x}"
    pad = f"pad={plan['w']}:{plan['h']}:{plan['left']}:{plan['top']}:color=0x{g}{g}{g}"
    if not blur:
        return f"{inp}{pad}{out}"
    w, h = plan["w"] - plan["left"] - plan["right"], plan["h"] - plan["top"] - plan["bottom"]
    smear = (f"fillborders=left={plan['left']}:right={plan['right']}:top={plan['top']}:"
             f"bottom={plan['bottom']}:mode=smear")
    return (f"{inp}split[cvo][cvp];[cvp]{pad},{smear},gblur=sigma={canvas_sigma(w, h, blur)}[cvb];"
            f"[cvb][cvo]overlay={plan['left']}:{plan['top']}:format=auto{out}")


def probe_media(path):
    """用 FFmpeg 讀影片的基本資料（讀不到畫面回傳 None）：
    {"w", "h"（已算進手機直拍的旋轉）, "dur", "vcodec", "pix", "audio": [聲音格式], "kbps", "vkbps"}"""
    ff = find_ffmpeg()
    if not ff:
        return None
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30,
                           creationflags=NO_WINDOW)
    except Exception:
        return None
    err = r.stderr
    line = next((ln for ln in err.splitlines()
                 if re.search(r"Stream #\S+: Video:", ln) and "attached pic" not in ln), None)
    if not line:
        return None
    size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line)
    if not size:
        return None
    w, h = int(size.group(1)), int(size.group(2))
    rot = re.search(r"rotation of (-?[\d.]+) degrees", err) or \
        re.search(r"rotate\s*:\s*(-?\d+)", err)
    if rot and round(abs(float(rot.group(1)))) % 180 == 90:
        w, h = h, w
    pix = re.search(r"\b((?:yuvj?|nv|p0|gbrp?|rgb|bgr|gray)\w*)", line.split("Video:", 1)[1])
    vk = re.search(r", (\d+) kb/s", line)
    tk = re.search(r"bitrate: (\d+) kb/s", err)
    return {"w": w, "h": h, "dur": probe_duration_text(err),
            "vcodec": re.search(r"Video: (\w+)", line).group(1),
            "pix": pix.group(1) if pix else "",
            "audio": re.findall(r"Stream #\S+: Audio: (\w+)", err),
            "kbps": int(tk.group(1)) if tk else None, "vkbps": int(vk.group(1)) if vk else None}


def probe_duration_text(text):
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def canvas_video_args(info):
    """尺寸變了，畫面一定要重新壓縮：用高品質設定（肉眼看不出差別）；
    最高位元率限制在原片的 1.5 倍，檔案大小才會跟原片差不多（灰色區域幾乎不佔空間）。
    10 位元的影片用 H.265 保留 10 位元，其他用 H.264"""
    pix = info.get("pix") or ""
    if re.search(r"1[02](le|be)?$", pix):
        args = ["-c:v", "libx265", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p10le",
                "-tag:v", "hvc1", "-x265-params", "log-level=error"]
    else:
        args = ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p"]
    kbps = info.get("vkbps") or info.get("kbps")
    if kbps:
        args += ["-maxrate", f"{int(kbps * 1.5)}k", "-bufsize", f"{int(kbps * 3)}k"]
    return args


def canvas_cmd(ff, src, out, mask_out, plan, gray, info, blur=None):
    """擴展畫布的 FFmpeg 指令：原畫面不縮放、不裁切、不調色，只在外圍補灰色；
    聲音直接複製；每一格都照原樣保留（幀數、長度跟原片一樣）。
    mask_out：另外輸出黑白遮罩（白色 = 補出來的區域，黑色 = 原畫面）"""
    if mask_out:
        fc = (f"[0:v:0]split=2[a][b];{canvas_filter(plan, gray, blur, '[a]', '[v]')};"
              f"[b]format=yuv420p,lutyuv=y=16:u=128:v=128,"
              f"pad={plan['w']}:{plan['h']}:{plan['left']}:{plan['top']}:color=white[m]")
    else:
        fc = canvas_filter(plan, gray, blur, "[0:v:0]", "[v]")
    cmd = [ff, "-i", src, "-filter_complex", fc, "-map", "[v]", "-map", "0:a?", "-c:a", "copy",
           "-sn", "-dn", "-map_metadata", "0", "-map_chapters", "0", "-fps_mode", "passthrough"]
    cmd += canvas_video_args(info)
    if out.lower().endswith(".mp4"):
        cmd += ["-movflags", "+faststart"]
    cmd.append(out)
    if mask_out:
        cmd += ["-map", "[m]", "-an", "-sn", "-dn", "-fps_mode", "passthrough", "-c:v", "libx264",
                "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                mask_out]
    return cmd


def canvas_outputs(src, audio, mask, out_dir=""):
    """輸出檔名：原檔名_pad.mp4（聲音格式放不進 mp4 時改 mkv）、原檔名_mask.mp4；同名就加 (2)。
    out_dir 空白 = 存在原影片旁邊"""
    base = os.path.splitext(src)[0]
    if out_dir:
        base = os.path.join(out_dir, os.path.basename(base))
    ext = ".mp4" if all(a in MP4_AUDIO for a in audio) else ".mkv"
    folder, stem = os.path.split(base)
    return (unique_path(os.path.join(folder, fit_name(stem, "_pad" + ext))),
            unique_path(os.path.join(folder, fit_name(stem, "_mask.mp4"))) if mask else None)


def canvas_folder_files(folder):
    """資料夾裡的影片（不含子資料夾，也不含做好的 _pad、_mask）"""
    exts = {e.lstrip("*").lower() for e in VIDEO_TYPES[0][1].split()}
    try:
        names = sorted(os.listdir(folder), key=natural_key)
    except OSError:
        return []
    out = []
    for n in names:
        stem, ext = os.path.splitext(n)
        f = os.path.join(folder, n)
        if ext.lower() in exts and os.path.isfile(f) and \
                not re.search(r"_(pad|mask)( \(\d+\))?$", stem):
            out.append(f)
    return out


def extend_image(img, pad, radius):
    """小預覽用的邊緣延伸（跟匯出的 FFmpeg 一樣的做法）：最外圈像素往外拉滿，
    模糊之後再把清楚的原圖貼回去。pad = (左, 上, 右, 下)"""
    from PIL import Image, ImageFilter
    img = img.convert("RGB")
    l, t, r, b = pad
    w, h = img.size
    out = Image.new("RGB", (w + l + r, h + t + b))
    out.paste(img, (l, t))
    if l:
        out.paste(img.crop((0, 0, 1, h)).resize((l, h)), (0, t))
    if r:
        out.paste(img.crop((w - 1, 0, w, h)).resize((r, h)), (l + w, t))
    if t:
        out.paste(out.crop((0, t, out.width, t + 1)).resize((out.width, t)), (0, 0))
    if b:
        out.paste(out.crop((0, t + h - 1, out.width, t + h)).resize((out.width, b)), (0, t + h))
    out = out.filter(ImageFilter.GaussianBlur(max(0.5, radius)))
    out.paste(img, (l, t))
    return out


# ---------- 畫面調整、影音資訊、時間軸預覽 ----------
class CanvasEditor(tk.Canvas):
    """擴展畫布的小預覽：灰色畫布上放原畫面的截圖。
    拉外框的邊 = 加 / 減灰色區域；按住畫面中間拖 = 在畫布裡移動原畫面"""
    EDGE = 9      # 邊的感應範圍（像素）
    SNAP = 10     # 移動時靠近邊緣、正中間多近就吸過去（像素）

    def __init__(self, parent, dlg, width, height):
        k = dlg.app.S
        super().__init__(parent, width=int(width * k), height=int(height * k),
                         highlightthickness=0, bd=0, bg=T["card"])
        self.dlg, self.k = dlg, k
        self.src = None            # 截圖（PIL）
        self.photo = None
        self._photo_key = None
        self.ext_photo = None      # 邊緣延伸時整塊畫好的圖
        self._ext_key = None
        self.drag = None
        self.geo = None            # (比例尺, 原畫面左上角 x, y)
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Motion>", self.on_motion)
        self.bind("<ButtonPress-1>", self.on_press)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<ButtonRelease-1>", self.on_release)

    def boxes(self):
        """(外框, 原畫面) 在小預覽上的位置"""
        size = self.dlg.size()
        if not size or self.geo is None:
            return None
        w, h = size
        s = self.dlg.sides()
        sc, ix, iy = self.geo
        outer = (ix - s["left"] * sc, iy - s["top"] * sc,
                 ix + (w + s["right"]) * sc, iy + (h + s["bottom"]) * sc)
        return outer, (ix, iy, ix + w * sc, iy + h * sc)

    def draw(self):
        self.delete("all")
        size = self.dlg.size()
        cw, ch = self.winfo_width(), self.winfo_height()
        if not size:
            self.geo = None
            self.create_text(cw / 2, ch / 2, text="讀取影片中…" if self.dlg.cur_path() else
                             "開一支影片，或選資料夾、影片，就能在這裡拉出灰色區域",
                             fill=T["mu"], font=FONTS["ui"])
            return
        w, h = size
        s = self.dlg.sides()
        W, H = w + s["left"] + s["right"], h + s["top"] + s["bottom"]
        if self.drag:      # 拖的時候比例尺、原畫面位置固定，滑鼠才會一直對著那條邊
            sc, ix, iy = self.drag["sc"], self.drag["ix"], self.drag["iy"]
        else:
            m = 16 * self.k
            sc = max(0.0001, min((cw - 2 * m) / W, (ch - 2 * m) / H))
            ix = (cw - W * sc) / 2 + s["left"] * sc
            iy = (ch - H * sc) / 2 + s["top"] * sc
        self.geo = (sc, ix, iy)
        outer, img = self.boxes()
        g = self.dlg.app.settings["canvas"]["gray"]
        iw, ih = max(1, round(img[2] - img[0])), max(1, round(img[3] - img[1]))
        blur = self.dlg.blur_value()
        extended = self.src is not None and blur and outer != img
        if extended:
            # 邊緣延伸：整塊（含原畫面）畫成一張圖
            pad = [max(0, round(v)) for v in (img[0] - outer[0], img[1] - outer[1],
                                               outer[2] - img[2], outer[3] - img[3])]
            key = (iw, ih, *pad, id(self.src), blur)
            if self._ext_key != key:
                from PIL import ImageTk
                self.ext_photo = ImageTk.PhotoImage(
                    extend_image(self.src.resize((iw, ih)), pad,
                                 canvas_sigma(w, h, blur) * sc), master=self)
                self._ext_key = key
            self.create_image(img[0] - pad[0], img[1] - pad[1], image=self.ext_photo,
                              anchor="nw")
            self.create_rectangle(*outer, outline=T["bd"])
        else:
            self.create_rectangle(*outer, fill=f"#{g:02x}{g:02x}{g:02x}", outline=T["bd"])
        if extended:
            pass                   # 原畫面已經在上面那張圖裡
        elif self.src is not None:
            if self._photo_key != (iw, ih, id(self.src)):
                from PIL import Image, ImageTk
                self.photo = ImageTk.PhotoImage(self.src.resize((iw, ih), Image.BILINEAR),
                                                master=self)
                self._photo_key = (iw, ih, id(self.src))
            self.create_image(img[0], img[1], image=self.photo, anchor="nw")
        else:
            self.create_rectangle(*img, fill="#3a3a3a", outline="")
            self.create_text((img[0] + img[2]) / 2, (img[1] + img[3]) / 2, text="原畫面",
                             fill="#dddddd", font=FONTS["small"])
        self.create_rectangle(*img, outline=T["ac"], width=max(1, round(2 * self.k)))
        # 四邊中間的小把手（拉這裡）
        x0, y0, x1, y1 = outer
        L, t = 18 * self.k, 3 * self.k
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        for bx in ((mx - L, y0 - t, mx + L, y0 + t), (mx - L, y1 - t, mx + L, y1 + t),
                   (x0 - t, my - L, x0 + t, my + L), (x1 - t, my - L, x1 + t, my + L)):
            self.create_rectangle(*bx, fill=T["pt"], outline="")

    def hit(self, x, y):
        bx = self.boxes()
        if not bx:
            return None
        (x0, y0, x1, y1), (ix0, iy0, ix1, iy1) = bx
        e = self.EDGE * self.k
        if x0 - e <= x <= x1 + e and y0 - e <= y <= y1 + e:
            near = [(abs(y - y0), "top"), (abs(y - y1), "bottom"),
                    (abs(x - x0), "left"), (abs(x - x1), "right")]
            d, side = min(near)
            if d <= e:
                return side
        if ix0 <= x <= ix1 and iy0 <= y <= iy1:
            return "move"
        return None

    def on_motion(self, e):
        k = self.hit(e.x, e.y)
        cur = {"top": "sb_v_double_arrow", "bottom": "sb_v_double_arrow",
               "left": "sb_h_double_arrow", "right": "sb_h_double_arrow",
               "move": "fleur"}.get(k, "")
        if self.cget("cursor") != cur:
            self.configure(cursor=cur)

    def on_press(self, e):
        kind = self.hit(e.x, e.y)
        if not kind or self.geo is None:
            return
        sc, ix, iy = self.geo
        self.drag = dict(kind=kind, x=e.x, y=e.y, start=self.dlg.sides(), sc=sc, ix=ix, iy=iy,
                         ix0=ix, iy0=iy)

    def on_drag(self, e):
        d = self.drag
        if not d:
            return
        sc = d["sc"]
        s = self.dlg.drag_sides(d["kind"], (e.x - d["x"]) / sc, (e.y - d["y"]) / sc, d["start"],
                                self.SNAP * self.k / sc)
        if d["kind"] == "move":    # 外框不動，原畫面跟著滑鼠走
            d["ix"] = d["ix0"] + (s["left"] - d["start"]["left"]) * sc
            d["iy"] = d["iy0"] + (s["top"] - d["start"]["top"]) * sc
        self.dlg.set_sides(s, live=True)

    def on_release(self, e):
        if self.drag:
            self.drag = None
            self.dlg.set_sides(self.dlg.sides())
            self.draw()


class CanvasStrip(tk.Frame):
    """擴展畫布視窗裡的縮圖列：第一格是正在播的影片，後面是選的資料夾裡的影片。
    點一格就在上面的小預覽調整那支；縮圖下面的「共用 / 自己的」點一下就切換"""
    CW, IW, IH, H = 128, 116, 66, 118     # 每格寬、縮圖寬高、整列高（還沒乘縮放）

    def __init__(self, parent, dlg):
        super().__init__(parent, bg=T["card"], bd=0, highlightthickness=0)
        self.dlg, self.k = dlg, dlg.app.S
        self.playing_img = None       # 正在播那支的截圖（PIL）
        self.playing_for = None
        self.photos = {}              # 縮圖：{(路徑, 圖的 id): PhotoImage}
        self.cv = tk.Canvas(self, height=int(self.H * self.k), bg=T["card"], bd=0,
                            highlightthickness=0)
        self.cv.pack(fill="x")
        self.bar = ctk.CTkScrollbar(self, orientation="horizontal", command=self.cv.xview,
                                    height=int(12 * self.k), fg_color=T["card"],
                                    button_color=T["bd"], button_hover_color=T["mu"])
        self.cv.configure(xscrollcommand=self.bar.set)
        self.cv.bind("<Button-1>", self.on_click)
        self.cv.bind("<Button-3>", self.on_right)
        self.cv.bind("<Motion>", self.on_motion)
        self.cv.bind("<MouseWheel>", self.on_wheel)
        self.cv.bind("<Shift-MouseWheel>", self.on_wheel)
        self.cv.bind("<Configure>", lambda e: self.refresh())   # 寬度確定後也要捲到選中的那格

    def items(self):
        dlg = self.dlg
        out = [dlg.app.path] if dlg.has_file() else []
        return out + [f for f in dlg.files if not dlg.is_playing(f)]

    def thumb(self, path, img):
        """縮圖整張放進格子裡（不裁切），旁邊空的地方是黑底"""
        key = (path, id(img))
        ph = self.photos.get(key)
        if ph is None:
            from PIL import Image, ImageTk
            iw, ih = int(self.IW * self.k), int(self.IH * self.k)
            sc = min(iw / img.width, ih / img.height)
            small = img.resize((max(1, round(img.width * sc)), max(1, round(img.height * sc))),
                               Image.BILINEAR)
            box = Image.new("RGB", (iw, ih), (0, 0, 0))
            box.paste(small, ((iw - small.width) // 2, (ih - small.height) // 2))
            ph = self.photos[key] = ImageTk.PhotoImage(box, master=self)
        return ph

    def draw(self):
        cv, k, dlg = self.cv, self.k, self.dlg
        cv.delete("all")
        if cv.cget("bg") != T["card"]:
            cv.configure(bg=T["card"])
            self.configure(bg=T["card"])
        items = self.items()
        if not items:
            self.bar.pack_forget()
            cv.create_text(cv.winfo_width() / 2, self.H * k / 2,
                           text="開一支影片，或在左邊「選資料夾…」「選影片…」，影片就會排在這裡",
                           fill=T["mu"], font=FONTS["small"])
            cv.configure(scrollregion=(0, 0, 0, 0))
            return
        app = dlg.app
        cur = dlg.cur_path()
        cur_key = app.canvas_key(cur) if cur else None
        cw, iw, ih = self.CW * k, self.IW * k, self.IH * k
        for i, p in enumerate(items):
            x0 = i * cw + (cw - iw) / 2
            y0 = 4 * k
            playing = i == 0 and dlg.has_file()
            img = self.playing_img if playing and self.playing_for == p else \
                (dlg.snaps.get(app.canvas_key(p)) or {}).get("img")
            if img is not None:
                cv.create_image(x0, y0, image=self.thumb(p, img), anchor="nw", tags=(f"c{i}",))
            else:
                cv.create_rectangle(x0, y0, x0 + iw, y0 + ih, fill="#3a3a3a", outline="",
                                    tags=(f"c{i}",))
                cv.create_text(x0 + iw / 2, y0 + ih / 2, text="讀取中…", fill="#dddddd",
                               font=FONTS["small"], tags=(f"c{i}",))
            skip = app.canvas_key(p) in dlg.skip
            if skip:       # 打叉：蓋一層暗色，畫大紅 ✕
                cv.create_rectangle(x0, y0, x0 + iw, y0 + ih, fill="#000000", stipple="gray50",
                                    outline="", tags=(f"c{i}",))
                m, lw = 14 * k, max(3, round(4 * k))
                for a, b in (((x0 + m, y0 + m / 2), (x0 + iw - m, y0 + ih - m / 2)),
                             ((x0 + iw - m, y0 + m / 2), (x0 + m, y0 + ih - m / 2))):
                    cv.create_line(*a, *b, fill="#e5484d", width=lw, capstyle="round",
                                   tags=(f"c{i}",))
            if app.canvas_key(p) == cur_key:
                cv.create_rectangle(x0 - 2 * k, y0 - 2 * k, x0 + iw + 2 * k, y0 + ih + 2 * k,
                                    outline=T["ac"], width=max(2, round(3 * k)))
            name = ("▶ " if playing else "") + os.path.basename(p)
            if len(name) > 15:
                name = name[:14] + "…"
            cv.create_text(x0, y0 + ih + 5 * k, text=name, anchor="nw", fill=T["tx"],
                           font=FONTS["small"], tags=(f"c{i}",))
            ty = y0 + ih + 23 * k
            if skip:
                cv.create_text(x0, ty, text="不處理（右鍵取消）", anchor="nw", fill="#e5484d",
                               font=FONTS["small"], tags=(f"c{i}",))
            else:          # 可以點的小標：共用 ↔ 自己的
                own = bool(app.canvas_own(p))
                t = cv.create_text(x0 + 7 * k, ty + 2 * k, text="自己的" if own else "共用",
                                   anchor="nw", fill="#ffffff" if own else T["tx"],
                                   font=FONTS["ui"], tags=(f"t{i}",))
                bx0, by0, bx1, by1 = cv.bbox(t)
                r = cv.create_rectangle(bx0 - 6 * k, by0 - 2 * k, bx1 + 6 * k, by1 + 2 * k,
                                        fill=T["ac"] if own else T["bg"],
                                        outline=T["ac"] if own else T["bd"], tags=(f"t{i}",))
                cv.tag_lower(r, t)
        total = len(items) * cw
        cv.configure(scrollregion=(0, 0, total, self.H * k))
        if total > cv.winfo_width() > 1:
            if not self.bar.winfo_manager():
                self.bar.pack(fill="x")
        elif self.bar.winfo_manager():
            self.bar.pack_forget()

    def refresh(self):
        """換了調整哪一支：重畫，並捲到看得到選中的那格"""
        self.draw()
        items = self.items()
        cur = self.dlg.cur_path()
        if not cur or not items:
            return
        app = self.dlg.app
        keys = [app.canvas_key(p) for p in items]
        if app.canvas_key(cur) not in keys:
            return
        i = keys.index(app.canvas_key(cur))
        cw, total = self.CW * self.k, len(items) * self.CW * self.k
        left, right = (f * total for f in self.cv.xview())
        if i * cw < left or (i + 1) * cw > right:
            self.cv.xview_moveto(max(0, i * cw - (right - left - cw) / 2) / total)

    def on_click(self, e):
        items = self.items()
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        tags = {t for it in self.cv.find_overlapping(x - 2, y - 2, x + 2, y + 2)
                for t in self.cv.gettags(it)}
        i = int(x // (self.CW * self.k))
        if not 0 <= i < len(items):
            return
        if f"t{i}" in tags:
            self.dlg.toggle_own(items[i])
        else:
            self.dlg.select(items[i])

    def on_motion(self, e):
        """滑鼠在「共用 / 自己的」上面時變成手指"""
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        hit = any(t.startswith("t") for it in self.cv.find_overlapping(x, y, x, y)
                  for t in self.cv.gettags(it))
        cur = "hand2" if hit else ""
        if self.cv.cget("cursor") != cur:
            self.cv.configure(cursor=cur)

    def on_right(self, e):
        """右鍵：這支打叉、不參與批量處理（再按一次取消）"""
        items = self.items()
        i = int(self.cv.canvasx(e.x) // (self.CW * self.k))
        if 0 <= i < len(items):
            self.dlg.toggle_skip(items[i])

    def on_wheel(self, e):
        self.cv.xview_scroll(-1 if e.delta > 0 else 1, "units")


class CanvasDialog(Dialog):
    """擴展畫布：在影片外圍加灰色區域（原畫面不縮放、不裁切、不調色），給 AI 補畫面用。
    數值可以打字，也可以在小預覽上拉邊、移動；改了馬上記住、預覽馬上更新。
    可以匯出目前這支，也可以選資料夾或好幾支影片批量處理"""
    OWN, SHARED = "這支影片自己的", "所有影片共用"

    def __init__(self, app):
        super().__init__(app.root, "擴展畫布", modal=False)
        self.app = app
        self.busy = False
        self.files = []
        self._snap_for = None
        self.frac = {}      # 灰色在兩邊怎麼分（見 remember_frac）
        self.sel = None     # 正在調整哪一支：None = 正在播的影片，不然是資料夾裡那支的路徑
        self.snaps = {}     # 資料夾影片的截圖和大小：{canvas_key: {"img", "info"}}
        self.skip = set()   # 右鍵打叉、這次批量不處理的（canvas_key；關掉視窗就清掉）
        self.folder = ""    # 選的資料夾
        self._thumb_todo = deque()
        self._thumb_lock = threading.Lock()
        self._thumb_busy = False
        c = app.settings["canvas"]
        W = 460
        cols = ui_frame(self.body, on="bg")
        cols.pack(fill="both", expand=True)
        left = ui_frame(cols, on="bg")
        left.pack(side="left", fill="y")
        right = ui_frame(cols, on="bg")
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))

        box = self.section("四邊各加多少像素", parent=left)
        r = ui_frame(box)
        r.pack(fill="x", pady=(0, 8))
        self.scope = Pill(r, [self.SHARED, self.OWN], command=self.on_scope)
        self.scope.pack(side="left")
        self.scope_note = ui_label(r, "", kind="muted", font=FONTS["small"])
        self.scope_note.pack(side="left", padx=(10, 0))
        r = ui_frame(box)
        r.pack(fill="x", pady=(0, 8))
        ui_label(r, "比例", width=40, anchor="w").pack(side="left")
        self.ratio = Pill(r, [n for n, _ in CANVAS_RATIOS], c["ratio"], command=self.on_ratio)
        self.ratio.pack(side="left")
        r = ui_frame(box)
        r.pack(fill="x", pady=(0, 8))
        ui_label(r, "補邊", width=40, anchor="w").pack(side="left")
        self.fill = Pill(r, CANVAS_FILLS, c["fill"], command=self.on_fill)
        self.fill.pack(side="left")
        self.blur_row = ui_frame(r)
        ui_label(self.blur_row, "模糊", kind="muted").pack(side="left", padx=(14, 6))
        self.blur = Pill(self.blur_row, [n for n, _ in CANVAS_BLURS], c["blur"],
                         command=self.on_blur)
        self.blur.pack(side="left")
        grid = ui_frame(box)
        grid.pack(fill="x")
        self.entries = {}
        for i, (k, name) in enumerate(CANVAS_SIDES):
            cell = ui_frame(grid)
            cell.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 24), pady=3)
            ui_label(cell, name, width=26, anchor="w").pack(side="left")
            e = styled(ctk.CTkEntry(cell, width=84, height=32, corner_radius=10,
                                    font=FONTS["mono"]), "entry")
            e.pack(side="left")
            e.bind("<KeyRelease>", lambda ev, k=k: self.on_edit(k))
            e.bind("<FocusOut>", lambda ev, k=k: self.on_edit(k, final=True))
            e.bind("<Return>", lambda ev, k=k: self.on_edit(k, final=True))
            ui_label(cell, "像素", kind="muted").pack(side="left", padx=(6, 0))
            self.entries[k] = e
        r = ui_frame(box)
        r.pack(fill="x", pady=(8, 0))
        ui_button(r, "全部歸零", self.zero, width=80).pack(side="left")
        self.preview_sw = ui_switch(r, "在播放畫面預覽", command=self.on_preview,
                                    value=app.canvas_preview)
        self.preview_sw.pack(side="left", padx=(16, 0))
        self.summary = ui_label(box, "", anchor="w", justify="left", wraplength=W)
        self.summary.pack(fill="x", pady=(8, 0))

        box = self.section("灰色和輸出（所有影片共用）", parent=left)
        r = ui_frame(box)
        r.pack(fill="x", pady=2)
        ui_label(r, "灰色值", width=70, anchor="w").pack(side="left")
        self.gray = styled(ctk.CTkEntry(r, width=64, height=32, corner_radius=10,
                                        font=FONTS["mono"]), "entry")
        self.gray.insert(0, str(c["gray"]))
        self.gray.pack(side="left")
        self.gray.bind("<KeyRelease>", lambda ev: self.on_global())
        self.gray.bind("<FocusOut>", lambda ev: self.on_global(final=True))
        self.swatch = tk.Frame(r, width=26, height=22, bd=1, relief="solid")
        self.swatch.pack(side="left", padx=8)
        ui_label(r, "0 黑 ～ 255 白，預設 128（中性灰）", kind="muted",
                 font=FONTS["small"]).pack(side="left")
        r = ui_frame(box)
        r.pack(fill="x", pady=(6, 2))
        ui_label(r, "補到倍數", width=70, anchor="w").pack(side="left")
        self.align = ui_option(r, [n for _, n in CANVAS_ALIGNS], dict(CANVAS_ALIGNS)[c["align"]],
                               lambda v: self.on_global(), 150)
        self.align.pack(side="left")
        ui_label(r, "AI 要求寬高是某個數的倍數時用", kind="muted",
                 font=FONTS["small"]).pack(side="left", padx=(8, 0))
        self.mask = ui_check(box, "另外輸出遮罩影片（白色 = 要補的地方，黑色 = 原畫面）",
                             value=c["mask"], command=self.on_global)
        self.mask.pack(anchor="w", pady=(8, 0))
        ui_label(box, "存成「原檔名_pad.mp4」（遮罩：「原檔名_mask.mp4」），存到最下面的存檔位置。"
                      "原畫面不縮放、不裁切、不調色；聲音原封不動，幀數和長度跟原片一樣。",
                 kind="muted", font=FONTS["small"], anchor="w", justify="left",
                 wraplength=W).pack(fill="x", pady=(6, 0))

        box = self.section("批量處理", parent=left)
        r = ui_frame(box)
        r.pack(fill="x")
        ui_button(r, "選資料夾…", self.pick_folder, width=90).pack(side="left")
        ui_button(r, "選影片…", self.pick_files, width=80).pack(side="left", padx=(6, 0))
        self.clear_btn = ui_button(r, "清空", self.clear_files, width=56)
        self.folder_label = ui_label(r, "還沒選（可以分好幾次加）", kind="muted", anchor="w")
        self.folder_label.pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.batch_row = ui_frame(box)
        ui_button(self.batch_row, "這次存到…", lambda: self.run_batch(pick=True),
                  width=90).pack(side="right")
        self.batch_btn = ui_button(self.batch_row, "開始批量處理", self.run_batch, "btn_primary",
                                   width=130)
        self.batch_btn.pack(side="right", padx=(0, 8))
        self.batch_note = ui_label(box, "選的影片排在右邊預覽下面（資料夾、影片可以分好幾次加，"
                                        "不含子資料夾）。沒有自己數值的用「所有影片共用」"
                                        "（比例會照每支的大小各自補）；要個別調整就點那支的縮圖，"
                                        "點縮圖下面的「共用」切成「自己的」再拉（比例也可以各自選）。"
                                        "縮圖按右鍵打叉＝這支不處理。",
                                   kind="muted", font=FONTS["small"], anchor="w",
                                   justify="left", wraplength=W)

        # 右邊：小預覽（拉邊、移動）
        box = self.section("拉邊加灰色、按住畫面移動", parent=right)
        self.editor = CanvasEditor(box, self, 420, 360)
        self.editor.pack(fill="both", expand=True)
        r = ui_frame(box)
        r.pack(fill="x", pady=(8, 0))
        for text, where in (("靠上", "top"), ("靠下", "bottom"), ("靠左", "left"),
                            ("靠右", "right"), ("置中", "center")):
            ui_button(r, text, lambda w=where: self.place(w), width=46).pack(side="left",
                                                                            padx=(0, 4))
        self.snap_btn = ui_button(r, "換成目前畫面", lambda: self.load_snapshot(force=True),
                                  width=96)
        self.snap_btn.pack(side="right")
        # 縮圖列：第一格是正在播的影片，後面是批量清單裡的影片，點了就在上面調整那支
        self.strip = CanvasStrip(box, self)
        self.strip.pack(fill="x", pady=(10, 0))
        # 進度（匯出、批量處理時才出現）：視窗會擋住主畫面右下角的進度條，這裡也放一份
        self.job_row = ui_frame(box)
        r = ui_frame(self.job_row)
        r.pack(fill="x")
        self.job_text = ui_label(r, "", anchor="w")
        self.job_text.pack(side="left", fill="x", expand=True)
        self.job_x = ui_button(r, "✕ 取消", app.cancel_click, width=64, height=28)
        self.job_x.pack(side="right")
        self.job_bar = styled(ctk.CTkProgressBar(self.job_row, height=10, corner_radius=5),
                              "progress")
        self.job_bar.pack(fill="x", pady=(6, 0))
        self.job_bar.set(0)
        self.job_mode = "determinate"

        # 最下面一排：存檔位置（輸入框裡面有「選擇…」）、匯出這支、這次存到…、關閉
        row = ui_frame(self.body, on="bg")
        row.pack(fill="x", pady=(4, 0))
        ui_label(row, "存檔位置", on="bg").pack(side="left", padx=(0, 8))
        for text, cmd, kind in (("關閉", self.destroy, "btn"),
                                ("這次存到…", lambda: self.export_one(pick=True), "btn"),
                                ("匯出這支", self.export_one, "btn_primary")):
            ui_button(row, text, cmd, kind=kind, on="bg", width=84).pack(side="right",
                                                                          padx=(8, 0))
        field = ctk.CTkFrame(row, corner_radius=10, border_width=2, height=36,
                             fg_color=T["card"], border_color=T["bd"], bg_color=T["bg"])
        field.pack(side="left", fill="x", expand=True)
        self.dir_entry = styled(ctk.CTkEntry(field, height=30, border_width=0, corner_radius=8,
                                             font=FONTS["ui"],
                                             placeholder_text="空白 = 存在原影片旁邊"), "entry")
        self.dir_entry.pack(side="left", fill="x", expand=True, padx=(4, 4), pady=3)
        ui_button(field, "選擇…", self.pick_out_dir, width=56, height=28).pack(
            side="right", padx=(0, 4), pady=3)
        if c.get("out_dir"):
            self.dir_entry.insert(0, c["out_dir"])
        self.dir_entry.bind("<KeyRelease>", lambda ev: self.on_out_dir())
        self.dir_entry.bind("<FocusOut>", lambda ev: self.on_out_dir())
        app.add_hotkey_tag(self)
        self.load()
        self.show_job(*getattr(app, "job_state", (None,)))   # 開視窗時已經在跑的工作

    def show_job(self, text, pct=None, left=None):
        """主畫面的進度（app.set_job）同步到這裡；text=None：沒有工作，整塊收起來"""
        if text is None:
            if self.job_mode != "determinate":
                self.job_bar.stop()
                self.job_bar.configure(mode="determinate")
                self.job_mode = "determinate"
            self.job_row.pack_forget()
            return
        if not self.job_row.winfo_manager():
            self.job_row.pack(fill="x", pady=(12, 0))
        if pct is None:
            self.job_text.configure(text=text + "…")
            if self.job_mode != "indeterminate":
                self.job_bar.configure(mode="indeterminate")
                self.job_bar.start()
                self.job_mode = "indeterminate"
        else:
            self.job_text.configure(text=f"{text}　{pct:.0f}%" + (f"　約剩 {left}" if left else ""))
            if self.job_mode != "determinate":
                self.job_bar.stop()
                self.job_bar.configure(mode="determinate")
                self.job_mode = "determinate"
            self.job_bar.set(max(0, min(100, pct)) / 100)

    def _show(self):
        super()._show()
        # 放在主視窗右上角，不要擋住畫面中間
        p = self.app.root
        x = p.winfo_rootx() + p.winfo_width() - self.winfo_width() - int(40 * self.app.S)
        y = p.winfo_rooty() + int(30 * self.app.S)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def destroy(self):
        if self.app.canvas_dlg is self:
            self.app.canvas_dlg = None
        super().destroy()

    # ----- 數值 -----
    def has_file(self):
        app = self.app
        return bool(app.path)

    def cur_path(self):
        """正在調整的那支影片（沒有就是 None）"""
        if self.sel:
            return self.sel
        return self.app.path if self.has_file() else None

    def is_playing(self, path=None):
        """這支是不是正在播的那支（它改了播放畫面會跟著預覽）"""
        path = path or self.cur_path()
        app = self.app
        return bool(path) and self.has_file() and app.canvas_key(path) == app.canvas_key()

    def select(self, path):
        """點縮圖：換成調整這支（None 或正在播的 = 正在播的那支）"""
        self.sel = None if path is None or self.is_playing(path) else path
        self.load()

    def size(self):
        p = self.cur_path()
        if not p:
            return None
        if self.is_playing(p):
            return self.app.get_media()["size"]
        snap = self.snaps.get(self.app.canvas_key(p))
        return (snap["info"]["w"], snap["info"]["h"]) if snap and snap["info"] else None

    def ratio_name(self):
        """正在改的那組數值用的比例（這支自己的，或共用的）"""
        r = self.target().get("ratio")
        return r if r in dict(CANVAS_RATIOS) else self.app.settings["canvas"]["ratio"]

    def ratio_value(self):
        return dict(CANVAS_RATIOS)[self.ratio_name()]

    def fill_name(self):
        """正在改的那組數值用的補邊方式（灰色 / 邊緣延伸）"""
        f = self.target().get("fill")
        return f if f in CANVAS_FILLS else self.app.settings["canvas"]["fill"]

    def blur_name(self):
        b = self.target().get("blur")
        return b if b in dict(CANVAS_BLURS) else self.app.settings["canvas"]["blur"]

    def blur_value(self):
        """小預覽用：邊緣延伸時的模糊強度，灰色是 None"""
        return self.blur_name() if self.fill_name() == "邊緣延伸" else None

    def show_fill(self):
        self.fill.set(self.fill_name())
        self.blur.set(self.blur_name())
        if self.fill_name() == "邊緣延伸":
            self.blur_row.pack(side="left")
        else:
            self.blur_row.pack_forget()

    def on_fill(self, v):
        self.target()["fill"] = v      # 選「這支自己的」時只改這支
        self.fill_changed()

    def on_blur(self, v):
        self.target()["blur"] = v
        self.fill_changed()

    def fill_changed(self):
        self.show_fill()
        self.app.canvas_changed()
        self.editor.draw()

    def new_own(self):
        """切成「這支自己的」時的起始值：照抄共用的上下左右、比例、補邊方式"""
        c = self.app.settings["canvas"]
        return dict(canvas_sides(c), ratio=c["ratio"], fill=c["fill"], blur=c["blur"])

    def target(self):
        """現在改的是哪一組數值：這支影片自己的，或所有影片共用的"""
        app = self.app
        p = self.cur_path()
        if self.scope.get() == self.OWN and p:
            return app.settings["canvas_files"].setdefault(app.canvas_key(p), self.new_own())
        return app.settings["canvas"]

    def sides(self):
        return canvas_sides(self.target())

    def load(self):
        """照目前開的影片重新填數值（換影片時也會叫這裡）"""
        app = self.app
        if self.sel and not os.path.isfile(self.sel):
            self.sel = None
        p = self.cur_path()
        own = app.canvas_own(p) if p else None
        self.scope.set(self.OWN if own else self.SHARED)
        self.ratio.set(self.ratio_name())
        self.show_fill()
        if not p:
            note = "（還沒開影片）"
        elif self.is_playing(p):
            note = "正在播的這支"
        else:
            note = os.path.basename(p)
            note = note if len(note) <= 24 else note[:22] + "…"
        self.scope_note.configure(text=note)
        # 「換成目前畫面」只有正在播的那支才有意義
        if self.is_playing(p):
            self.snap_btn.pack(side="right")
        else:
            self.snap_btn.pack_forget()
        self.show_sides(self.sides())
        self.update_swatch()
        self.update_summary()
        if bool(self.preview_sw.get()) != app.canvas_preview:
            (self.preview_sw.select if app.canvas_preview else self.preview_sw.deselect)()
        self.load_snapshot()
        self.editor.draw()
        self.strip.refresh()

    def show_sides(self, sides, skip=None):
        self.busy = True
        for k, e in self.entries.items():
            if k != skip and e.get() != str(sides[k]):
                e.delete(0, "end")
                e.insert(0, str(sides[k]))
        self.busy = False

    def set_sides(self, sides, live=False, skip=None):
        """改數值。live=True：拖曳中（先不存檔、不更新播放畫面，放開再做）"""
        tgt = self.target()
        for k, _ in CANVAS_SIDES:
            tgt[k] = sides[k]
        self.show_sides(sides, skip)
        self.update_summary()
        self.editor.draw()
        if not live:
            self.app.canvas_changed()
            self.strip.draw()

    def fit_ratio(self, sides, reset=None):
        size, ratio = self.size(), self.ratio_value()
        if size and ratio:
            return canvas_ratio(size[0], size[1], sides, ratio, reset)
        return canvas_sides(sides)

    def drag_sides(self, kind, dx, dy, start, snap):
        """拖曳後的新數值（dx、dy 是原影片的像素）"""
        def even(v):
            return max(0, int(round(v / 2)) * 2)
        s = dict(start)
        if kind == "move":
            for a, b, dv in (("left", "right", dx), ("top", "bottom", dy)):
                tot = start[a] + start[b]
                v = min(tot, max(0, start[a] + dv))
                # 靠近邊緣、正中間就吸過去（灰色很少時三個點很近，吸到最近的那個）
                near = min((0, tot / 2, tot), key=lambda t: abs(v - t))
                if abs(v - near) <= snap:
                    v = near
                v = min(tot, even(v))
                s[a], s[b] = v, tot - v
            return s
        dv = {"top": -dy, "bottom": dy, "left": -dx, "right": dx}[kind]
        s[kind] = even(start[kind] + dv)
        return self.fit_ratio(s, "h" if kind in ("top", "bottom") else "v")

    def on_edit(self, key, final=False):
        if self.busy:
            return
        raw = self.entries[key].get().strip()
        v = _int_in(raw or 0, 0, CANVAS_MAX, None)
        s = self.sides()
        if v is not None:
            s[key] = v
        s = self.fit_ratio(s, "h" if key in ("top", "bottom") else "v")
        self.set_sides(s, skip=None if final else key)

    def zero(self):
        self.set_sides(self.fit_ratio({k: 0 for k, _ in CANVAS_SIDES}))

    def place(self, where):
        """快速對齊：灰色全部放到另一邊，或置中"""
        s = self.sides()
        th, tv = s["left"] + s["right"], s["top"] + s["bottom"]
        if where == "top":
            s["top"], s["bottom"] = 0, tv
        elif where == "bottom":
            s["top"], s["bottom"] = tv, 0
        elif where == "left":
            s["left"], s["right"] = 0, th
        elif where == "right":
            s["left"], s["right"] = th, 0
        else:
            s["left"] = th // 2 // 2 * 2
            s["right"] = th - s["left"]
            s["top"] = tv // 2 // 2 * 2
            s["bottom"] = tv - s["top"]
        # 那個方向現在沒有灰色也記住，之後換比例補出來時就放在這一邊
        self.frac.update({"top": {"v": 0}, "bottom": {"v": 1}, "left": {"h": 0},
                          "right": {"h": 1}, "center": {"v": 0.5, "h": 0.5}}[where])
        self.set_sides(s)

    def on_ratio(self, v):
        self.target()["ratio"] = v     # 選「這支自己的」時只改這支的比例
        # 從原畫面重算（不是接著目前的數值補），來回換比例數值才不會越來越大；「自由」不動數值
        cur = self.sides()
        self.remember_frac(cur)
        s = self.fit_ratio(cur, "all")
        for a, b, key in self.PAIRS:     # 換到另一個方向再換回來，位置也照舊
            tot = s[a] + s[b]
            if tot and key in self.frac:
                s[a] = int(round(tot * self.frac[key] / 2)) * 2
                s[b] = tot - s[a]
        self.set_sides(s)

    PAIRS = (("top", "bottom", "v"), ("left", "right", "h"))

    def remember_frac(self, s):
        """記住灰色在兩邊怎麼分（0 = 全在下面 / 右邊，1 = 全在上面 / 左邊）"""
        for a, b, key in self.PAIRS:
            if s[a] + s[b]:
                self.frac[key] = s[a] / (s[a] + s[b])

    def on_scope(self, v):
        app = self.app
        p = self.cur_path()
        if v == self.OWN and not p:
            self.scope.set(self.SHARED)
            self.scope_note.configure(text="要先開一支影片，或選資料夾、影片")
            return
        if v == self.OWN:
            app.settings["canvas_files"].setdefault(app.canvas_key(p), self.new_own())
        else:
            app.settings["canvas_files"].pop(app.canvas_key(p), None)
        app.canvas_changed()
        self.load()

    def on_global(self, final=False):
        if self.busy:
            return
        c = self.app.settings["canvas"]
        g = _int_in(self.gray.get().strip(), 0, 255, None)
        if g is not None:
            c["gray"] = g
        if final and self.gray.get() != str(c["gray"]):
            self.gray.delete(0, "end")
            self.gray.insert(0, str(c["gray"]))
        names = {n: a for a, n in CANVAS_ALIGNS}
        c["align"] = names.get(self.align.get(), 0)
        c["mask"] = bool(self.mask.get())
        self.update_swatch()
        self.app.canvas_changed()
        self.update_summary()
        self.editor.draw()

    def update_swatch(self):
        g = self.app.settings["canvas"]["gray"]
        self.swatch.configure(bg=f"#{g:02x}{g:02x}{g:02x}")

    def update_summary(self):
        size = self.size()
        if not size:
            self.summary.configure(text="讀取影片中…" if self.cur_path() else
                                   "開一支影片，或選資料夾、影片，就能看到擴展後的大小。")
            return
        w, h = size
        plan = self.app.canvas_plan_for(size, self.cur_path())
        if (plan["w"], plan["h"]) == (w, h):
            self.summary.configure(text=f"原本 {w}×{h}，還沒加任何灰色區域。")
            return
        lines = [f"原本 {w}×{h} → 擴展後 {plan['w']}×{plan['h']}",
                 "實際加：" + "、".join(f"{n} {plan[k]}" for k, n in CANVAS_SIDES)]
        self.summary.configure(text="\n".join(lines + plan["notes"]))

    def on_preview(self):
        self.app.set_canvas_preview(bool(self.preview_sw.get()))

    def load_snapshot(self, force=False):
        """小預覽用的截圖：用 FFmpeg 從原檔截目前這一格（不含畫面調整、灰邊）"""
        app = self.app
        p = self.cur_path()
        if not p:
            self.editor.src = None
            self._snap_for = None
            return
        if not self.is_playing(p):       # 資料夾裡的影片：用縮圖那張（還沒好就先排第一個做）
            self._snap_for = p
            snap = self.snaps.get(app.canvas_key(p))
            self.editor.src = snap["img"] if snap else None
            if not snap:
                self.want_thumb(p, first=True)
            return
        if not force and self.strip.playing_for == app.path and self.strip.playing_img:
            self._snap_for = app.path           # 從資料夾那支點回來：用之前截好的
            self.editor.src = self.strip.playing_img
            return
        if (self._snap_for == app.path or not app.loaded) and not force:
            return
        self._snap_for = path = app.path
        ff = find_ffmpeg()
        if not ff:
            return
        pos = app.cur_pos() or 0
        out = os.path.join(CACHE_DIR, "canvas_snap.png")

        def work():
            img = None
            for at in (pos, 0):
                try:
                    os.makedirs(CACHE_DIR, exist_ok=True)
                    subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", path,
                                    "-frames:v", "1", "-vf", "scale=480:-2", out],
                                   capture_output=True, timeout=30, creationflags=NO_WINDOW)
                    from PIL import Image
                    with Image.open(out) as im:
                        img = im.convert("RGB")
                    break
                except Exception:
                    continue

            def done():
                if not self.winfo_exists():
                    return
                if app.path == path and img is not None:
                    self.strip.playing_img, self.strip.playing_for = img, path
                    self.strip.draw()
                if self._snap_for == path:
                    self.editor.src = img
                    self.editor.draw()
            app.q.put(("call", done))
        threading.Thread(target=work, daemon=True).start()

    # ----- 資料夾影片的截圖（背景一支一支做） -----
    def want_thumb(self, path, first=False):
        key = self.app.canvas_key(path)
        if key in self.snaps:
            return
        with self._thumb_lock:
            if path in self._thumb_todo:
                if not first:
                    return
                self._thumb_todo.remove(path)
            (self._thumb_todo.appendleft if first else self._thumb_todo.append)(path)
            if self._thumb_busy:
                return
            self._thumb_busy = True
        threading.Thread(target=self._thumb_work, daemon=True).start()

    def _thumb_work(self):
        ff = find_ffmpeg()
        out = os.path.join(CACHE_DIR, "canvas_thumb.png")
        while True:
            with self._thumb_lock:
                if not self._thumb_todo:
                    self._thumb_busy = False
                    return
                path = self._thumb_todo.popleft()
            info = probe_media(path) if ff else None
            img = None
            if info:
                at = (info["dur"] or 0) * 0.1      # 取 10% 的地方，避開開頭的黑畫面
                for t in (at, 0):
                    try:
                        os.makedirs(CACHE_DIR, exist_ok=True)
                        subprocess.run([ff, "-y", "-loglevel", "error", "-ss", f"{t:.3f}",
                                        "-i", path, "-frames:v", "1", "-vf", "scale=480:-2", out],
                                       capture_output=True, timeout=30, creationflags=NO_WINDOW)
                        from PIL import Image
                        with Image.open(out) as im:
                            img = im.convert("RGB")
                        break
                    except Exception:
                        continue
            self.app.q.put(("call", lambda p=path, i=img, f=info: self.got_thumb(p, i, f)))

    def got_thumb(self, path, img, info):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        key = self.app.canvas_key(path)
        self.snaps[key] = {"img": img, "info": info}
        self.strip.draw()
        if self.cur_path() and self.app.canvas_key(self.cur_path()) == key and \
                not self.is_playing():
            self.editor.src = img
            self.show_sides(self.sides())
            self.update_summary()
            self.editor.draw()

    # ----- 匯出 -----
    def ask_dir(self, title):
        """用檔案總管選資料夾（沒選回傳 None）"""
        cur = self.dir_entry.get().strip().strip('"')
        start = cur if cur and os.path.isdir(cur) else (
            os.path.dirname(self.app.path) if self.has_file() else None)
        folder = filedialog.askdirectory(title=title, parent=self, initialdir=start)
        return os.path.normpath(folder) if folder else None

    def pick_out_dir(self):
        """「選擇…」：選好的資料夾填進存檔位置（以後都存那裡）"""
        folder = self.ask_dir("選擇存檔位置（以後都存到這裡）")
        if folder:
            self.dir_entry.delete(0, "end")
            self.dir_entry.insert(0, folder)
            self.on_out_dir()

    def on_out_dir(self):
        c = self.app.settings["canvas"]
        v = self.dir_entry.get().strip()
        if c.get("out_dir", "") != v:
            c["out_dir"] = v
            self.app.save_settings()

    def export_one(self, pick=False):
        """匯出這支；pick=True：「這次存到…」先選資料夾（只有這一次，存檔位置不變）"""
        p = self.cur_path()
        if not p:
            messagebox.showinfo("擴展畫布", "先開一支電腦裡的影片，或選資料夾、影片。", parent=self)
            return
        self.on_out_dir()
        folder = None
        if pick:
            folder = self.ask_dir("這次存到哪個資料夾")
            if not folder:
                return
        self.app.canvas_export([p], folder, parent=self)

    def pick_folder(self):
        app = self.app
        start = app.settings.get("last_open_dir") or None
        folder = filedialog.askdirectory(title="選擇要批量處理的資料夾", parent=self,
                                         initialdir=start if start and os.path.isdir(start)
                                         else None, mustexist=True)
        if not folder:
            return
        found = canvas_folder_files(folder)
        if not found:
            messagebox.showinfo("擴展畫布", "這個資料夾裡沒有影片（不含子資料夾）。", parent=self)
            return
        self.folder = folder
        self.add_files(found)

    def pick_files(self):
        """用檔案總管挑影片（Ctrl / Shift 可以一次選好幾支），加進清單"""
        app = self.app
        start = self.folder or app.settings.get("last_open_dir") or None
        paths = filedialog.askopenfilenames(title="選擇要批量處理的影片（可以多選）", parent=self,
                                            initialdir=start if start and os.path.isdir(start)
                                            else None,
                                            filetypes=[VIDEO_TYPES[0], ("所有檔案", "*.*")])
        if not paths:
            return
        paths = [os.path.normpath(p) for p in paths if os.path.isfile(p)]
        if paths:
            self.folder = os.path.dirname(paths[0])
            self.add_files(paths)

    def add_files(self, paths):
        """加進批量清單（已經在清單裡的不重複加）"""
        app = self.app
        have = {app.canvas_key(f) for f in self.files}
        new = []
        for p in paths:
            k = app.canvas_key(p)
            if k not in have:
                have.add(k)
                new.append(p)
        self.files = self.files + new
        if not self.has_file() and not self.sel and self.files:
            self.sel = self.files[0]       # 沒有在播影片：直接調整清單的第一支
        for f in new:
            self.want_thumb(f)
        self.refresh_list()
        self.load()
        if paths and not new:
            app.status.config(text="擴展畫布：選的影片都已經在清單裡了")

    def clear_files(self):
        """清空批量清單"""
        self.files = []
        self.skip.clear()
        self.folder = ""
        self.sel = None
        self.refresh_list()
        self.load()

    def refresh_list(self):
        """左邊批量處理那一區：有選影片才出現說明和按鈕"""
        if not self.files:
            for w in (self.batch_row, self.batch_note, self.clear_btn):
                w.pack_forget()
            self.folder_label.configure(text="還沒選（可以分好幾次加）")
            return
        if not self.clear_btn.winfo_manager():
            self.clear_btn.pack(side="left", padx=(6, 0), before=self.folder_label)
        self.batch_note.pack(fill="x", pady=(6, 0))
        self.batch_row.pack(fill="x", pady=(8, 0))
        n = len(self.batch_files())
        skipped = len(self.files) - n
        self.batch_btn.configure(text=f"開始批量處理（{n} 支）")
        dirs = {os.path.normcase(os.path.dirname(f)) for f in self.files}
        if len(dirs) == 1:
            f = os.path.dirname(self.files[0])   # 路徑太長只顯示後面，不然整個視窗會被撐寬
            f = f if len(f) <= 28 else "…" + f[-27:]
            where = f
        else:
            where = f"來自 {len(dirs)} 個資料夾"
        self.folder_label.configure(text=f"{where}（{len(self.files)} 支" +
                                    (f"，{skipped} 支不處理）" if skipped else "）"))

    def keep_state(self):
        """換主題重開視窗前，記下選的資料夾、調整哪一支、打叉、截圖"""
        return dict(folder=self.folder, files=list(self.files), sel=self.sel,
                    skip=set(self.skip), snaps=dict(self.snaps))

    def restore_state(self, st):
        self.folder, self.files, self.sel = st["folder"], st["files"], st["sel"]
        self.skip, self.snaps = st["skip"], st["snaps"]
        self.refresh_list()
        self.load()

    def batch_files(self):
        """批量要做的：資料夾裡沒打叉的"""
        app = self.app
        return [f for f in self.files if app.canvas_key(f) not in self.skip]

    def toggle_skip(self, path):
        """右鍵：資料夾裡的影片打叉 / 取消打叉"""
        app = self.app
        key = app.canvas_key(path)
        if key not in {app.canvas_key(f) for f in self.files}:
            app.status.config(text="擴展畫布：這支不在批量清單裡，本來就不會批量處理")
            return
        if key in self.skip:
            self.skip.discard(key)
        else:
            self.skip.add(key)
        self.refresh_list()
        self.strip.draw()

    def toggle_own(self, f):
        """縮圖下面的小標：共用 → 自己的（從共用的數值開始）；自己的 → 回共用。
        順便換成調整這支"""
        app = self.app
        files = app.settings["canvas_files"]
        key = app.canvas_key(f)
        if key in files:
            files.pop(key)
        else:
            files[key] = self.new_own()
        app.canvas_changed()
        self.select(f)

    def run_batch(self, pick=False):
        todo = self.batch_files()
        if not todo:
            if self.files:
                messagebox.showinfo("擴展畫布", "全部都打叉了，沒有要處理的影片。", parent=self)
            return
        self.on_out_dir()
        folder = None
        if pick:
            folder = self.ask_dir("這次批量處理存到哪個資料夾")
            if not folder:
                return
        self.app.canvas_export(todo, folder, parent=self)


class CanvasPart:
    """主畫面：擴展畫布"""

    # ================= 擴展畫布 =================
    def canvas_key(self, path=None):
        return os.path.normcase(os.path.abspath(path or self.path))

    def canvas_own(self, path=None):
        """這支影片自己的數值（沒有就是 None，用共用的）"""
        if not (path or self.path):
            return None
        return self.settings["canvas_files"].get(self.canvas_key(path))

    def canvas_sides_for(self, path=None):
        return self.canvas_own(path) or canvas_sides(self.settings["canvas"])

    def canvas_ratio_name(self, path=None):
        """這支用的比例：有自己的數值就用自己的比例，不然用共用的"""
        own = self.canvas_own(path)
        if own and own.get("ratio") in dict(CANVAS_RATIOS):
            return own["ratio"]
        return self.settings["canvas"]["ratio"]

    def canvas_blur_for(self, path=None):
        """這支的補邊方式：灰色 = None，邊緣延伸 = 模糊強度（弱 / 中 / 強）。
        有自己的數值就用自己的設定，不然用共用的"""
        c = self.settings["canvas"]
        own = self.canvas_own(path) or {}
        fill = own.get("fill") if own.get("fill") in CANVAS_FILLS else c["fill"]
        if fill != "邊緣延伸":
            return None
        return own.get("blur") if own.get("blur") in dict(CANVAS_BLURS) else c["blur"]

    def canvas_plan_for(self, size, path=None):
        c = self.settings["canvas"]
        return canvas_plan(size[0], size[1], self.canvas_sides_for(path), c["align"],
                           dict(CANVAS_RATIOS)[self.canvas_ratio_name(path)])

    def canvas_vf(self):
        """播放畫面上的預覽濾鏡（mpv 會在套濾鏡之後才轉手機直拍的方向，所以上下左右要換回來）"""
        if not (self.canvas_preview and self.path and self.mod("canvas")):
            return ""
        size = self.get_media()["size"]
        if not size:
            return ""
        plan = self.canvas_plan_for(size)
        if (plan["w"], plan["h"]) == tuple(size):
            return ""
        rot = round((self.prop("video_params") or {}).get("rotate") or 0) % 360
        t, b, l, r, W, H = (plan[k] for k in ("top", "bottom", "left", "right", "w", "h"))
        if rot == 90:
            t, r, b, l, W, H = r, b, l, t, H, W
        elif rot == 180:
            t, b, l, r = b, t, r, l
        elif rot == 270:
            t, r, b, l, W, H = l, t, r, b, H, W
        pad = canvas_filter(dict(top=t, bottom=b, left=l, right=r, w=W, h=H),
                            self.settings["canvas"]["gray"], self.canvas_blur_for())
        return f"lavfi=[{pad}]"

    def set_canvas_preview(self, on):
        on = bool(on) and self.mod("canvas")
        self.canvas_preview = on
        if on and self.crop_mode:
            self.crop_cancel(quiet=True)          # 框選的位置對不上加了灰邊的畫面
        self.apply_view()
        if bool(self.canvas_switch.get()) != on:
            (self.canvas_switch.select if on else self.canvas_switch.deselect)()
        dlg = self.canvas_dlg
        if dlg is not None and dlg.winfo_exists() and bool(dlg.preview_sw.get()) != on:
            (dlg.preview_sw.select if on else dlg.preview_sw.deselect)()
        if on and not self.path:
            self.status.config(text="擴展畫布：開影片後就會在畫面上預覽")
        else:
            self.status.config(text="擴展畫布：預覽" + ("開啟" if on else "關閉"))

    def canvas_changed(self):
        """數值改了：存檔、更新預覽和卡片上的說明"""
        self.save_settings()
        if self.canvas_preview:
            self.apply_view()
        self.canvas_update_card()

    def canvas_refresh(self):
        """換影片、影片讀好時：預覽和小視窗改成這支的數值"""
        if self.canvas_preview:
            self.apply_view()
        self.canvas_update_card()
        if self.canvas_dlg is not None and self.canvas_dlg.winfo_exists():
            self.canvas_dlg.load()

    def canvas_update_card(self):
        sides = self.canvas_sides_for()
        parts = [f"{n}{sides[k]}" for k, n in CANVAS_SIDES if sides[k]]
        text = " ".join(parts) if parts else "還沒設定"
        if self.canvas_own():
            text = "這支：" + text
        if self.canvas_info.cget("text") != text:
            self.canvas_info.configure(text=text)

    def open_canvas(self):
        if self.canvas_dlg is not None and self.canvas_dlg.winfo_exists():
            self.canvas_dlg.lift()
            return
        self.canvas_dlg = CanvasDialog(self)

    def canvas_out_dir(self, folder, parent=None):
        """檢查存檔資料夾：空白 = 存在原影片旁邊（回傳 ""）；不存在就問要不要建立。
        不能用就回傳 None"""
        folder = (folder or "").strip().strip('"').strip()
        if not folder:
            return ""
        folder = os.path.abspath(os.path.expandvars(folder))
        if os.path.isdir(folder):
            return folder
        if not messagebox.askyesno("擴展畫布", f"資料夾不存在：\n{folder}\n\n要建立它嗎？",
                                   parent=parent or self.root):
            return None
        try:
            os.makedirs(folder, exist_ok=True)
            return folder
        except OSError as e:
            messagebox.showerror("擴展畫布", f"沒辦法建立資料夾：\n{folder}\n\n{e}",
                                 parent=parent or self.root)
            return None

    def canvas_export(self, paths, out_dir=None, parent=None):
        """在背景一支一支做（單支也走這裡）；讀不到畫面、四邊都是 0 的跳過。
        out_dir=None：用設定的存檔位置（空白 = 存在原影片旁邊）；有給就是「這次存到」"""
        if not self.check_busy():
            return
        out_dir = self.canvas_out_dir(self.settings["canvas"]["out_dir"] if out_dir is None
                                      else out_dir, parent)
        if out_dir is None:
            return
        ff = self.check_ffmpeg()
        if not ff:
            return
        c = dict(self.settings["canvas"])
        todo = [(p, self.canvas_sides_for(p), dict(CANVAS_RATIOS)[self.canvas_ratio_name(p)],
                 self.canvas_blur_for(p)) for p in paths]
        label = "擴展畫布"
        self.busy = True
        self.cancelled = False
        self.job_out = None
        self.set_job(label)
        self.status.config(text=f"{label}中…（按進度條旁的 ✕ 可以取消）")

        clock = {"start": time.time(), "done": 0.0, "total": 0.0}   # 剩餘時間照全部的長度算

        def run_one(cmd, dur, tag):
            full = [cmd[0], "-y", "-hide_banner", "-loglevel", "error",
                    "-progress", "pipe:1", "-nostats"] + cmd[1:]
            proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                                    errors="replace", creationflags=NO_WINDOW)
            self.proc = proc
            if self.cancelled:
                kill_tree(proc)
            err = []
            t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
            t.start()
            parse, last = ffmpeg_progress(dur or 0, tag), 0.0
            for line in proc.stdout:
                res = parse(line.strip())
                if res is not None and time.time() - last > 0.2:
                    last = time.time()
                    pct = max(0, min(100, res[0]))
                    left = None
                    if clock["total"] > 0:
                        whole = (clock["done"] + (dur or 0) * pct / 100) / clock["total"] * 100
                        left = eta_left(clock["start"], whole)
                    self.q.put(("progress", (tag, pct, left)))
                    self.q.put(("status", f"{tag}… {pct:.0f}%" +
                                          (f"（全部約剩 {left}）" if left else "")))
            proc.wait()
            t.join(timeout=2)
            return proc.returncode, "".join(err).strip()

        def work():
            start = time.time()
            done, skipped, failed = [], [], []
            try:
                self.q.put(("progress", ("讀取影片資訊", None)))
                infos = [probe_media(src) for src, *_ in todo]   # 先知道全部多長，才能估剩餘時間
                durs = []
                for info, (src, sides, ratio, blur) in zip(infos, todo):
                    p = canvas_plan(info["w"], info["h"], sides, c["align"], ratio) if info else None
                    skip = not p or (p["w"], p["h"]) == (info["w"], info["h"])
                    durs.append(0 if skip else (info["dur"] or 0))   # 會跳過的不算
                clock["total"] = sum(durs)
                clock["start"] = time.time()
                for i, (src, sides, ratio, blur) in enumerate(todo):
                    if self.cancelled:
                        break
                    name = os.path.basename(src)
                    tag = f"{label} {i + 1}/{len(todo)}" if len(todo) > 1 else label
                    self.q.put(("progress", (tag, None)))
                    info = infos[i]
                    clock["done"] = sum(durs[:i])
                    if not info:
                        skipped.append(f"{name}（讀不到畫面）")
                        continue
                    plan = canvas_plan(info["w"], info["h"], sides, c["align"], ratio)
                    if (plan["w"], plan["h"]) == (info["w"], info["h"]):
                        skipped.append(f"{name}（四邊都是 0）")
                        continue
                    out, mask = canvas_outputs(src, info["audio"], c["mask"], out_dir)
                    self.job_out = out
                    code, err = run_one(canvas_cmd(ff, src, out, mask, plan, c["gray"], info,
                                                   blur), info["dur"], tag)
                    if self.cancelled or code != 0:
                        self.remove_partial(out)
                        self.remove_partial(mask)
                        if not self.cancelled:
                            failed.append(f"{name}：{err[-400:]}")
                        continue
                    done.append(out)
            except Exception as e:
                failed.append(str(e))
            finally:
                self.proc = None
            secs = time.time() - start
            note = ("\n跳過：" + "、".join(skipped[:8]) + ("…" if len(skipped) > 8 else "")) \
                if skipped else ""
            if self.cancelled:
                self.q.put(("done", (None, f"{label}已取消（完成 {len(done)} 支）", "")))
            elif failed:
                self.q.put(("done", (False, f"{label}：完成 {len(done)} 支、失敗 {len(failed)} 支"
                                     + note, "\n\n".join(failed))))
            elif not done:
                self.q.put(("done", ("info", f"{label}：沒有要處理的影片" + note, "")))
            else:
                shown = "\n".join(done[:5]) + ("\n…" if len(done) > 5 else "")
                self.q.put(("done", (True, f"{label}完成（{len(done)} 支，{secs:.0f} 秒）：\n"
                                     f"{shown}{note}", "")))

        threading.Thread(target=work, daemon=True).start()


class ViewDialog(Dialog):
    """畫面調整：拉了馬上看得到（不用按確定），可以一邊播放一邊調"""

    def __init__(self, app):
        super().__init__(app.root, "畫面調整", modal=False)
        self.app = app
        self.busy = False
        box = self.section("顏色")
        self.sliders = {}
        for key, name in VIEW_COLORS:
            r = ui_frame(box)
            r.pack(fill="x", pady=3)
            ui_label(r, name, width=60, anchor="w").pack(side="left")
            sl = ui_slider(r, -100, 100, app.view[key],
                           lambda v, k=key: self.on_slide(k, v), width=230)
            sl.pack(side="left")
            num = ui_label(r, "0", font=FONTS["mono_s"], width=48, anchor="e")
            num.pack(side="left")
            self.sliders[key] = (sl, num)
        box = self.section("旋轉、翻轉")
        r = ui_frame(box)
        r.pack(fill="x")
        ui_button(r, "⟲ 左轉 90°", lambda: app.rotate_view(-90), width=100).pack(
            side="left", padx=(0, 6))
        ui_button(r, "⟳ 右轉 90°", lambda: app.rotate_view(90), width=100).pack(
            side="left", padx=(0, 12))
        self.rot_label = ui_label(r, "0°", font=FONTS["mono_b"], width=48)
        self.rot_label.pack(side="left")
        r = ui_frame(box)
        r.pack(fill="x", pady=(8, 0))
        self.hflip_btn = ui_button(r, "左右翻轉", lambda: app.set_view(hflip=not app.view["hflip"]),
                                   width=100)
        self.hflip_btn.pack(side="left", padx=(0, 6))
        self.vflip_btn = ui_button(r, "上下翻轉", lambda: app.set_view(vflip=not app.view["vflip"]),
                                   width=100)
        self.vflip_btn.pack(side="left")
        ui_label(self.body, "換影片時會自動恢復。截圖會照調整後的樣子；匯出時可以選要不要套用。",
                 kind="muted", font=FONTS["small"], on="bg", wraplength=380,
                 justify="left").pack(anchor="w", pady=(0, 6))
        self.buttons([("全部恢復", app.reset_view, "btn"), ("關閉", self.destroy, "btn_primary")])
        app.add_hotkey_tag(self)        # 視窗開著時，播放的快捷鍵照樣能用
        self.refresh()

    def _show(self):
        super()._show()
        # 放在主視窗右上角，不要擋住畫面中間
        p = self.app.root
        x = p.winfo_rootx() + p.winfo_width() - self.winfo_width() - int(40 * self.app.S)
        y = p.winfo_rooty() + int(70 * self.app.S)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def on_slide(self, key, v):
        if not self.busy:
            self.app.set_view(quiet=True, **{key: int(round(float(v)))})

    def refresh(self):
        self.busy = True
        v = self.app.view
        for key, (sl, num) in self.sliders.items():
            if int(round(sl.get())) != v[key]:
                sl.set(v[key])
            num.configure(text=f"{v[key]:+d}" if v[key] else "0")
        self.rot_label.configure(text=f"{v['rot']}°")
        for btn, k in ((self.hflip_btn, "hflip"), (self.vflip_btn, "vflip")):
            styled(btn, "btn_primary" if v[k] else "btn")
        self.busy = False


class InfoDialog(Dialog):
    """影音資訊：解析度、編碼、檔案大小…（可以整個複製）"""

    def __init__(self, app):
        super().__init__(app.root, "影音資訊", modal=False)
        self.app = app
        rows = app.info_rows()
        holder = self.body
        if sum(len(items) for _, items in rows) > 20:
            holder = ctk.CTkScrollableFrame(self.body, width=560, height=480, corner_radius=0)
            styled(holder, "scroll", on="bg")
            holder.pack(fill="both", expand=True)
        lines = []
        for title, items in rows:
            box = self.section(title, parent=holder)
            for k, v in items:
                r = ui_frame(box)
                r.pack(fill="x", pady=1)
                ui_label(r, k, kind="muted", font=FONTS["small"], width=96, anchor="nw").pack(
                    side="left", anchor="n")
                ui_label(r, v, font=FONTS["small"], anchor="w", justify="left",
                         wraplength=430).pack(side="left", fill="x")
            lines.append(f"【{title}】")
            lines += [f"{k}：{v}" for k, v in items]
        self.text = "\n".join(lines)
        self.buttons([("複製全部", self.copy, "btn"), ("關閉", self.destroy, "btn_primary")])
        app.add_hotkey_tag(self)

    def copy(self):
        self.clipboard_clear()
        self.clipboard_append(self.text)
        self.app.status.config(text="影音資訊已複製，可以貼到別的地方")


class PreviewTip:
    """時間軸預覽：滑鼠停在時間軸上時，上面浮出那個時間的小圖"""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.box = tk.Frame(self.win, bd=0, highlightthickness=1)
        self.box.pack()
        self.img = tk.Label(self.box, bd=0, bg="black")
        self.img.pack(padx=3, pady=(3, 0))
        self.text = tk.Label(self.box, font=(MONO, 9), bd=0)
        self.text.pack(pady=(1, 2))
        self.shown = False
        self.t = None
        self.anchor = (0, 0)
        self.blanks = {}
        self.last_h = None

    def blank(self):
        """還沒做好圖時先放一塊黑色（大小跟上一張一樣，才不會跳來跳去）"""
        w = int(PREVIEW_W * self.app.S) // 2 * 2
        size = self.app.get_media().get("size") or (16, 9)
        h = self.last_h or max(2, int(w * size[1] / max(1, size[0])))
        if (w, h) not in self.blanks:
            self.blanks[(w, h)] = tk.PhotoImage(width=w, height=h)
        return self.blanks[(w, h)]

    def show(self, x_root, y_top, t, img, q):
        self.t = q
        self.anchor = (x_root, y_top)
        self.box.configure(bg=T["card"], highlightbackground=T["bd"])
        self.text.configure(bg=T["card"], fg=T["tx"], text=fmt_time(t))
        self.img.configure(image=img or self.blank())
        if img is not None:
            self.last_h = img.height()
        self.place()
        if not self.shown:
            self.win.deiconify()
            self.shown = True
        self.win.lift()

    def place(self):
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        x_root, y_top = self.anchor
        sw = self.win.winfo_screenwidth()
        x = min(max(0, x_root - w // 2), sw - w)
        self.win.geometry(f"+{x}+{max(0, y_top - h - 6)}")

    def set_image(self, img):
        self.img.configure(image=img)
        self.last_h = img.height()
        self.place()

    def hide(self):
        if self.shown:
            self.win.withdraw()
            self.shown = False


def own_by(win, owner):
    """用 Windows 的方式把小視窗「綁」在主視窗上：永遠在主視窗上面，
    主視窗縮到工作列時跟著藏起來（跟播放清單面板一樣）"""
    if os.name != "nt":
        return
    try:
        import ctypes
        win.update_idletasks()
        u = ctypes.windll.user32
        setter = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
        setter.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        setter(int(win.wm_frame(), 16), -8, int(owner.wm_frame(), 16))
    except Exception:
        pass


class CropCatcher:
    """框選時蓋在影片上的透明視窗，專門接滑鼠（按下、拖曳、放開、游標樣子）。
    幾乎全透明（0.01）：看不到，但 Windows 還是會把滑鼠交給它。
    暗色遮罩和框線是 mpv 畫在影片上的，這裡只負責滑鼠"""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg="black", cursor="crosshair")
        self.win.attributes("-alpha", 0.01)
        w = self.win
        w.bind("<ButtonPress-1>", lambda e: app.crop_mouse_down(e.x, e.y))
        w.bind("<B1-Motion>", lambda e: app.crop_mouse_drag(e.x, e.y))
        w.bind("<ButtonRelease-1>", lambda e: app.crop_mouse_up(e.x, e.y))
        w.bind("<Motion>", self.on_move)
        # 蓋住影片時，滾輪調音量、雙擊全螢幕照樣能用
        w.bind("<MouseWheel>", lambda e: app.change_volume(5 if e.delta > 0 else -5))
        w.bind("<Control-MouseWheel>", lambda e: app.video_zoom(
            VZOOM_STEP if e.delta > 0 else -VZOOM_STEP, at_mouse=True))
        w.bind("<Double-Button-1>", lambda e: app.toggle_fullscreen())
        app.add_hotkey_tag(w)
        own_by(w, app.root)
        self.shown = False
        self.geom = None
        self.cursor = "crosshair"

    def on_move(self, e):
        cur = self.app.crop_cursor(e.x, e.y)
        if cur != self.cursor:
            self.cursor = cur
            self.win.configure(cursor=cur)

    def place(self, x, y, w, h):
        g = f"{max(1, int(w))}x{max(1, int(h))}+{int(x)}+{int(y)}"
        if g != self.geom:
            self.geom = g
            self.win.geometry(g)
        if not self.shown:
            self.win.deiconify()
            self.shown = True

    def hide(self):
        if self.shown:
            self.win.withdraw()
            self.shown = False

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class CropBar:
    """框選範圍旁邊的小工具列：比例、大小、✕（跟著框移動）。
    用一般的 tk 元件做（CustomTkinter 的元件放在這種浮動小視窗裡，
    移到縮放比例不同的螢幕時會出錯）"""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=T["bd"])
        self.card = tk.Frame(self.win, bg=T["card"], bd=0)
        self.card.pack(fill="both", expand=True, padx=1, pady=1)
        font = FONTS["tk9"]
        self.btns = {}
        for name, ratio in CROP_RATIOS:
            b = self.chip(name, lambda r=ratio, n=name: app.crop_set_ratio(r, n), font)
            b.pack(side="left", padx=(6 if not self.btns else 0, 4), pady=6)
            self.btns[name] = b
        self.size = tk.Label(self.card, text="", font=(MONO, 9), bg=T["card"], fg=T["tx"],
                             width=11)
        self.size.pack(side="left", padx=(2, 2))
        close = self.chip("✕", app.crop_cancel, font, ghost=True)
        close.pack(side="left", padx=(0, 6))
        app.add_hotkey_tag(self.win)
        own_by(self.win, app.root)
        self.shown = False
        self.geom = None
        self.refresh()

    def chip(self, text, cmd, font, ghost=False):
        """可以按的小標籤（滑鼠移上去變色）"""
        b = tk.Label(self.card, text=text, font=font, padx=9, pady=3, cursor="hand2", bd=0)
        b._ghost = ghost
        b._on = False
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.configure(bg=T["acs"] if not b._on else T["ac_h"]))
        b.bind("<Leave>", lambda e: self.paint(b))
        self.paint(b)
        return b

    def paint(self, b):
        if b._on:
            b.configure(bg=T["ac"], fg="#ffffff")
        else:
            b.configure(bg=T["card"] if b._ghost else T["so"], fg=T["tx"])

    def refresh(self):
        app = self.app
        for name, b in self.btns.items():
            b._on = name == app.crop_ratio_name
            self.paint(b)
        box = app.crop_int()
        self.size.configure(text=f"{box[2]}×{box[3]}" if box else "拖出範圍")

    def place(self, x, y):
        self.win.update_idletasks()
        g = f"+{int(x)}+{int(y)}"
        if g != self.geom:
            self.geom = g
            self.win.geometry(g)
        if not self.shown:
            self.win.deiconify()
            self.shown = True
        self.win.lift()

    def size_wh(self):
        self.win.update_idletasks()
        return self.win.winfo_reqwidth(), self.win.winfo_reqheight()

    def hide(self):
        if self.shown:
            self.win.withdraw()
            self.shown = False

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass


# ---------- 全螢幕工具列 ----------
class CenterRow:
    """一排分成左、中、右三區：中間那區的 anchor（播放鍵）對準整排的正中間。
    太窄時中間那區往旁邊讓，不會蓋到左右；還是擠不下，就把中間那區換到第二行置中"""
    GAP = 12

    def __init__(self, parent, paint=styled, kind="tkcard", spread=False):
        """spread=True：左右兩區不貼邊，放在「邊界到中間那組」的正中間"""
        self.spread = spread

        def mk(p):
            return paint(tk.Frame(p, bd=0, highlightthickness=0), kind)
        self.frame = mk(parent)
        self.frame.pack_propagate(False)
        self.frame.configure(height=1)
        self.left, self.center, self.right = mk(self.frame), mk(self.frame), mk(self.frame)
        self._anchor = None
        self.squeeze = None      # (寬, 左邊寬, 右邊寬) → 有縮短東西就回傳 True
        self.left_split = None   # 左邊分成幾小組（left 裡的框）：小組之間的空白照比例分
        self.split_weights = None
        self.two_rows = False
        self._last = None
        for w in (self.frame, self.left, self.center, self.right):
            w.bind("<Configure>", lambda e: self.arrange(), add="+")

    @property
    def anchor(self):
        return self._anchor

    @anchor.setter
    def anchor(self, widget):
        """要對準正中間的元件；它的位置、大小一變（例如字型量好了、換主題）就重新對準"""
        self._anchor = widget
        # 用 tk 本身的 bind：CTk 按鈕的 bind 只綁在裡面的畫布上，按鈕整個移動時收不到
        tk.Misc.bind(widget, "<Configure>", lambda e: self.arrange(), "+")

    def split_parts(self):
        """左邊有分小組時：[(框, 寬, 高)]（裡面沒東西的小組不算）"""
        if not self.left_split:
            return []
        return [(w, w.winfo_reqwidth(), w.winfo_reqheight()) for w in self.left_split
                if w.winfo_children()]

    def set_left_split(self, frames):
        self.left_split = list(frames)
        for w in self.left_split:     # CTk 框的 bind 只綁在裡面的畫布上，要用 tk 本身的
            tk.Misc.bind(w, "<Configure>", lambda e: self.arrange(), "+")

    def arrange(self):
        f = self.frame
        try:
            W = f.winfo_width()
        except tk.TclError:
            return
        gap = self.GAP
        parts = [(w.winfo_reqwidth(), w.winfo_reqheight()) if w.winfo_children() else (0, 0)
                 for w in (self.left, self.center, self.right)]
        split = self.split_parts()
        if split:     # 左邊各小組自己排（place），寬度要自己加
            parts[0] = (sum(w for _, w, _ in split) + gap * (len(split) - 1),
                        max(h for _, _, h in split))
        (lw, lh), (cw, ch), (rw, rh) = parts
        row_h = max(lh, ch, rh, 1)
        if W <= 1:   # 還沒排好寬度：先把高度設好（外面量視窗大小時才正確）
            if int(f.cget("height")) < row_h:
                f.configure(height=row_h)
            return
        if self.squeeze is not None and self.squeeze(W, lw, rw):
            self._last = None
            self.frame.after_idle(self.arrange)
            return
        off = cw / 2
        a = self.anchor
        if a is not None and a.winfo_manager():
            off = a.winfo_x() + a.winfo_width() / 2 if a.winfo_width() > 1 else \
                a.winfo_x() + a.winfo_reqwidth() / 2
        key = (W, parts, round(off))
        if key == self._last:
            return
        self._last = key
        lo = lw + gap if lw else 0
        hi = W - (rw + gap if rw else 0) - cw
        self.two_rows = lo > hi
        lx, rx = 0, W - rw
        if not self.two_rows:
            x = min(max(W / 2 - off, lo), hi)
            if self.spread:   # 左邊放在 0 ~ 中間那組 的正中間，右邊同理
                lx = max(0, min((x - lw) / 2, x - gap - lw))
                rx = min(W - rw, max(x + cw + (W - x - cw - rw) / 2, x + cw + gap))
            # relx、anchor 要寫清楚：從兩行變回一行時，place 會留著上次的設定
            self.center.place(relx=0, x=int(x), y=0, anchor="nw", height=row_h)
            h = row_h
        else:   # 太窄：播放鍵那組換到第二行，放正中間
            self.center.place(relx=0.5, x=0, y=row_h + 6, anchor="n", height=ch)
            h = row_h + 6 + ch
        if split:
            # 左邊界到中間那組（兩行時是到右邊那組）之間：每段空白一樣長
            end = x if not self.two_rows else rx - gap
            end = max(end, lw)
            free = max(0, end - sum(w for _, w, _ in split))
            # 空白照比例分（split_weights；沒給就每段一樣長）
            weights = self.split_weights or [1] * (len(split) + 1)
            weights = list(weights[:len(split) + 1]) + [1] * (len(split) + 1 - len(weights))
            unit = free / sum(weights)
            self.left.place(relx=0, x=0, y=0, anchor="nw", width=int(end), height=row_h)
            px = unit * weights[0]
            for i, (part, w, _) in enumerate(split):
                part.place(x=int(px), rely=0.5, anchor="w")
                px += w + max(unit * weights[i + 1], gap)
        else:
            self.left.place(relx=0, x=int(lx), y=0, anchor="nw", height=row_h)
        self.right.place(relx=0, x=int(rx), y=0, anchor="nw", height=row_h)
        if int(f.cget("height")) != h:
            f.configure(height=h)


class FullscreenBar:
    """全螢幕時，滑鼠移到畫面最下面才出現的工具列。
    影片畫面是 mpv 自己畫的，會蓋住一般元件，所以工具列做成浮在上面的小視窗"""
    HIDE_AFTER = 1.0    # 滑鼠離開幾秒後藏起來

    def __init__(self, app):
        self.app = app
        S = app.S
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)          # 沒有標題列
        self.win.attributes("-topmost", True)
        self.win.configure(bg=T["bg"])
        self.shown = False
        self.left_at = None                      # 滑鼠什麼時候離開工具列
        self.dragging = False
        on = app.settings["fs_bar"]
        has = lambda k: on.get(k, True)   # noqa: E731

        card = ui_card(self.win, on="bg")
        card.pack(fill="both", expand=True)
        self.bar = None
        if has("timeline"):
            self.bar = tk.Canvas(card, height=int(22 * S), bg=T["card"], highlightthickness=0,
                                 bd=0, cursor="hand2")
            self.bar.pack(fill="x", padx=int(16 * S), pady=(int(10 * S), 0))
            self.bar.bind("<ButtonPress-1>", self.on_press)
            self.bar.bind("<B1-Motion>", self.on_drag)
            self.bar.bind("<ButtonRelease-1>", self.on_release)
            self.bar.bind("<Configure>", lambda e: self.draw())
            self.bar.bind("<Motion>", self.on_motion)
            self.bar.bind("<Leave>", lambda e: self.tip.hide())
            self.tip = Tooltip(self.win)
        self.marks_at = []                       # [(x, 書籤, 是不是章節)]，滑鼠指到用
        # 一排三區：左邊時間、正中間播放鍵（上一部 / 往回 / 播放 / 往前 / 下一部）、右邊其他
        self.cols = CenterRow(card)
        self.cols.frame.pack(fill="x", padx=14, pady=(6 if self.bar else 10, 10))
        mid, row = self.cols.center, self.cols.right

        self.play = self.time = self.vol = self.vol_label = None
        self.sub = self.speed = None
        if has("time"):
            self.time = ui_label(self.cols.left, "", font=FONTS["mono"], anchor="w")
            self.time.pack(side="left", padx=(4, 0))
        # 大小分三級：播放最大、快轉第二、上一部 / 下一部最小，各組之間留空隙
        items = []
        if has("track"):
            items.append(("track", ui_button(mid, "⏮", lambda: app.pl_step(-1), width=36,
                                             height=30, font=FONTS["track"])))
        if has("seek"):
            items.append(("seek", ui_button(mid, "⏪", lambda: app.seek(-app.seek_step),
                                            width=46, height=38, font=FONTS["seek"])))
        if has("play"):
            self.play = ui_button(mid, "▶", app.toggle_pause, "btn_primary", width=64,
                                  height=46, font=FONTS["play"])
            items.append(("play", self.play))
            self.cols.anchor = self.play
        if has("seek"):
            items.append(("seek", ui_button(mid, "⏩", lambda: app.seek(app.seek_step),
                                            width=46, height=38, font=FONTS["seek"])))
        if has("track"):
            items.append(("track", ui_button(mid, "⏭", lambda: app.pl_step(1), width=36,
                                             height=30, font=FONTS["track"])))
        for i, (kind, b) in enumerate(items):
            nxt = items[i + 1][0] if i + 1 < len(items) else None
            gap = 0 if nxt is None else 12 if "play" in (kind, nxt) else 14
            b.pack(side="left", padx=(0, gap))

        if has("exit"):
            ui_button(row, "退出全螢幕", lambda: app.toggle_fullscreen(False)).pack(
                side="right")
        if has("shot") and app.mod("screenshot"):
            ui_button(row, "截圖", lambda: app.do_action("shot")).pack(side="right",
                                                                     padx=(0, 8))
        if has("bookmark") and app.mod("bookmark"):
            ui_button(row, "書籤", lambda: app.do_action("bookmark")).pack(side="right",
                                                                         padx=(0, 8))
        if has("sub") and app.mod("subtitle"):
            self.sub = ui_button(row, "字幕", lambda: app.do_action("sub_toggle"), width=76)
            self.sub.pack(side="right", padx=(0, 8))
        if has("volume"):
            self.vol_label = ui_label(row, "", font=FONTS["mono_b"], width=44, anchor="e")
            self.vol_label.pack(side="right", padx=(0, 14))
            self.vol = ui_slider(row, 0, VOLUME_MAX, app.settings["volume"], width=110,
                                 command=lambda v: (app.set_volume(float(v)),
                                                    self.refresh()))
            self.vol.pack(side="right")
            ui_button(row, "靜音", app.toggle_mute, width=52).pack(side="right", padx=(0, 6))
        if has("speed"):
            self.speed = ui_option(row, app.speed_box.cget("values"), app.speed_box.get(),
                                   self.on_speed, 72)
            self.speed.pack(side="right", padx=(0, 14))
        app.add_hotkey_tag(self.win)      # 工具列被點到時，快捷鍵（Esc、空白鍵…）照樣能用

    def on_speed(self, value):
        self.app.speed_box.set(value)
        self.app.on_speed()

    # ----- 時間軸 -----
    def frac_at(self, x):
        pad = 8 * self.app.S
        w = max(1, self.bar.winfo_width() - 2 * pad)
        return max(0.0, min(1.0, (x - pad) / w))

    def mark_near(self, x):
        """滑鼠附近的書籤標記（最近的那個）"""
        r = 6 * self.app.S
        near = [(abs(mx - x), m, site) for mx, m, site in self.marks_at if abs(mx - x) <= r]
        return min(near, key=lambda n: n[0])[1:] if near else None

    def on_motion(self, e):
        hit = self.mark_near(e.x)
        if hit is None:
            self.tip.hide()
            return
        m, site = hit
        head = "影片章節" if site else "書籤"
        note = " ".join((m.get("note") or "").split())
        h, rem = divmod(int(m["time"]), 3600)
        at = f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"
        text = f"{head}  {at}" +("\n" + note if note else "")
        self.tip.show(e.x_root, e.y_root, text)
        self.tip.win.lift()

    def on_press(self, e):
        hit = self.mark_near(e.x)
        if hit is not None:             # 點標記＝跳到那個書籤
            self.app.seek_to(hit[0]["time"])
            self.draw(hit[0]["time"])
            return
        self.dragging = True
        self.on_drag(e)

    def on_drag(self, e):
        dur = self.app.prop("duration")
        if dur:
            self.drag_pos = self.frac_at(e.x) * dur
            self.app.preview_seek(self.drag_pos)
            self.draw(self.drag_pos)

    def on_release(self, e):
        dur = self.app.prop("duration")
        if not self.dragging:
            return
        self.dragging = False
        if dur:
            self.app.seek_to(self.frac_at(e.x) * dur)

    def draw(self, pos=None):
        if self.bar is None:
            return
        c, S = self.bar, self.app.S
        c.delete("all")
        dur = self.app.prop("duration") or 0
        if pos is None:
            pos = self.app.cur_pos() or 0
        w, h = c.winfo_width(), c.winfo_height()
        pad, y, r = 8 * S, h / 2, 6 * S
        x1 = w - pad
        c.create_line(pad, y, x1, y, fill=T["bd"], width=max(2, int(4 * S)), capstyle="round")
        self.marks_at = []
        if dur:
            x = pad + min(1.0, pos / dur) * (x1 - pad)
            c.create_line(pad, y, x, y, fill=T["ac"], width=max(2, int(4 * S)),
                          capstyle="round")
            # 書籤：進度條上的圓角短棒（白邊；影片章節藍色，先畫在下面）
            tl = self.app.timeline
            if tl.show_marks():
                core, ring, half = max(4, round(6 * S)), max(1, round(2 * S)), round(5 * S)
                for m, site in sorted(tl.all_marks(), key=lambda n: not n[1]):
                    mx = pad + min(1.0, max(0.0, m["time"] / dur)) * (x1 - pad)
                    fill = C_SITE if site else mark_color(m)
                    c.create_line(mx, y - half, mx, y + half, fill=T["card"],
                                  width=core + 2 * ring, capstyle="round")
                    c.create_line(mx, y - half, mx, y + half, fill=fill, width=core,
                                  capstyle="round")
                    self.marks_at.append((mx, m, site))
            c.create_oval(x - r, y - r, x + r, y + r, fill=T["ac"], outline=T["card"],
                          width=max(1, int(2 * S)))

    # ----- 每次更新 -----
    def refresh(self):
        app = self.app
        if self.play is not None:
            set_play_icon(self.play, bool(app.prop("pause")))
        pos = app.cur_pos() or 0
        if self.time is not None:
            self.time.configure(text=f"{fmt_time(pos)} / {fmt_time(app.prop('duration'))}")
        if not self.dragging:
            self.draw(pos)
        if self.vol_label is not None:
            muted = bool(app.prop("mute"))
            self.vol_label.configure(text="靜音" if muted else f"{app.settings['volume']}%")
            if abs(self.vol.get() - app.settings["volume"]) >= 1:
                self.vol.set(app.settings["volume"])
        pairs = [(self.sub, app.sub_switch, "字幕")]
        for btn, sw, name in pairs:
            if btn is not None:
                text = f"{name} 開" if sw.get() else f"{name} 關"
                if btn.cget("text") != text:
                    btn.configure(text=text, **style("btn_primary" if sw.get() else "btn"))
        if self.speed is not None and self.speed.get() != app.speed_box.get():
            self.speed.set(app.speed_box.get())

    def tick(self):
        """每 0.05 秒：滑鼠在畫面最下面就出現，離開 1 秒後藏起來"""
        app, root, S = self.app, self.app.root, self.app.S
        px, py = root.winfo_pointerxy()
        x0, y0 = root.winfo_rootx(), root.winfo_rooty()
        w, h = root.winfo_width(), root.winfo_height()
        active = app.is_foreground()
        if self.shown:
            bx, by = self.win.winfo_rootx(), self.win.winfo_rooty()
            m = 20 * S
            inside = (bx - m <= px <= bx + self.win.winfo_width() + m and
                      by - m <= py <= by + self.win.winfo_height() + m) or self.dragging
            if inside and active:
                self.left_at = None
            elif self.left_at is None:
                self.left_at = time.time()
            elif time.time() - self.left_at >= self.HIDE_AFTER:
                self.hide()
                return
            self.refresh()
        elif active and x0 <= px < x0 + w and y0 + h - 24 * S <= py < y0 + h:
            self.show(x0, y0, w, h)

    def show(self, x0, y0, w, h):
        S = self.app.S
        self.refresh()
        self.win.update_idletasks()
        self.cols.arrange()
        self.win.update_idletasks()
        self.fit(x0, y0, w, h)
        self.win.deiconify()
        self.win.lift()
        self.shown, self.left_at = True, None
        self.win.after(30, self.draw)
        # 第一次出現時，寬度還沒定下來，量到的高度會偏高（底下多一段空白）：排好後再量一次
        self.win.after(15, lambda: self.shown and self.fit(x0, y0, w, h))

    def fit(self, x0, y0, w, h):
        """照內容需要的高度，貼在畫面最下面"""
        m = int(16 * self.app.S)
        self.win.update_idletasks()
        bh = self.win.winfo_reqheight()
        g = f"{w - 2 * m}x{bh}+{x0 + m}+{y0 + h - bh - m}"
        if self.win.geometry() != g:
            self.win.geometry(g)

    def hide(self):
        focus = self.app.root.focus_get()
        self.win.withdraw()
        self.shown, self.left_at = False, None
        if focus is not None and str(focus).startswith(str(self.win)):
            self.app.root.focus_force()     # 鍵盤焦點還給主視窗

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass


# ---------- 播放清單 / 收藏 ----------
PLAYLIST_FILE = os.path.join(DATA_DIR, "playlist.json")
FAVORITES_FILE = os.path.join(DATA_DIR, "favorites.json")
THUMB_DIR = os.path.join(DATA_DIR, "thumbs")      # 清單用的小預覽圖
LOOP_MODES = [("不循環", "none"), ("整個清單循環", "all"), ("單部循環", "one")]
# 播放清單的「怎麼播」選單：(名稱, 循環方式, 隨機)。單部循環只重複同一部，隨機沒意義所以只有一個
PLAY_MODES = [("照順序，播完停", "none", False), ("照順序，整個清單循環", "all", False),
              ("單部循環", "one", False), ("隨機，播完停", "none", True),
              ("隨機，整個清單循環", "all", True)]


def play_mode_name(loop, shuffle):
    for name, lp, sh in PLAY_MODES:
        if lp == loop and (sh == bool(shuffle) or lp == "one"):
            return name
    return PLAY_MODES[0][0]
UNDO_MAX = 30          # 上一步最多記幾步
FAV_DEFAULT = "未分類"  # 收藏的預設分組（不能刪）


def read_json(path, default):
    """讀 JSON；檔案壞掉時先另存 .bak，免得之後存檔把舊資料整個蓋掉"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except OSError:
        return default
    except ValueError:
        try:
            shutil.copyfile(path, path + ".bak")
        except OSError:
            pass
        return default


def natural_key(name):
    """檔名排序：數字照大小排（第2集 在 第10集 前面）"""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower())
            for t in re.split(r"(\d+)", name) if t]


def fmt_short(sec):
    """清單裡顯示的長度：1:02:03 或 3:05"""
    if not sec:
        return "--:--"
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fit_text(text, font, width):
    """文字太長就從後面截掉，加上「…」"""
    if font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid] + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"


def probe_duration(path):
    """用 FFmpeg 讀影片長度（秒）；讀不到回傳 None"""
    ff = find_ffmpeg()
    if not ff:
        return None
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", path], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30,
                           creationflags=NO_WINDOW)
    except Exception:
        return None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def thumb_file(key, w):
    import hashlib
    return os.path.join(THUMB_DIR, hashlib.sha1(f"{key}|{w}".encode("utf-8")).hexdigest() + ".png")


def make_thumb(src, out, w, h, at=0.0):
    """用 FFmpeg 截一張小圖（保持比例，旁邊補黑邊），成功回傳 True"""
    ff = find_ffmpeg()
    if not ff:
        return False
    os.makedirs(THUMB_DIR, exist_ok=True)
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"]
    if at > 0:
        cmd += ["-ss", f"{at:.2f}"]
    cmd += ["-i", src, "-frames:v", "1", "-vf", vf, out]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except Exception:
        return False
    return os.path.isfile(out) and os.path.getsize(out) > 0


def media_info_job(kind, path, url, w, h):
    """背景執行：本機影片讀長度 + 截預覽圖"""
    res = {"tried": True}
    if kind == "local":
        if not os.path.isfile(path):
            return res
        dur = probe_duration(path)
        if dur:
            res["dur"] = dur
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            stamp = 0
        out = thumb_file(f"{path}|{stamp}", w)
        at = min(dur * 0.1, 60) if dur else 0
        if os.path.isfile(out) or make_thumb(path, out, w, h, at) or \
                (at and make_thumb(path, out, w, h, 0)):
            res["thumb"] = out
    return res


class PlaylistPanel:
    """播放清單面板：浮在影片畫面右邊。
    滑鼠靠近畫面右側會滑出來（移開 1 秒後消失）；按「播放清單」按鈕打開時會固定住"""
    HIDE_AFTER = 1.0
    WIDTH = 390          # 寬度（會乘上螢幕縮放）
    ROW = 74             # 每一列的高度
    LONG_PRESS = 0.45    # 按住多久算「長按」（秒）

    def __init__(self, app):
        self.app = app
        S = self.S = app.S
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.transient(app.root)       # 跟著主視窗，不會蓋到別的程式上
        self.win.configure(bg=T["bd"])
        self.shown = self.pinned = False
        self.left_at = None
        self.geom = ""
        self.images = {}                   # 預覽圖（要留著，不然會被清掉）
        self.press = None                  # 按下去的位置、時間
        self.drag = None                   # 拖曳中：{"items": [...], "ins": 插入位置}
        self.long_job = None
        self.hover = None
        self.f_title = tkfont.Font(family=FONT, size=10)
        self.f_small = tkfont.Font(family=FONT, size=9)
        self.f_hint = tkfont.Font(family=FONT, size=10)

        card = ctk.CTkFrame(self.win, corner_radius=0, border_width=0)
        styled(card, "in_card")
        card.pack(fill="both", expand=True, padx=1, pady=1)

        head = ui_frame(card)
        head.pack(fill="x", padx=12, pady=(10, 4))
        ui_label(head, "播放清單", font=FONTS["sec"]).pack(side="left")
        self.count = ui_label(head, "", kind="muted", font=FONTS["small"])
        self.count.pack(side="left", padx=(8, 0))
        ui_button(head, "✕", self.hide, kind="btn_ghost", width=30, height=28).pack(side="right")
        self.pin_btn = ui_button(head, "固定", self.toggle_pin, width=52, height=28,
                                 font=FONTS["small"])
        self.pin_btn.pack(side="right", padx=(0, 4))

        def bar():
            f = ui_frame(card)
            f.pack(fill="x", padx=12, pady=(4, 0))
            return f

        def small_btn(parent, text, cmd, width=0):
            b = ui_button(parent, text, cmd, width=width, height=28, font=FONTS["small"])
            b.pack(side="left", padx=(0, 5))
            return b

        b1 = bar()
        # 寬度固定：不管怎樣都不會縮到比字還窄
        small_btn(b1, "全選", app.pl_select_all, 48)
        small_btn(b1, "取消全選", app.pl_select_none, 76)
        self.rm_btn = small_btn(b1, "移除", app.pl_remove_selected, 48)
        small_btn(b1, "保留", app.pl_keep, 48)
        small_btn(b1, "清空", app.pl_clear, 48)
        b2 = bar()
        self.undo_btn = small_btn(b2, "上一步", app.pl_undo, 62)
        self.redo_btn = small_btn(b2, "下一步", app.pl_redo, 62)
        pl = app.pl
        # 怎麼播：順序 / 隨機 × 播完停 / 循環，加上單部循環
        self.mode = ui_option(b2, [n for n, _, _ in PLAY_MODES],
                              play_mode_name(pl["loop"], pl.get("shuffle", False)),
                              lambda v: self.on_opts(), width=176)
        self.mode.pack(side="left", padx=(6, 0))
        self.mode.bind("<Enter>", lambda e: app.timeline.tip.show(
            e.x_root, e.y_root, "隨機：每部輪過一次才會重複"), add="+")
        self.mode.bind("<Leave>", lambda e: app.timeline.tip.hide(), add="+")
        b3 = bar()
        self.lock = ui_check(b3, "鎖定", pl["lock"], command=self.on_opts)
        self.lock.pack(side="left", padx=(0, 10))
        self.auto = ui_check(b3, "自動播放", pl["auto"], command=self.on_opts)
        self.auto.pack(side="left", padx=(0, 10))
        for w, tip in ((self.lock, "打勾時，Alt+W 只跳到下一部，不會把目前這部從清單拿掉"),
                       (self.auto, "播完自動播下一部")):
            w.bind("<Enter>", lambda e, t=tip: app.timeline.tip.show(e.x_root, e.y_root, t),
                   add="+")
            w.bind("<Leave>", lambda e: app.timeline.tip.hide(), add="+")

        body = ui_frame(card)
        body.pack(fill="both", expand=True, padx=(8, 4), pady=(8, 0))
        self.canvas = tk.Canvas(body, bg=T["card"], highlightthickness=0, bd=0,
                                yscrollincrement=int(24 * S))
        self.sb = ctk.CTkScrollbar(body, command=lambda *a: (self.canvas.yview(*a), self.draw()),
                                   width=12,
                                   fg_color=T["card"], button_color=_mix(T["so"], T["tx"], 0.2),
                                   button_hover_color=_mix(T["so"], T["tx"], 0.35))
        self.canvas.configure(yscrollcommand=self.sb.set)
        self.sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        ui_label(card, "雙擊播放・長按選取（再點別部可多選）・拖曳排序", kind="muted",
                 font=FONTS["tiny"]).pack(fill="x", padx=12, pady=(4, 8))

        c = self.canvas
        c.bind("<Configure>", lambda e: self.draw())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_motion)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Button-3>", self.on_menu)
        c.bind("<Motion>", self.on_hover)
        c.bind("<Leave>", lambda e: self.set_hover(None))
        c.bind("<MouseWheel>", lambda e: (c.yview_scroll(int(-e.delta / 40), "units"),
                                          self.draw()))
        self.menu = ui_menu(self.win)
        app.add_hotkey_tag(self.win)   # 面板被點到時，快捷鍵照樣能用
        self.set_owner()

    def set_owner(self):
        """用 Windows 的方式把面板「綁」在主視窗上：永遠在主視窗上面（不會被蓋住），
        主視窗縮到工作列時跟著藏起來、打開時跟著出現"""
        if os.name != "nt":
            return
        try:
            import ctypes
            self.win.update_idletasks()
            me = int(self.win.wm_frame(), 16)
            owner = int(self.app.root.wm_frame(), 16)
            u = ctypes.windll.user32
            setter = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
            setter.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            setter(me, -8, owner)       # -8 = GWLP_HWNDPARENT（擁有者）
        except Exception:
            pass

    # ----- 開關 -----
    def on_opts(self):
        pl = self.app.pl
        pl["lock"] = bool(self.lock.get())
        pl["auto"] = bool(self.auto.get())
        _, pl["loop"], shuffle = next(m for m in PLAY_MODES if m[0] == self.mode.get())
        if shuffle and not pl.get("shuffle"):
            self.app.pl_reshuffle()        # 剛打開隨機：重新洗一次順序
        pl["shuffle"] = shuffle
        self.app.pl_save()

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.update_pin()

    def update_pin(self):
        self.pin_btn.configure(text="已固定" if self.pinned else "固定",
                               **style("btn_primary" if self.pinned else "btn"))

    def place(self):
        v, S = self.app.video, self.S
        pw = int(self.WIDTH * S)
        h = max(v.winfo_height(), int(360 * S))
        x, y = v.winfo_rootx() + v.winfo_width() - pw, v.winfo_rooty()
        # 檢查面板「實際」的位置和大小，不對就再搬一次
        # （視窗快速放大、還原時，Windows 偶爾會漏掉搬移的指令）
        w = self.win
        if (w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()) == (x, y, pw, h):
            return
        self.geom = f"{pw}x{h}+{x}+{y}"
        if os.name == "nt":
            try:
                import ctypes
                hwnd = int(w.wm_frame(), 16)
                # SWP_NOZORDER | SWP_NOACTIVATE
                if ctypes.windll.user32.SetWindowPos(hwnd, 0, x, y, pw, h, 0x0004 | 0x0010):
                    return
            except Exception:
                pass
        w.geometry(self.geom)

    def show(self, pinned=False):
        self.pinned = pinned or (self.shown and self.pinned)
        self.update_pin()
        self.place()
        self.refresh_buttons()
        self.win.deiconify()
        self.win.lift()
        self.shown, self.left_at = True, None
        self.win.after(20, self.draw)

    def hide(self):
        focus = self.app.root.focus_get()
        self.cancel_press()
        self.win.withdraw()
        self.shown = self.pinned = False
        self.left_at = None
        if focus is not None and str(focus).startswith(str(self.win)):
            self.app.root.focus_force()

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def tick(self, foreground):
        """每 0.05 秒：沒固定時，滑鼠離開 1 秒後藏起來"""
        root = self.app.root
        if root.state() == "iconic":
            return       # 縮到工作列：Windows 會自動跟著藏起來，打開時再出現
        if self.app._tick_n % 5 == 0:
            self.place()
            if foreground and self.app._tick_n % 20 == 0:
                self.win.lift()    # 保險：確定在主視窗上面
        if self.pinned:
            return
        px, py = root.winfo_pointerxy()
        m = 12 * self.S
        x, y = self.win.winfo_rootx(), self.win.winfo_rooty()
        inside = (x - m <= px <= x + self.win.winfo_width() + m and
                  y - m <= py <= y + self.win.winfo_height() + m)
        if (inside and foreground) or self.press is not None:
            self.left_at = None
        elif self.left_at is None:
            self.left_at = time.time()
        elif time.time() - self.left_at >= self.HIDE_AFTER:
            self.hide()

    def refresh_buttons(self):
        app = self.app
        self.undo_btn.configure(state="normal" if app.pl_undo_stack else "disabled")
        self.redo_btn.configure(state="normal" if app.pl_redo_stack else "disabled")
        self.rm_btn.configure(state="normal" if app.pl_sel else "disabled")

    # ----- 畫清單 -----
    def row_h(self):
        return int(self.ROW * self.S)

    def image(self, png):
        if not png or not os.path.isfile(png):
            return None
        img = self.images.get(png)
        if img is None:
            try:
                img = tk.PhotoImage(file=png)
            except tk.TclError:
                return None
            self.images[png] = img
        return img

    def draw(self):
        if not self.shown:
            return
        app, c, S = self.app, self.canvas, self.S
        c.delete("all")
        items = app.pl["items"]
        w = c.winfo_width()
        rh = self.row_h()
        self.count.configure(text=f"{len(items)} 部" if items else "")
        self.refresh_buttons()
        if not items:
            c.configure(scrollregion=(0, 0, w, 1))
            c.create_text(w / 2, 70 * S, text="還沒有影片\n\n用「開啟檔案」一次選多個，\n或把影片拖進視窗",
                          fill=T["mu"], font=self.f_hint, justify="center")
            return
        c.configure(scrollregion=(0, 0, w, max(len(items) * rh, c.winfo_height())))
        tw, th = app.thumb_wh
        top = c.canvasy(0)
        bottom = top + c.winfo_height()
        for i, p in enumerate(items):
            y0 = i * rh
            if y0 + rh < top or y0 > bottom:
                continue          # 看不到的列不畫（清單很長時也很順）
            meta = app.pl_meta(p)
            cur, sel = p == app.path, p in app.pl_sel
            dragged = self.drag is not None and p in self.drag["items"]
            bg = T["pts"] if sel else T["acs"] if cur else T["so"] if i == self.hover else None
            if bg:
                c.create_rectangle(3 * S, y0 + 2 * S, w - 3 * S, y0 + rh - 2 * S, fill=bg,
                                   outline=T["pt"] if sel else "", width=max(1, int(2 * S)))
            tx, ty = 8 * S, y0 + (rh - th) / 2
            img = self.image(meta.get("thumb"))
            if img is not None:
                c.create_image(tx, ty, image=img, anchor="nw")
            else:
                c.create_rectangle(tx, ty, tx + tw, ty + th, fill=_mix(T["bd"], T["tx"], 0.08),
                                   outline="")
                icon = "♪" if meta.get("audio") else "…" if not meta.get("tried") else "▣"
                c.create_text(tx + tw / 2, ty + th / 2, text=icon, fill=T["mu"],
                              font=self.f_title)
            if sel:
                c.create_text(tx + 4 * S, ty + 3 * S, text="✓", anchor="nw", fill="#ffffff",
                              font=self.f_title)
            x = tx + tw + 10 * S
            room = w - x - 8 * S
            title = fit_text(meta["title"], self.f_title, room)
            c.create_text(x, y0 + rh / 2 - 10 * S, text=title, anchor="w",
                          fill=T["mu"] if dragged else T["tx"], font=self.f_title)
            if meta["missing"]:
                sub, color = "找不到檔案", T["danger"]
            else:
                sub = fmt_short(meta.get("dur"))
                if meta.get("site"):
                    sub = f"{meta['site']}・{sub}"
                color = T["mu"]
            if cur:
                sub, color = "▶ 播放中・" + sub, T["ac"]
            c.create_text(x, y0 + rh / 2 + 12 * S, text=fit_text(sub, self.f_small, room),
                          anchor="w", fill=color, font=self.f_small)
        if self.drag is not None and not self.drag.get("fav"):
            y = self.drag["ins"] * rh
            c.create_line(6 * S, y, w - 6 * S, y, fill=T["ac"], width=max(2, int(3 * S)))

    def set_hover(self, idx):
        if idx != self.hover:
            self.hover = idx
            self.draw()

    # ----- 滑鼠 -----
    def index_at(self, y, clamp=False):
        n = len(self.app.pl["items"])
        i = int(self.canvas.canvasy(y) // self.row_h())
        if clamp:
            return max(0, min(n - 1, i))
        return i if 0 <= i < n else None

    def on_hover(self, e):
        if self.press is None:
            self.set_hover(self.index_at(e.y))

    def cancel_press(self):
        if self.long_job is not None:
            self.win.after_cancel(self.long_job)
            self.long_job = None
        self.press = None
        self.drag = None

    def on_press(self, e):
        self.canvas.focus_set()
        self.cancel_press()
        i = self.index_at(e.y)
        if i is None:
            return
        self.press = {"i": i, "x": e.x, "y": e.y, "long": False}
        self.long_job = self.win.after(int(self.LONG_PRESS * 1000), self.on_long)

    def on_long(self):
        """長按：選取（之後點別部可以加選）"""
        self.long_job = None
        if self.press is None or self.drag is not None:
            return
        self.press["long"] = True
        p = self.app.pl["items"][self.press["i"]]
        self.app.pl_toggle_sel(p, True)

    def on_motion(self, e):
        pr = self.press
        if pr is None:
            return
        if self.drag is None:
            if abs(e.x - pr["x"]) + abs(e.y - pr["y"]) < 8 * self.S:
                return
            if self.long_job is not None:
                self.win.after_cancel(self.long_job)
                self.long_job = None
            items = self.app.pl["items"]
            p = items[pr["i"]]
            moving = [q for q in items if q in self.app.pl_sel] if p in self.app.pl_sel else [p]
            self.drag = {"items": moving, "ins": pr["i"]}
        # 拖到上下邊緣時自動捲動
        h = self.canvas.winfo_height()
        if e.y < 24 * self.S:
            self.canvas.yview_scroll(-1, "units")
        elif e.y > h - 24 * self.S:
            self.canvas.yview_scroll(1, "units")
        n = len(self.app.pl["items"])
        ins = int(round(self.canvas.canvasy(e.y) / self.row_h()))
        self.drag["ins"] = max(0, min(n, ins))
        fw = self.app.fav_win
        self.drag["fav"] = fw.ext_drag(e.x_root, e.y_root) if fw is not None else None
        self.draw()

    def on_release(self, e):
        pr, drag = self.press, self.drag
        if self.long_job is not None:
            self.win.after_cancel(self.long_job)
            self.long_job = None
        self.press = self.drag = None
        if pr is None:
            return
        app = self.app
        if app.fav_win is not None:
            app.fav_win.ext_end()
        if drag is not None and drag.get("fav"):
            app.fav_add_paths(drag["items"], drag["fav"])     # 拖到收藏視窗裡
        elif drag is not None:
            app.pl_move(drag["items"], drag["ins"])
        elif not pr["long"] and app.pl_sel:
            # 已經在選取模式：點一下就是加選 / 取消
            items = app.pl["items"]
            if pr["i"] < len(items):
                app.pl_toggle_sel(items[pr["i"]])
        self.draw()

    def on_double(self, e):
        i = self.index_at(e.y)
        if i is None or self.app.pl_sel:
            return
        self.app.pl_play(self.app.pl["items"][i])

    def on_menu(self, e):
        i = self.index_at(e.y)
        if i is None:
            return
        app = self.app
        p = app.pl["items"][i]
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="播放", command=lambda: app.pl_play(p))
        m.add_command(label="取消選取" if p in app.pl_sel else "選取",
                      command=lambda: app.pl_toggle_sel(p))
        m.add_command(label="從清單移除", command=lambda: app.pl_remove([p]))
        fav = app.fav_find(p)
        m.add_command(label="從收藏移除" if fav else "加入收藏",
                      command=lambda: app.fav_toggle(p))
        m.tk_popup(e.x_root, e.y_root)


class FavWindow:
    """收藏清單視窗：左邊是分組，右邊是這一組的影片 / 播放清單。
    雙擊播放・拖曳排序・拖到左邊的分組就搬過去・播放清單面板裡的影片也可以拖進來"""
    ROW = 74
    GROUP_ROW = 40

    def __init__(self, app):
        self.app = app
        S = self.S = app.S
        self.win = tk.Toplevel(app.root)
        self.win.withdraw()
        self.win.title("收藏清單")
        self.win.transient(app.root)
        self.win.configure(bg=T["bg"])
        self.win.geometry(f"{int(860 * S)}x{int(600 * S)}")
        self.win.minsize(int(620 * S), int(400 * S))
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.group = FAV_DEFAULT           # 目前看的分組
        self.sel = None                    # ("item", i) 或 ("child", i, j)
        self.msel = []                     # 長按多選的（照選的順序）
        self.long_job = None
        self.expanded = set()              # 展開的播放清單（用 id）
        self.rows = []                     # 右邊每一列：("item", i) / ("child", i, j)
        self.press = None
        self.drag = None                   # {"i": 第幾個, "ins": 插入位置, "group": 拖到哪一組}
        self.ext_hover = None              # 從播放清單面板拖過來時，指到哪一組
        self.images = {}
        self.f_title = tkfont.Font(family=FONT, size=10)
        self.f_small = tkfont.Font(family=FONT, size=9)
        self.f_arrow = tkfont.Font(family=FONT, size=11)
        self.f_num = tkfont.Font(family=MONO, size=10)

        top = ui_frame(self.win, on="bg")
        top.pack(fill="x", padx=16, pady=(12, 6))
        ui_label(top, "收藏清單", font=FONTS["sec"], on="bg").pack(side="left")

        def btn(parent, text, cmd, width=0, kind="btn", on="bg"):
            b = ui_button(parent, text, cmd, kind=kind, width=width, height=30, on=on,
                          font=FONTS["small"])
            b.pack(side="left", padx=(0, 5))
            return b

        bar = ui_frame(top, on="bg")
        bar.pack(side="right")
        self.play_btn = btn(bar, "播放", self.play_selected, 52, "btn_primary")
        self.load_btn = btn(bar, "載入成播放清單", self.load_selected, 112)
        self.make_btn = btn(bar, "組成播放清單", self.make_playlist, 100)
        self.rm_btn = btn(bar, "移除", self.remove_selected, 52)
        self.clear_btn = btn(bar, "取消選取", self.clear_msel, 76)
        self.undo_btn = btn(bar, "上一步", app.fav_undo, 62)
        self.redo_btn = btn(bar, "下一步", app.fav_redo, 62)

        body = ui_frame(self.win, on="bg")
        body.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        # 左邊：分組
        left = ui_card(body)
        left.pack(side="left", fill="y")
        ui_label(left, "分組", kind="muted", font=FONTS["head"]).pack(anchor="w", padx=12,
                                                                    pady=(10, 4))
        self.gcanvas = tk.Canvas(left, bg=T["card"], highlightthickness=0, bd=0,
                                 width=int(190 * S))
        self.gcanvas.pack(fill="both", expand=True, padx=6)
        self.gplay_btn = ui_button(left, "▶ 整組播放", self.play_group, kind="btn_primary",
                                   height=30, font=FONTS["small"])
        self.gplay_btn.pack(fill="x", padx=10, pady=(4, 0))
        gb = ui_frame(left)
        gb.pack(fill="x", padx=10, pady=(5, 10))
        btn(gb, "＋ 新增", self.add_group, 58, on="card")
        self.ren_btn = btn(gb, "改名", self.rename_group, 48, on="card")
        self.del_btn = btn(gb, "刪除", self.delete_group, 48, on="card")
        # 右邊：影片
        right = ui_card(body)
        right.pack(side="left", fill="both", expand=True, padx=(10, 0))
        self.head = ui_label(right, "", font=FONTS["head"], anchor="w")
        self.head.pack(fill="x", padx=14, pady=(10, 4))
        inner = ui_frame(right)
        inner.pack(fill="both", expand=True, padx=(8, 4), pady=(0, 8))
        self.canvas = tk.Canvas(inner, bg=T["card"], highlightthickness=0, bd=0,
                                yscrollincrement=int(24 * S))
        sb = ctk.CTkScrollbar(inner, command=lambda *a: (self.canvas.yview(*a), self.draw()),
                              width=12, fg_color=T["card"],
                              button_color=_mix(T["so"], T["tx"], 0.2),
                              button_hover_color=_mix(T["so"], T["tx"], 0.35))
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        ui_label(self.win, "雙擊影片播放（播放清單會換成只有這一部）・雙擊播放清單展開・長按多選後可以「播放」或「組成播放清單」・"
                           "拖曳排序、拖到左邊分組・Ctrl+Z 上一步・Esc 關閉",
                 kind="muted", font=FONTS["tiny"], on="bg").pack(fill="x", padx=16, pady=(0, 10))

        g, c = self.gcanvas, self.canvas
        g.bind("<Configure>", lambda e: self.draw_groups())
        g.bind("<ButtonPress-1>", self.on_group_click)
        g.bind("<Double-Button-1>", lambda e: self.rename_group())
        g.bind("<Button-3>", self.on_group_menu)
        c.bind("<Configure>", lambda e: self.draw())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_motion)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Button-3>", self.on_menu)
        c.bind("<MouseWheel>", lambda e: (c.yview_scroll(int(-e.delta / 40), "units"),
                                          self.draw()))
        for key, fn in (("<Control-z>", app.fav_undo), ("<Control-Z>", app.fav_undo),
                        ("<Control-y>", app.fav_redo), ("<Control-Y>", app.fav_redo),
                        ("<Delete>", self.remove_selected), ("<Escape>", self.esc_close)):
            self.win.bind(key, lambda e, fn=fn: fn())
        self.menu = ui_menu(self.win)
        self.win.after(10, self.show)

    def show(self):
        titlebar_theme(self.win)
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self.refresh()

    def close(self):
        self.win.withdraw()

    def esc_close(self):
        """Esc：關掉收藏清單（鍵盤焦點還給主視窗）"""
        self.cancel_long()
        self.close()
        self.app.root.focus_force()
        self.app.root.after(50, self.app.update_list_buttons)

    def shown(self):
        try:
            return bool(self.win.winfo_viewable())
        except tk.TclError:
            return False

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    # ----- 資料 -----
    def groups(self):
        return self.app.fav["groups"]

    def cur_items(self):
        return self.app.fav_group(self.group)

    def refresh(self):
        if self.group not in [g["name"] for g in self.groups()]:
            self.group = FAV_DEFAULT
            self.sel = None
        n = len(self.cur_items())
        # 刪掉或搬走之後，超出範圍的選取拿掉
        ok = lambda r: r[1] < n and (r[0] == "item" or  # noqa: E731
                                    r[2] < len(self.cur_items()[r[1]].get("items") or []))
        self.msel = [r for r in self.msel if ok(r)]
        if self.sel and not ok(self.sel):
            self.sel = None
        self.draw_groups()
        self.draw()

    def selected(self):
        """回傳 (種類, 項目, 上層播放清單)"""
        items = self.cur_items()
        try:
            if self.sel and self.sel[0] == "item":
                return "item", items[self.sel[1]], None
            if self.sel and self.sel[0] == "child":
                pl = items[self.sel[1]]
                return "child", pl["items"][self.sel[2]], pl
        except (IndexError, KeyError):
            pass
        return None, None, None

    def update_buttons(self):
        kind, it, _ = self.selected()
        on = lambda b, v: b.configure(state="normal" if v else "disabled")  # noqa: E731
        on(self.play_btn, it is not None or bool(self.msel))
        on(self.load_btn, not self.msel and kind == "item" and it.get("type") == "playlist")
        on(self.make_btn, bool(self.msel))
        on(self.gplay_btn, bool(self.cur_items()))
        on(self.rm_btn, it is not None or bool(self.msel))
        on(self.clear_btn, bool(self.msel))
        on(self.undo_btn, bool(self.app.fav_undo_stack))
        on(self.redo_btn, bool(self.app.fav_redo_stack))
        fixed = self.group == FAV_DEFAULT
        on(self.ren_btn, not fixed)
        on(self.del_btn, not fixed)

    def clear_msel(self):
        self.msel = []
        self.draw()

    # ----- 左邊：分組 -----
    def group_at(self, y_root):
        """螢幕座標 y 指到哪一組（不在分組區就回傳 None）"""
        g = self.gcanvas
        y = g.canvasy(y_root - g.winfo_rooty())
        i = int(y // int(self.GROUP_ROW * self.S))
        groups = self.groups()
        return groups[i]["name"] if 0 <= i < len(groups) else None

    def in_groups(self, x_root, y_root):
        g = self.gcanvas
        return (g.winfo_rootx() <= x_root < g.winfo_rootx() + g.winfo_width() and
                g.winfo_rooty() <= y_root < g.winfo_rooty() + g.winfo_height())

    def draw_groups(self):
        g, S = self.gcanvas, self.S
        g.delete("all")
        w = g.winfo_width()
        rh = int(self.GROUP_ROW * S)
        target = (self.drag or {}).get("group") or self.ext_hover
        for i, grp in enumerate(self.groups()):
            y0 = i * rh
            name = grp["name"]
            bg = T["pts"] if name == target else T["acs"] if name == self.group else None
            if bg:
                g.create_rectangle(2 * S, y0 + 2 * S, w - 2 * S, y0 + rh - 2 * S, fill=bg,
                                   outline=T["pt"] if name == target else "")
            g.create_text(12 * S, y0 + rh / 2, text=fit_text(name, self.f_title, w - 60 * S),
                          anchor="w", fill=T["tx"], font=self.f_title)
            g.create_text(w - 10 * S, y0 + rh / 2, text=str(len(grp["items"])), anchor="e",
                          fill=T["mu"], font=self.f_small)
        g.configure(scrollregion=(0, 0, w, max(1, len(self.groups()) * rh)))

    def on_group_click(self, e):
        name = self.group_at(e.y_root)
        if name and name != self.group:
            self.group = name
            self.sel = None
            self.msel = []
            self.canvas.yview_moveto(0)
            self.refresh()

    def add_group(self):
        name = ask_string(self.win, "新增分組", "分組名稱：")
        if not name or not name.strip():
            return
        name = name.strip()
        if name in [g["name"] for g in self.groups()]:
            messagebox.showinfo("名字重複", f"已經有「{name}」這個分組了。", parent=self.win)
            return
        self.app.fav_change(lambda: self.groups().append({"name": name, "items": []}))
        self.group = name
        self.sel = None
        self.refresh()

    def rename_group(self):
        if self.group == FAV_DEFAULT:
            return
        name = ask_string(self.win, "分組改名", "新的名稱：", self.group)
        if not name or not name.strip() or name.strip() == self.group:
            return
        name = name.strip()
        if name in [g["name"] for g in self.groups()]:
            messagebox.showinfo("名字重複", f"已經有「{name}」這個分組了。", parent=self.win)
            return
        old = self.group

        def do():
            for g in self.groups():
                if g["name"] == old:
                    g["name"] = name
        self.app.fav_change(do)
        self.group = name
        self.refresh()

    def delete_group(self):
        if self.group == FAV_DEFAULT:
            return
        old = self.group
        n = len(self.cur_items())
        if n and not messagebox.askyesno(
                "刪除分組", f"「{old}」裡面還有 {n} 個收藏，要一起刪掉嗎？\n"
                           "（刪錯了可以按「上一步」復原）", parent=self.win):
            return
        self.app.fav_change(lambda: self.groups().__setitem__(
            slice(None), [g for g in self.groups() if g["name"] != old]))
        self.group = FAV_DEFAULT
        self.sel = None
        self.refresh()

    def on_group_menu(self, e):
        """分組按右鍵：先切到那一組，再跳出選單"""
        name = self.group_at(e.y_root)
        if not name:
            return
        if name != self.group:
            self.group = name
            self.sel = None
            self.msel = []
            self.canvas.yview_moveto(0)
            self.refresh()
        fixed = name == FAV_DEFAULT
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="整組播放", command=self.play_group,
                      state="normal" if self.cur_items() else "disabled")
        m.add_separator()
        m.add_command(label="改名", command=self.rename_group,
                      state="disabled" if fixed else "normal")
        m.add_command(label="刪除", command=self.delete_group,
                      state="disabled" if fixed else "normal")
        m.tk_popup(e.x_root, e.y_root)

    def play_group(self):
        """整組播放：照收藏的順序（存的播放清單展開成裡面每一部），找不到的檔案跳過，
        接在目前播放清單的後面，從這一組的第一部開始播"""
        paths = []
        for it in self.cur_items():
            if it.get("type") == "playlist":
                paths += [k.get("path") for k in it.get("items") or []]
            else:
                paths.append(it.get("path"))
        ok = [p for p in paths if p and (is_stream(p) or os.path.isfile(p))]
        if not ok:
            messagebox.showinfo("整組播放", f"「{self.group}」裡沒有找得到的影片。", parent=self.win)
            return
        self.app.fav_play_many(ok)
        skipped = len([p for p in paths if p]) - len(ok)
        if skipped:
            self.app.status.config(text=f"已把「{self.group}」加進播放清單（{skipped} 部找不到檔案，跳過）")

    def make_playlist(self):
        """多選的影片組成一個播放清單：收進新清單，原本的從分組拿掉（按「上一步」可以復原）。
        選到的播放清單會展開放進來（原本那個清單也拿掉）；
        選到「播放清單裡的某一部」只複製過來，不會從原本的清單拿掉"""
        if not self.msel:
            return
        items = self.cur_items()
        entries, take = [], []
        for row in self.msel:
            if row[0] == "child":
                kids = [items[row[1]]["items"][row[2]]]
            else:
                it = items[row[1]]
                take.append(it)
                kids = (it.get("items") or []) if it.get("type") == "playlist" else [it]
            for k in kids:
                if k.get("path") and k["path"] not in [x["path"] for x in entries]:
                    entries.append({"path": k["path"], "title": k.get("title"),
                                    "dur": k.get("dur")})
        if not entries:
            return
        name = ask_string(self.win, "組成播放清單", f"把選的 {len(entries)} 部組成播放清單\n名稱：",
                          "播放清單 " + time.strftime("%Y-%m-%d %H:%M"))
        if name is None:
            return
        name = name.strip() or "播放清單"
        # 新清單放在選到的第一個收藏原本的位置
        firsts = [i for i, it in enumerate(items) if any(it is t for t in take)]
        at = firsts[0] if firsts else len(items)
        group = self.group

        def do():
            lst = self.app.fav_group(group)
            keep = [it for it in lst if not any(it is t for t in take)]
            pos = len([it for it in lst[:at] if not any(it is t for t in take)])
            keep.insert(pos, {"type": "playlist", "name": name, "items": entries})
            lst[:] = keep
        self.app.fav_change(do, f"已組成播放清單「{name}」（{len(entries)} 部，按「上一步」可以復原）")
        self.msel = []
        self.sel = ("item", at)
        self.refresh()

    # ----- 右邊：影片 -----
    def row_h(self):
        return int(self.ROW * self.S)

    def image(self, png):
        if not png or not os.path.isfile(png):
            return None
        img = self.images.get(png)
        if img is None:
            try:
                img = tk.PhotoImage(file=png)
            except tk.TclError:
                return None
            self.images[png] = img
        return img

    def entry_info(self, it):
        """一個收藏要顯示的：名稱、小字、預覽圖、找不到檔案"""
        app = self.app
        if it.get("type") == "playlist":
            kids = it.get("items") or []
            total = sum(k.get("dur") or app.pl_meta(k["path"]).get("dur") or 0 for k in kids)
            thumb = None
            for k in kids:
                thumb = app.pl_meta(k["path"]).get("thumb")
                if thumb:
                    break
            return {"title": it.get("name") or "播放清單", "thumb": thumb, "missing": False,
                    "sub": f"播放清單・{len(kids)} 部・{fmt_short(total)}"}
        m = app.pl_meta(it["path"])
        if not m.get("thumb") or not m.get("dur"):
            app.pl_need_info(it["path"])
        sub = fmt_short(it.get("dur") or m.get("dur"))
        if m.get("site"):
            sub = f"{m['site']}・{sub}"
        return {"title": it.get("title") or m["title"], "thumb": m.get("thumb"),
                "missing": m["missing"], "sub": sub, "audio": m.get("audio")}

    def build_rows(self):
        self.rows = []
        for i, it in enumerate(self.cur_items()):
            self.rows.append(("item", i))
            if it.get("type") == "playlist" and id(it) in self.expanded:
                for j in range(len(it.get("items") or [])):
                    self.rows.append(("child", i, j))

    def draw(self):
        c, S, app = self.canvas, self.S, self.app
        c.delete("all")
        self.build_rows()
        items = self.cur_items()
        self.head.configure(text=f"{self.group}　{len(items)} 個" +
                            (f"　（已選 {len(self.msel)} 個）" if self.msel else ""))
        self.update_buttons()
        w = c.winfo_width()
        rh = self.row_h()
        if not items:
            c.configure(scrollregion=(0, 0, w, 1))
            c.create_text(w / 2, 80 * S, text="這一組還沒有收藏\n\n按清單卡的 ☆ 收藏目前的影片，\n"
                                              "或從播放清單面板把影片拖進來",
                          fill=T["mu"], font=self.f_title, justify="center")
            return
        c.configure(scrollregion=(0, 0, w, max(len(self.rows) * rh, c.winfo_height())))
        tw, th = app.thumb_wh
        top = c.canvasy(0)
        bottom = top + c.winfo_height()
        for r, row in enumerate(self.rows):
            y0 = r * rh
            if y0 + rh < top or y0 > bottom:
                continue          # 看不到的列不畫
            child = row[0] == "child"
            it = items[row[1]]["items"][row[2]] if child else items[row[1]]
            is_pl = not child and it.get("type") == "playlist"
            info = self.entry_info(dict(it, type="video") if child else it)
            picked = row in self.msel
            if picked or row == self.sel:
                c.create_rectangle(3 * S, y0 + 2 * S, w - 3 * S, y0 + rh - 2 * S, fill=T["pts"],
                                   outline=T["pt"], width=max(1, int(2 * S)))
            elif it.get("path") and it.get("path") == app.path:
                c.create_rectangle(3 * S, y0 + 2 * S, w - 3 * S, y0 + rh - 2 * S, fill=T["acs"],
                                   outline="")
            # 編號（展開的播放清單裡面也有自己的編號）
            x = 8 * S + (40 * S if child else 0)
            num = row[2] + 1 if child else row[1] + 1
            c.create_text(x + 22 * S, y0 + rh / 2, text=str(num), anchor="e",
                          fill=T["mu"], font=self.f_num)
            x += 28 * S
            if is_pl:
                arrow = "▼" if id(it) in self.expanded else "▶"
                c.create_text(x + 7 * S, y0 + rh / 2, text=arrow, fill=T["tx"], font=self.f_arrow)
                x += 20 * S
            ty = y0 + (rh - th) / 2
            if is_pl:
                x = self.draw_stack(c, it, x, ty, tw, th)
            else:
                img = self.image(info["thumb"])
                if img is not None:
                    c.create_image(x, ty, image=img, anchor="nw")
                else:
                    c.create_rectangle(x, ty, x + tw, ty + th,
                                       fill=_mix(T["bd"], T["tx"], 0.08), outline="")
                    c.create_text(x + tw / 2, ty + th / 2, text="♪" if info.get("audio") else "▣",
                                  fill=T["mu"], font=self.f_title)
                if picked:
                    c.create_text(x + 4 * S, ty + 3 * S, text="✓", anchor="nw", fill="#ffffff",
                                  font=self.f_title)
                x += tw
            tx = x + 10 * S
            room = w - tx - 8 * S
            c.create_text(tx, y0 + rh / 2 - 10 * S, text=fit_text(info["title"], self.f_title, room),
                          anchor="w", fill=T["tx"], font=self.f_title)
            sub, color = (("找不到檔案", T["danger"]) if info["missing"] else (info["sub"], T["mu"]))
            c.create_text(tx, y0 + rh / 2 + 12 * S, text=fit_text(sub, self.f_small, room),
                          anchor="w", fill=color, font=self.f_small)
        if self.drag is not None and self.drag.get("ins") is not None and not self.drag.get("group"):
            y = self.ins_y(self.drag["ins"])
            c.create_line(6 * S, y, w - 6 * S, y, fill=T["ac"], width=max(2, int(3 * S)))
        if self.ext_hover == "__items__":
            c.create_rectangle(2, 2, w - 2, max(len(self.rows) * rh, c.winfo_height()) - 2,
                               outline=T["ac"], width=max(2, int(2 * S)))

    def draw_stack(self, c, it, x, ty, tw, th):
        """播放清單：前 3 部的預覽圖往右上錯開疊起來（像一疊卡片），回傳右邊界"""
        S, app = self.S, self.app
        kids = (it.get("items") or [])[:3]
        n = max(1, len(kids))
        step_x, step_y = 10 * S, 3 * S
        top = ty + step_y * (n - 1) / 2
        for k in reversed(range(n)):          # 後面的先畫，最前面的最後畫
            lx, ly = x + k * step_x, top - k * step_y
            m = app.pl_meta(kids[k]["path"]) if k < len(kids) else {}
            if k < len(kids) and (not m.get("thumb") or not m.get("dur")):
                app.pl_need_info(kids[k]["path"])
            img = self.image(m.get("thumb"))
            pad = max(1, int(2 * S))
            c.create_rectangle(lx - pad, ly - pad, lx + tw + pad, ly + th + pad, fill=T["card"],
                               outline=_mix(T["bd"], T["tx"], 0.15))
            if img is not None:
                c.create_image(lx, ly, image=img, anchor="nw")
            else:
                c.create_rectangle(lx, ly, lx + tw, ly + th, fill=_mix(T["bd"], T["tx"], 0.08),
                                   outline="")
        c.create_text(x + tw - 6 * S, top + th - 5 * S, text=f"☰ {len(it.get('items') or [])}",
                      anchor="se", fill="#ffffff", font=self.f_small)
        return x + tw + step_x * (n - 1)

    def ins_y(self, ins):
        """第 ins 個收藏前面那條線的位置"""
        for r, row in enumerate(self.rows):
            if row[0] == "item" and row[1] == ins:
                return r * self.row_h()
        return len(self.rows) * self.row_h()

    def row_at(self, y):
        r = int(self.canvas.canvasy(y) // self.row_h())
        return self.rows[r] if 0 <= r < len(self.rows) else None

    # ----- 滑鼠 -----
    def on_press(self, e):
        self.canvas.focus_set()
        self.cancel_long()
        row = self.row_at(e.y)
        self.press = None
        if row is None:
            self.sel = None
            self.draw()
            return
        it = self.cur_items()[row[1]]
        # 點播放清單前面的 ▶ / ▼：展開 / 收起
        if row[0] == "item" and it.get("type") == "playlist" and e.x < 56 * self.S:
            self.expanded ^= {id(it)}
            self.draw()
            return
        self.press = {"row": row, "x": e.x, "y": e.y, "long": False}
        if not self.msel:
            self.sel = row
        self.long_job = self.win.after(int(PlaylistPanel.LONG_PRESS * 1000), self.on_long)
        self.draw()

    def cancel_long(self):
        if self.long_job is not None:
            self.win.after_cancel(self.long_job)
            self.long_job = None

    def on_long(self):
        """長按：多選（之後點別的可以加選）"""
        self.long_job = None
        if self.press is None or self.drag is not None:
            return
        self.press["long"] = True
        row = self.press["row"]
        if row not in self.msel:
            self.msel.append(row)
        self.sel = None
        self.draw()

    def on_motion(self, e):
        pr = self.press
        if pr is None or pr["row"][0] != "item":
            return     # 播放清單裡面的影片不能拖
        if self.drag is None:
            if abs(e.x - pr["x"]) + abs(e.y - pr["y"]) < 8 * self.S:
                return
            self.cancel_long()
            self.drag = {"i": pr["row"][1], "ins": pr["row"][1], "group": None}
        if self.in_groups(e.x_root, e.y_root):
            name = self.group_at(e.y_root)
            self.drag["group"] = name if name != self.group else None
        else:
            self.drag["group"] = None
            h = self.canvas.winfo_height()
            if e.y < 24 * self.S:
                self.canvas.yview_scroll(-1, "units")
            elif e.y > h - 24 * self.S:
                self.canvas.yview_scroll(1, "units")
            row = self.row_at(e.y)
            n = len(self.cur_items())
            if row is None:
                ins = n if self.canvas.canvasy(e.y) > 0 else 0
            else:
                i = row[1]
                r = self.rows.index(row)
                lower = self.canvas.canvasy(e.y) - r * self.row_h() > self.row_h() / 2
                ins = i + 1 if (lower and row[0] == "item") or row[0] == "child" else i
            self.drag["ins"] = max(0, min(n, ins))
        self.draw_groups()
        self.draw()

    def on_release(self, e):
        self.cancel_long()
        drag, pr = self.drag, self.press
        self.drag = self.press = None
        if drag is None:
            if pr is not None and not pr["long"] and self.msel:
                # 已經在多選：點一下就是加選 / 取消
                row = pr["row"]
                if row in self.msel:
                    self.msel.remove(row)
                else:
                    self.msel.append(row)
                self.draw()
            return
        app, i = self.app, drag["i"]
        if drag.get("group"):
            target = drag["group"]

            def move():
                items = self.cur_items()
                it = items.pop(i)
                app.fav_group(target).append(it)
            app.fav_change(move, f"已搬到「{target}」")
            self.sel = None
        else:
            ins = drag["ins"]
            if ins in (i, i + 1):
                self.draw_groups()
                self.draw()
                return

            def reorder():
                items = self.cur_items()
                it = items.pop(i)
                items.insert(ins - 1 if ins > i else ins, it)
            app.fav_change(reorder, "已調整收藏順序")
            self.sel = ("item", ins - 1 if ins > i else ins)
        self.refresh()

    def on_double(self, e):
        """雙擊：影片 → 播放；播放清單 → 展開 / 收起；播放清單裡的影片 → 載入整個清單，從這部開始播"""
        if self.msel:
            return
        row = self.row_at(e.y)
        if row is None:
            return
        it = self.cur_items()[row[1]]
        if row[0] == "item" and it.get("type") == "playlist":
            if e.x >= 56 * self.S:          # 點在 ▶ 上已經在 on_press 處理過了
                self.expanded ^= {id(it)}
                self.draw()
            return
        self.sel = row
        self.play_selected()

    def on_menu(self, e):
        row = self.row_at(e.y)
        if row is None:
            return
        self.sel = row
        self.draw()
        kind, it, _ = self.selected()
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="播放", command=self.play_selected)
        if kind == "item" and it.get("type") == "playlist":
            m.add_command(label="載入成播放清單", command=self.load_selected)
            m.add_command(label="改名", command=self.rename_playlist)
        if kind == "item":
            sub = ui_menu(m)
            for g in self.groups():
                if g["name"] != self.group:
                    sub.add_command(label=g["name"],
                                    command=lambda n=g["name"]: self.move_selected(n))
            m.add_cascade(label="搬到分組", menu=sub,
                          state="normal" if len(self.groups()) > 1 else "disabled")
        m.add_separator()
        m.add_command(label="移除", command=self.remove_selected)
        m.tk_popup(e.x_root, e.y_root)

    # ----- 動作 -----
    def play_selected(self):
        app = self.app
        if self.msel:
            # 多選：全部加到目前播放清單的後面，播選到的第一部（播放清單會展開成裡面每一部）
            items, paths = self.cur_items(), []
            for row in self.msel:
                if row[0] == "child":
                    paths.append(items[row[1]]["items"][row[2]]["path"])
                elif items[row[1]].get("type") == "playlist":
                    paths += [k["path"] for k in items[row[1]].get("items") or []]
                else:
                    paths.append(items[row[1]]["path"])
            self.msel = []
            self.draw()
            app.fav_play_many(paths)
            return
        kind, it, parent = self.selected()
        if it is None:
            return
        if kind == "item" and it.get("type") == "playlist":
            app.fav_load_playlist(it)
        elif kind == "child":
            app.fav_load_playlist(parent, start=self.sel[2])
        else:
            app.fav_play_single(it["path"])

    def load_selected(self):
        kind, it, _ = self.selected()
        if kind == "item" and it.get("type") == "playlist":
            self.app.fav_load_playlist(it)

    def rename_playlist(self):
        kind, it, _ = self.selected()
        if kind != "item" or it.get("type") != "playlist":
            return
        name = ask_string(self.win, "播放清單改名", "新的名稱：", it.get("name") or "")
        if name and name.strip():
            self.app.fav_change(lambda: it.__setitem__("name", name.strip()))
            self.refresh()

    def move_selected(self, target):
        kind, it, _ = self.selected()
        if kind != "item":
            return
        i = self.sel[1]

        def move():
            self.app.fav_group(target).append(self.cur_items().pop(i))
        self.app.fav_change(move, f"已搬到「{target}」")
        self.sel = None
        self.refresh()

    def remove_selected(self):
        items = self.cur_items()
        rows = list(self.msel) or ([self.sel] if self.selected()[1] is not None else [])
        if not rows:
            return
        # 先找出要刪的東西本身，再一個一個拿掉（才不會因為位置變了刪錯）
        targets = []
        for row in rows:
            if row[0] == "item":
                targets.append((None, items[row[1]]))
            else:
                parent = items[row[1]]
                targets.append((parent, parent["items"][row[2]]))

        def remove():
            for parent, obj in targets:
                lst = self.cur_items() if parent is None else parent["items"]
                for k, x in enumerate(lst):
                    if x is obj:
                        del lst[k]
                        break
        self.app.fav_change(remove, f"已移除 {len(targets)} 個（按「上一步」可以復原）")
        self.sel = None
        self.msel = []
        self.refresh()

    # ----- 從播放清單面板拖進來 -----
    def ext_drag(self, x_root, y_root):
        """播放清單面板拖曳中：指到哪裡就亮哪裡；回傳會放到哪一組（不在視窗上就是 None）"""
        old = self.ext_hover
        target = None
        if self.shown():
            if self.in_groups(x_root, y_root):
                target = self.group_at(y_root)
            else:
                c = self.canvas
                if (c.winfo_rootx() <= x_root < c.winfo_rootx() + c.winfo_width() and
                        c.winfo_rooty() <= y_root < c.winfo_rooty() + c.winfo_height()):
                    target = "__items__"
        self.ext_hover = target
        if target != old:
            self.draw_groups()
            self.draw()
        return self.group if target == "__items__" else target

    def ext_end(self):
        if self.ext_hover is not None:
            self.ext_hover = None
            self.draw_groups()
            self.draw()


# ---------- 主程式 ----------
class SubListWindow:
    """字幕列表：每一條的時間和內容，點一下就跳過去。
    播放時自動標亮、捲到目前這句；自己捲動的話先停 4 秒再跟。換影片時跟著換"""
    PAUSE = 4.0     # 自己捲動後，暫停自動捲動幾秒
    NAME = "字幕列表"
    NONE = "（這部影片沒有字幕）"

    def __init__(self, app):
        self.app = app
        S = app.S
        self.win = win = ctk.CTkToplevel(app.root, fg_color=T["bg"])
        win.after(50, lambda: titlebar_theme(win))
        win.title(self.NAME)
        win.geometry("560x560")
        win.minsize(380, 300)
        win.transient(app.root)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())
        body = ui_frame(win, on="bg")
        body.pack(fill="both", expand=True, padx=14, pady=12)

        top = ui_frame(body, on="bg")
        top.pack(fill="x", pady=(0, 8))
        self.src_box = ui_option(top, [""], "", lambda v: self.pick(v), width=230, on="bg")
        self.src_box.pack(side="left")
        self.search = ctk.CTkEntry(top, height=32, corner_radius=10, font=FONTS["ui"],
                                   placeholder_text="搜尋內容…")
        styled(self.search, "entry", "bg")
        self.search.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.search.bind("<KeyRelease>", lambda e: self.schedule_filter())

        card = ui_card(body, on="bg", radius=12)
        card.pack(fill="both", expand=True)
        inner = ui_frame(card)
        inner.pack(fill="both", expand=True, padx=int(8 * S), pady=int(8 * S))
        self.lb = tk.Listbox(inner, font=FONTS["tk10"], activestyle="none", bd=0,
                             highlightthickness=0, bg=T["card"], fg=T["tx"],
                             selectbackground=T["acs"], selectforeground=T["tx"],
                             relief="flat", exportselection=False)
        sb = ctk.CTkScrollbar(inner, command=self.on_scrollbar, width=12, fg_color=T["card"],
                              button_color=_mix(T["so"], T["tx"], 0.2),
                              button_hover_color=_mix(T["so"], T["tx"], 0.35))
        self.lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lb.pack(side="left", fill="both", expand=True)
        self.lb.bind("<ButtonRelease-1>", self.on_click)
        self.lb.bind("<MouseWheel>", lambda e: self.user_scrolled())

        bar = ui_frame(body, on="bg")
        bar.pack(fill="x", pady=(8, 0))
        self.info = ui_label(bar, "", kind="muted", font=FONTS["small"], on="bg")
        self.info.pack(side="left")
        ui_button(bar, "關閉", self.close, on="bg", width=64).pack(side="right")

        self.sources = {}       # 下拉選單的名稱 → 字幕來源
        self.sig = None         # 影片 + 來源清單（變了就重新整理）
        self.cur = None         # 目前選的來源名稱
        self.cues = []          # 這個來源全部的 (開始, 結束, 文字)
        self.rows = []          # 列表裡每一行對應的 cue（搜尋時只顯示一部分）
        self.starts = []
        self.lit = None         # 目前標亮的那一行
        self.hold = 0.0         # 自己捲動後，到這個時間之前不自動捲動
        self.loading = None
        self._filter_job = None
        self.refresh(force=True)

    # ----- 來源 -----
    def alive(self):
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        self.app.sub_win = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def refresh(self, force=False):
        """影片或字幕清單變了，就重新整理下拉選單（每秒檢查一次）"""
        app = self.app
        srcs = [x for x in app.subtitle_sources() if not x.get("bitmap")] if app.path else []
        sig = (app.key, tuple(x["key"] for x in srcs))
        if sig == self.sig and not force:
            return
        same_video = self.sig is not None and self.sig[0] == app.key
        self.sig = sig
        self.win.title(f"{self.NAME} - {app.display_name()}" if app.path else self.NAME)
        self.sources = {}
        for x in srcs:
            name = x["label"]
            while name in self.sources:
                name += " "
            self.sources[name] = x
        names = list(self.sources)
        none = self.NONE
        self.src_box.configure(values=names or [none])
        keep = self.cur if same_video and self.cur in self.sources else None
        if keep is None:
            # 預設：正在顯示的字幕 → 第一條字幕 → 其他
            keep = next((n for n, x in self.sources.items() if x.get("selected")), None) or \
                next((n for n, x in self.sources.items() if not x["extra"]), None) or \
                (names[0] if names else None)
        if keep is None:
            self.src_box.set(none)
            self.cur, self.cues = None, []
            self.fill()
            return
        self.src_box.set(keep)
        if keep != self.cur or not same_video or force:
            self.pick(keep)

    def pick(self, name):
        src = self.sources.get(name)
        if src is None:
            return
        self.cur = name
        app = self.app
        cache_key = (app.key, src["key"])
        if cache_key in app.sub_cue_cache:
            self.set_cues(app.sub_cue_cache[cache_key])
            return
        self.cues = []
        self.fill(loading=True)
        token = object()
        self.loading = token
        result = {}
        ff = find_ffmpeg()

        def work():
            try:
                text, ext = app.load_sub_text(src, ff)
                if ext in (".ass", ".ssa"):
                    _, fields, events = parse_ass(text)
                    cues = ass_cues(fields, events)
                else:
                    cues = parse_cues(text)
                result["cues"] = sorted(cues, key=lambda c: c[0])
            except Exception as e:
                result["err"] = clean_error(str(e)) or str(e)

        def wait():
            if self.loading is not token or not self.alive():
                return
            if th.is_alive():
                self.win.after(100, wait)
                return
            self.loading = None
            if "err" in result:
                self.cues = []
                self.fill(error=result["err"])
                return
            app.sub_cue_cache[cache_key] = result["cues"]
            self.set_cues(result["cues"])

        th = threading.Thread(target=work, daemon=True)
        th.start()
        self.win.after(100, wait)

    def set_cues(self, cues):
        self.loading = None
        self.cues = cues
        self.fill()

    # ----- 列表 -----
    def schedule_filter(self):
        if self._filter_job:
            self.win.after_cancel(self._filter_job)
        self._filter_job = self.win.after(200, self.fill)

    def fill(self, loading=False, error=None):
        self._filter_job = None
        lb = self.lb
        lb.delete(0, "end")
        self.lit = None
        word = self.search.get().strip().lower()
        self.rows = [c for c in self.cues if not word or word in c[2].lower()]
        self.starts = [c[0] for c in self.rows]
        if not self.rows:
            if loading:
                msg = "讀取中…"
            elif error:
                msg = f"讀不到這條字幕：{error}"
            elif not self.cues:
                msg = "（沒有內容）" if self.cur else self.NONE
            else:
                msg = f"找不到「{word}」"
            lb.insert("end", msg)
            lb.itemconfig(0, foreground=T["mu"])
            self.info.configure(text="")
            return
        lb.insert("end", *[f"{fmt_time(a)}   {t.replace(chr(10), ' / ')}"
                           for a, _, t in self.rows])
        n, total = len(self.rows), len(self.cues)
        self.info.configure(text=(f"共 {total} 條" if n == total else
                                  f"找到 {n} 條（共 {total} 條）") + "・點一下跳到那裡")
        self.hold = 0.0
        self.follow(force=True)

    def on_click(self, e):
        if not self.rows:
            return
        i = self.lb.nearest(e.y)
        if not 0 <= i < len(self.rows):
            return
        t = self.rows[i][0]
        self.hold = time.monotonic() + 1.0   # 剛點的那一行不要馬上被捲走
        self.app.seek_to(t)
        self.app.status.configure(text=f"跳到 {fmt_time(t)}")

    def on_scrollbar(self, *a):
        self.lb.yview(*a)
        self.user_scrolled()

    def user_scrolled(self):
        self.hold = time.monotonic() + self.PAUSE

    def follow(self, force=False):
        """標亮目前播到的那一行，必要時捲過去（主畫面定時呼叫）"""
        if not self.rows:
            return
        pos = self.app.cur_pos()
        if pos is None:
            return
        i = bisect.bisect_right(self.starts, pos + 0.001) - 1
        if i < 0:
            i = None
        if i != self.lit:
            if self.lit is not None and self.lit < self.lb.size():
                self.lb.itemconfig(self.lit, background=T["card"], foreground=T["tx"])
            if i is not None:
                self.lb.itemconfig(i, background=T["acs"], foreground=T["tx"])
            self.lit = i
            force = True
        if force and i is not None and time.monotonic() >= self.hold:
            # 目前這行不在畫面裡（或太靠下面）：捲到讓它在上面約三分之一的位置
            top, bottom = self.lb.yview()
            size = self.lb.size()
            seen = max(1, round((bottom - top) * size))
            first = self.lb.nearest(0)
            if not first <= i <= first + seen - 3:
                self.lb.yview(max(0, i - seen // 3))


class UpdatePart:
    """主畫面：環境檢查、線上更新"""

    # ================= 環境檢查 =================
    def check_env(self, latest=False, then=None):
        """在背景檢查配件的版本；latest=True 時也去問有沒有新版"""
        mpv_ver = str(self.prop("mpv_version") or "")

        def where(p):
            if not p:
                return ""
            d = os.path.normcase(os.path.dirname(os.path.abspath(p)))
            return "（程式資料夾）" if d == os.path.normcase(APP_DIR) else "（系統裡）"

        def work():
            info = {}
            dll = next((os.path.join(d, n) for d in _dll_dirs for n in ("libmpv-2.dll",
                                                                          "mpv-2.dll")
                        if os.path.isfile(os.path.join(d, n))), None)
            info["libmpv"] = {"path": dll or "mpv", "where": where(dll),
                              "version": mpv_ver.replace("mpv ", "")}
            ff = find_ffmpeg()
            v = tool_version(ff, ["-version"]) if ff else ""
            m = re.search(r"version\s+(\S+)", v)
            info["ffmpeg"] = {"path": ff, "where": where(ff), "version": m.group(1) if m else v}
            newest, pycheck = None, None
            self.q.put(("call", lambda: self.on_env(info, latest, newest, then, pycheck)))

        threading.Thread(target=work, daemon=True).start()

    def on_env(self, info, asked, newest, then, pycheck=None):
        self.env = info
        self.update_update_hint()
        if then:
            then()

    def startup_check(self):
        s = self.settings
        auto = False
        self.check_env(latest=auto, then=self.startup_reminder)
        if s.get("update_auto_check", True) and \
                time.time() - float(s.get("update_last_check") or 0) > 86400:
            self.root.after(3000, lambda: self.check_updates(ask=True))
        else:
            self.root.after(3000, lambda: self.check_updates(ask=False))

    def startup_reminder(self):
        """缺少配件時，在狀態列小小提醒一次"""
        check = {"ffmpeg"}
        missing = [(name, effect) for key, name, effect in TOOLS
                   if key in check and not (self.env.get(key) or {}).get("path")]
        if not self.settings.get("first_run_done"):
            # 第一次開啟：缺配件就跳出來說清楚（全部都有就不打擾）
            self.settings["first_run_done"] = True
            self.save_settings()
            if missing:
                messagebox.showwarning(
                    "缺少配件", "這台電腦少了下面的配件：\n\n" +
                    "\n".join(f"・{n}：{e}" for n, e in missing) +
                    "\n\n其他功能可以照常使用。詳細請看 設定 → 環境檢查。", parent=self.root)
                return
        if missing and not self.path:
            text = "；".join(f"缺少{n}：{e}" for n, e in missing)
            self.status.config(text=text + "（詳細請看 設定 → 環境檢查）")


    def update_reminder(self):
        """有沒有東西要提醒更新（「設定」按鈕上的小紅點）"""
        if getattr(self, "updates", None):
            return True
        return False

    # ================= 線上更新 =================
    def check_updates(self, ask=True, then=None):
        """在背景問 GitHub 有沒有新版。ask=True：有新版就跳出提示"""
        def work():
            try:
                found, errors = find_updates()
            except Exception as e:
                found, errors = [], [str(e)]
            self.q.put(("call", lambda: self.on_updates(found, errors, ask, then)))
        threading.Thread(target=work, daemon=True).start()

    def on_updates(self, found, errors, ask, then=None):
        self.updates = found
        self.update_errors = errors
        self.settings["update_last_check"] = time.time()
        self.save_settings()
        self.update_update_hint()
        if then:
            then()
        if found and ask:
            self.ask_update()

    def ask_update(self):
        items = list(getattr(self, "updates", None) or [])
        if not items:
            return
        # 主程式先更新；外掛要等主程式更新完，才會有相配的版本
        core = [i for i in items if i["kind"] == "core"]
        item = core[0] if core else items[0]
        dlg = UpdateDialog(self.root, item, more=len(items) - 1)
        ok = dlg.result
        del dlg
        gc.collect()
        if ok:
            self.start_update(item)

    def start_update(self, item):
        if not self.check_busy():
            return
        self.busy = True
        self.cancelled = False
        label = f"下載 {item['name']} {item['version']}"
        self.set_job(label, 0)

        def work():
            try:
                path = download_update(
                    item, UPDATES_DIR,
                    lambda pct: self.q.put(("progress", (label, pct))),
                    lambda: self.cancelled)
            except Exception as e:
                self.q.put(("done", (None if self.cancelled else False,
                                     f"{label}{'已取消' if self.cancelled else '失敗'}", str(e))))
                return
            self.q.put(("done", (None, "下載完成，準備安裝…", "")))
            self.q.put(("call", lambda: self.run_installer(item, path)))
        threading.Thread(target=work, daemon=True).start()

    def run_installer(self, item, path):
        """執行安裝檔。主程式：關掉自己讓安裝檔換檔案，裝好會自動重開；外掛：裝好後問要不要重開"""
        args = [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        if item["kind"] == "core":
            here = os.path.normcase(APP_DIR)
            local = os.path.normcase(os.environ.get("LOCALAPPDATA") or "~")
            args.append("/CURRENTUSER" if here.startswith(local) else "/ALLUSERS")
            try:
                subprocess.Popen(args, close_fds=True)
            except OSError as e:
                messagebox.showerror("更新失敗", f"安裝檔打不開：{e}")
                return
            self.status.config(text="正在安裝新版，完成後會自動重新開啟…")
            self.root.after(500, self.on_close)
            return
        self.status.config(text=f"正在安裝 {item['name']} {item['version']}…")

        def work():
            try:
                code = subprocess.run(args).returncode
            except OSError as e:
                code = str(e)
            self.q.put(("call", lambda: self.after_addon_install(item, code)))
        threading.Thread(target=work, daemon=True).start()

    def after_addon_install(self, item, code):
        if code != 0:
            messagebox.showerror("更新失敗", f"{item['name']} 安裝沒有完成（{code}）")
            return
        self.updates = [u for u in self.updates if u is not item]
        self.update_update_hint()
        if messagebox.askyesno("更新完成", f"{item['name']} 已經更新到 {item['version']}。\n"
                                         "要重新開啟 XuanFrame 才會生效，現在重新開啟嗎？"):
            self.restart_app()

    def restart_app(self):
        cmd = [sys.executable] if getattr(sys, "frozen", False) else \
            [sys.executable, os.path.abspath(sys.argv[0])]
        cmd.append("--restart")    # 新的會等這個關掉再開（只開一個視窗）
        try:
            subprocess.Popen(cmd, close_fds=True)
        except OSError:
            return
        self.on_close()

    def update_update_hint(self):
        """有新版時，「設定」按鈕右上角出現小紅點（詳細在 設定 → 環境檢查）"""
        dot = self.update_dot
        if self.update_reminder():
            dot.configure(bg=T["so"])
            dot.place(in_=self.settings_btn, relx=1.0, rely=0.0, x=-int(7 * self.S),
                      y=int(6 * self.S), anchor="ne")
            tk.Misc.tkraise(dot)   # 畫布的 lift 是別的意思，要用這個
        elif dot.winfo_manager():
            dot.place_forget()


    def run_task(self, label, func, out=None):
        """在背景做一件事（不是跑單一外部程式的那種），完成後跳出結果"""
        self.busy = True
        self.cancelled = False
        self.job_out = out
        self.set_job(label)
        self.status.config(text=f"{label}中…")

        def work():
            try:
                msg = func()
                if self.cancelled:
                    self.q.put(("done", (None, f"{label}已取消", "")))
                elif isinstance(msg, tuple):    # ("info", 文字)：不是錯誤，但也不算完成
                    self.q.put(("done", msg + ("",)))
                else:
                    self.q.put(("done", (True, msg, "")))
            except Exception as e:
                self.q.put(("done", (False, f"{label}失敗", str(e))))

        threading.Thread(target=work, daemon=True).start()


class KeysPart:
    """主畫面：快捷鍵"""

    # ================= 快捷鍵 =================
    def bind_keys(self):
        self.actions = {
            "pause": self.toggle_pause,
            "back": lambda: self.seek(-self.seek_step),
            "fwd": lambda: self.seek(self.seek_step),
            "back_big": lambda: self.seek(-self.seek_step * 10),
            "fwd_big": lambda: self.seek(self.seek_step * 10),
            "frame_back": self.frame_back,
            "frame_fwd": self.frame_fwd,
            "vol_up": lambda: self.change_volume(5),
            "vol_down": lambda: self.change_volume(-5),
            "mute": self.toggle_mute,
            "shot": self.screenshot,
            "bookmark": self.add_bookmark,
            "clip_a": self.set_clip_a,
            "clip_b": self.set_clip_b,
            "sub_toggle": self.toggle_subtitle,
            "sub_earlier": lambda: self.shift_sub_delay(-0.1),
            "sub_later": lambda: self.shift_sub_delay(0.1),
            "audio_next": self.next_audio,
            "audio_earlier": lambda: self.shift_audio_delay(-0.1),
            "audio_later": lambda: self.shift_audio_delay(0.1),
            "rotate": lambda: self.rotate_view(90),
            "info": self.show_info,
            "crop": self.crop_toggle,
            "vzoom_in": lambda: self.video_zoom(VZOOM_STEP),
            "vzoom_out": lambda: self.video_zoom(-VZOOM_STEP),
            "vzoom_reset": lambda: self.video_zoom(None),
            "vzoom_in_at": lambda: self.video_zoom(VZOOM_STEP, at_mouse=True),
            "vzoom_out_at": lambda: self.video_zoom(-VZOOM_STEP, at_mouse=True),
            "zoom_in": lambda: self.timeline.zoom(0.5),
            "zoom_out": lambda: self.timeline.zoom(2),
            "zoom_all": self.timeline.zoom_all,
            "fullscreen": self.toggle_fullscreen,
            "exit_fs": self.on_escape,
            "open": self.open_file,
            "close": self.alt_w,
            "prev": lambda: self.pl_step(-1),
            "next": lambda: self.pl_step(1),
            "pl_undo": lambda: self.pl_shown() and self.pl_undo(),
            "pl_redo": lambda: self.pl_shown() and self.pl_redo(),
            "pl_delete": lambda: self.pl_shown() and self.pl_sel and self.pl_remove_selected(),
            "pl_all": lambda: self.pl_shown() and self.pl_select_all(),
            "help": self.open_help,
        }
        self._tk_seqs = []
        self.apply_tk_hotkeys()
        self.add_hotkey_tag(self.root)

    def hotkey_map(self):
        """目前每個動作的快捷鍵（預設 + 自己改過的）"""
        m = {a: list(k) for a, k in HOTKEY_DEFAULTS.items()}
        for a, keys in (self.settings.get("hotkeys") or {}).items():
            if a in m and isinstance(keys, list):
                m[a] = [k for k in keys if isinstance(k, str) and combo_ok(split_combo(k)[1])]
        return m

    def kname(self, action):
        """某個動作的快捷鍵（顯示用），沒設定就是「未設定」"""
        keys = self.hotkey_map().get(action) or []
        return combo_label(keys[0]) if keys else "未設定"

    def apply_hotkeys(self):
        self.apply_tk_hotkeys()
        self.apply_mpv_hotkeys()

    def apply_tk_hotkeys(self):
        for seq in self._tk_seqs:
            self.root.unbind_class("Hotkeys", seq)
        seqs = {}
        hk = self.hotkey_map()
        for i in range(2):       # 先放本來的鍵，再放大寫鎖定時用的（不搶別人的）
            for act, keys in hk.items():
                for k in keys:
                    for seq in combo_tk(k)[i:i + 1]:
                        seqs.setdefault(seq, act)
        # 固定的：Esc 離開全螢幕、數字鍵盤的 + -
        seqs.setdefault("<Key-Escape>", "exit_fs")
        seqs.setdefault("<Key-KP_Add>", "zoom_in")
        seqs.setdefault("<Key-KP_Subtract>", "zoom_out")
        self._tk_seqs = list(seqs)
        for seq, act in seqs.items():
            try:
                if act == "exit_fs":
                    self.root.bind_class("Hotkeys", seq,
                                         lambda e: (self.escape_key(e), "break")[1])
                    continue
                self.root.bind_class("Hotkeys", seq,
                                     lambda e, a=act: (self.do_action(a), "break")[1])
            except tk.TclError:
                pass

    def apply_mpv_hotkeys(self):
        mp = getattr(self, "mpv", None)
        if mp is None:
            return
        for kd in getattr(self, "_mpv_keys", []):
            try:
                mp.unregister_key_binding(kd)
            except Exception:
                pass
        keys = {}
        hk = self.hotkey_map()
        for i in range(2):
            for act, ks in hk.items():
                for k in ks:
                    for kd in combo_mpv(k)[i:i + 1]:
                        keys.setdefault(kd, act)
        for kd, act in (("ESC", "exit_fs"), ("MBTN_LEFT_DBL", "fullscreen")):
            keys.setdefault(kd, act)
        # 滾輪：一般調音量，按住 Ctrl 是對著滑鼠放大 / 縮小影片
        # （播放核心看不到 Ctrl，所以由 ctrl_down() 自己判斷）
        for kd, up in (("WHEEL_UP", True), ("WHEEL_DOWN", False),
                       ("Ctrl+WHEEL_UP", True), ("Ctrl+WHEEL_DOWN", False)):
            keys.setdefault(kd, ("wheel", up))
        self._mpv_keys = []
        for kd, act in keys.items():
            try:
                # mpv 的按鍵事件發生在背景執行緒，放進佇列交給主畫面處理
                if isinstance(act, tuple):
                    self.mpv.on_key_press(kd)(lambda up=act[1]: self.q.put(("action", (
                        ("vzoom_in_at" if up else "vzoom_out_at") if ctrl_down()
                        else ("vol_up" if up else "vol_down")))))
                else:
                    self.mpv.on_key_press(kd)(lambda a=act: self.q.put(("action", a)))
                self._mpv_keys.append(kd)
            except Exception:
                pass
        # 放大後按住左鍵拖曳＝移動畫面（要知道按下和放開）
        try:
            # 按下的位置當場記下來（交給主畫面處理時滑鼠可能已經移動了）
            self.mpv.register_key_binding("MBTN_LEFT", lambda state, *_: self.q.put(
                ("call", (lambda pos=self.prop("mouse_pos"): self.pan_start(pos))
                 if state[:1] == "d" else self.pan_end)))
            self._mpv_keys.append("MBTN_LEFT")
        except Exception:
            pass

    def open_help(self):
        """F1 或「？ 說明」：打開使用說明（已經開著就拉到最前面）"""
        dlg = getattr(self, "help_dlg", None)
        if dlg is not None and dlg.winfo_exists():
            dlg.deiconify()
            dlg.lift()
            dlg.focus_force()
            return
        self.help_dlg = HelpDialog(self)

    def escape_key(self, e=None):
        """Esc（或設定的離開全螢幕鍵）：焦點在額外的視窗就只關那個視窗；
        在主畫面才是原本的作用（離開全螢幕、取消框選）"""
        try:
            top = e.widget.winfo_toplevel() if e is not None else None
        except (AttributeError, tk.TclError):
            top = None
        if top is not None and top is not self.root and self.close_extra(top):
            return
        self.do_action("exit_fs")

    def close_extra(self, top):
        """關掉 top 這個額外視窗；不是可以用 Esc 關的視窗就回傳 False"""
        panel = self.pl_panel
        if panel is not None and top is panel.win:
            panel.hide()
        elif self.fav_win is not None and top is self.fav_win.win:
            self.fav_win.esc_close()
            return True
        elif self.bm_win is not None and top is self.bm_win:
            top.destroy()
        elif isinstance(top, Dialog):      # 影音資訊、畫面調整、擴展畫布…
            top.destroy()
        else:
            return False                   # 全螢幕工具列、框選：照主畫面的作用
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        self.root.after(50, self.update_list_buttons)
        return True

    def do_action(self, action):
        module = ACTION_MODULE.get(action)
        if module and not self.mod(module):
            return  # 這個功能在設定裡關掉了
        self.actions[action]()

    def add_hotkey_tag(self, widget):
        is_text_input = isinstance(widget, (tk.Entry, ttk.Entry)) and \
            not isinstance(widget, ttk.Combobox)
        if not is_text_input and "Hotkeys" not in widget.bindtags():
            widget.bindtags(("Hotkeys",) + widget.bindtags())
        for child in widget.winfo_children():
            if not isinstance(child, (tk.Toplevel, tk.Menu)):
                self.add_hotkey_tag(child)

    def bind_mpv_keys(self):
        # 滑鼠點在影片上時，按鍵會送到 mpv，這裡也接起來
        self.apply_mpv_hotkeys()


class OpenPart:
    """主畫面：影片資訊、開啟檔案、續播、最近開啟"""

    # ================= 影片資訊 =================
    def get_media(self):
        """回傳 {"video": 有沒有畫面, "size": (顯示寬, 顯示高) 或 None, "fps": 每秒幾格}
        音樂檔的封面圖不算畫面；手機直拍的影片會把旋轉算進去"""
        if self.media:
            return self.media
        tracks = self.prop("track_list") or []
        if not tracks:
            return {"video": False, "size": None, "fps": None}  # 還沒載入完，先不記住
        has_video = any(t.get("type") == "video" and not t.get("albumart") for t in tracks)
        size = fps = None
        if has_video:
            vp = self.prop("video_params") or {}
            w, h = vp.get("w"), vp.get("h")
            if w and h:
                if (vp.get("rotate") or 0) % 180 == 90:
                    w, h = h, w
                size = (int(w), int(h))
            fps = self.prop("container_fps") or self.prop("estimated_vf_fps")
        info = {"video": has_video, "size": size, "fps": fps if fps and fps > 0 else None}
        if not has_video or (size and info["fps"]):
            self.media = info  # 資料齊全了才記住
        return info

    def cur_pos(self):
        """目前播放位置。停在最後一格（播到底、或跳到最後）時直接回傳影片長度：
        最後一格畫面從例如 5.125 開始、顯示到 5.167 結束，
        這樣時鐘、時間軸和終點才選得到真正的結尾，不會少最後那一小段"""
        pos = self.prop("time_pos")
        dur = self.prop("duration")
        if dur and pos is not None and self.prop("eof_reached"):
            return dur
        return pos

    def frame_len(self):
        fps = self.get_media()["fps"]
        return 1 / fps if fps else None

    def snap(self, t):
        """對齊到最近的一格畫面，再無條件捨去到毫秒。
        捨去（不是四捨五入）是為了讓時間點落在這一格的開頭之後，
        mpv 和 FFmpeg 才會從這一格開始，而不是跳到下一格"""
        fl = self.frame_len()
        if fl:
            t = round(t / fl) * fl
        dur = self.prop("duration")
        if dur and t >= dur:
            # 選到結尾：無條件進位到毫秒，一點都不少（超出一點點 FFmpeg 不會在意）
            return math.ceil(dur * 1000 - 1e-6) / 1000
        return max(0.0, math.floor(t * 1000 + 1e-6) / 1000)

    def display_name(self):
        """存檔用的名字：用檔名"""
        return os.path.splitext(os.path.basename(self.path))[0]

    def chapter_label(self):
        label = "影片章節"
        return label

    # ================= 開啟檔案 =================

    # ================= 續播、最近開啟 =================
    def load_resume(self):
        data = read_json(RESUME_FILE, {})
        return {k: v for k, v in data.items()
                if isinstance(v, dict) and isinstance(v.get("pos"), (int, float))}

    def save_resume(self):
        try:
            save_json(RESUME_FILE, self.resume)
        except OSError:
            pass

    def clear_resume(self):
        self.resume.clear()
        self.save_resume()

    def remember_pos(self, save=True):
        """記下目前這部看到哪裡（看到最後、或是太短的影片就不記）"""
        if not self.settings.get("resume", True) or not self.path or not self.loaded:
            return
        pos, dur = self.prop("time_pos"), self.prop("duration")
        if not dur or pos is None:
            return
        key = self.key
        old = self.resume.get(key)
        if dur < RESUME_MIN_LEN or pos < 10 or pos > dur - 15 or self.prop("eof_reached"):
            if old is None:
                return
            self.resume.pop(key, None)
        else:
            if old and abs(old.get("pos", 0) - pos) < 1:
                return                  # 沒什麼變，不用存
            self.resume[key] = {"pos": round(pos, 1), "dur": round(dur, 1), "t": int(time.time())}
            if len(self.resume) > RESUME_MAX:
                for k in sorted(self.resume, key=lambda k: self.resume[k].get("t", 0))[
                        :len(self.resume) - RESUME_MAX]:
                    self.resume.pop(k, None)
        if save:
            self.save_resume()

    def apply_resume(self):
        """影片讀好時：上次看到一半的話，從那裡接著播"""
        if self.resume_done:
            return
        self.resume_done = True
        if not self.settings.get("resume", True):
            return
        r = self.resume.get(self.key)
        dur = self.prop("duration")
        if not r or not dur:
            return
        pos = r["pos"]
        # 長度差很多 = 檔案被換掉了（同一個名字的別部影片），不接著播
        if abs((r.get("dur") or dur) - dur) > 2 or not 10 <= pos <= dur - 15:
            return
        self.seek_to(pos)
        self.timeline.set_position(pos)
        self.status.config(text=f"從 {fmt_time(pos)[:8]} 接著播（上次看到這裡；"
                                "設定 → 播放 可以關掉續播）")

    @staticmethod
    def recent_key(path):
        """最近開啟：怎樣算同一部（本機檔案不管大小寫、斜線方向；其他用 media_key）"""
        if is_stream(path):
            return media_key(path)
        return os.path.normcase(os.path.abspath(path))

    def recent_list(self):
        items = self.settings.get("recent")
        out, seen = [], set()
        for r in items if isinstance(items, list) else []:
            if isinstance(r, dict) and isinstance(r.get("path"), str):
                k = self.recent_key(r["path"])
                if k not in seen:        # 重複的只留最新那筆（排在前面的）
                    seen.add(k)
                    out.append(r)
        return out

    def add_recent(self, path, title):
        key = self.recent_key(path)
        items = [r for r in self.recent_list() if self.recent_key(r["path"]) != key]
        items.insert(0, {"path": path, "title": title or os.path.basename(path)})
        self.settings["recent"] = items[:RECENT_MAX]
        self.save_settings()

    def open_menu_items(self):
        """「開啟檔案 ▾」上半部的項目：[(文字, 動作, 快捷鍵)]"""
        items = []
        if self.mod("playlist"):
            items.append(("開啟資料夾…", self.open_folder, ""))
        return items

    def popup_recent(self):
        """「開啟檔案 ▾」：開啟資料夾、最近開啟…"""
        self.recent_menu.destroy()
        self.recent_menu = m = ui_menu(self.root)
        top = self.open_menu_items()
        for label, cmd, key in top:
            m.add_command(label=label, command=cmd, accelerator=key)
        if self.mod("recent"):
            if top:
                m.add_separator()
            m.add_command(label="最近開啟", state="disabled")
            items = self.recent_list()
            if not items:
                m.add_command(label="　 （還沒有開過影片）", state="disabled")
            for r in items:
                p = r["path"]
                title = r.get("title") or os.path.basename(p)
                title = title if len(title) <= 60 else title[:58] + "…"
                missing = not is_stream(p) and not os.path.isfile(p)
                m.add_command(label=("● " if p == self.path else "　 ") + title +
                              ("（找不到檔案）" if missing else ""),
                              command=lambda p=p: self.open_recent(p))
            if items:
                m.add_separator()
                m.add_command(label="清除最近開啟", command=self.clear_recent)
        b = self.recent_btn
        m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)

    def open_recent(self, p):
        if not is_stream(p) and not os.path.isfile(p):
            messagebox.showinfo("找不到檔案", f"這部影片可能被搬走或刪掉了：\n{p}\n\n已從紀錄移除。")
            self.settings["recent"] = [r for r in self.recent_list() if r["path"] != p]
            self.save_settings()
            return
        if p != self.path:
            self.open_file(p)

    def clear_recent(self):
        self.settings["recent"] = []
        self.save_settings()
        self.status.config(text="已清除最近開啟的紀錄")

    def open_file(self, path=None):
        if not path:
            start = self.settings.get("last_open_dir") or None
            paths = filedialog.askopenfilenames(
                title="選擇影片（可以一次選好幾個）", filetypes=VIDEO_TYPES,
                initialdir=start if start and os.path.isdir(start) else None)
            paths = list(self.root.tk.splitlist(paths)) if isinstance(paths, str) else list(paths)
            if not paths:
                return
            self.settings["last_open_dir"] = os.path.dirname(os.path.abspath(paths[0]))
            self.save_settings()
            if len(paths) > 1:
                self.open_many(paths)
                return
            path = paths[0]
        if not path:
            return
        self.remember_pos()       # 先記下上一部看到哪裡
        self.gc_soon()            # 上一部的字幕等等，換片後完整清一次
        self.path = os.path.abspath(path)
        self.key = media_key(self.path)
        found = self.recover_bookmarks()
        self.pl_add([self.path])
        self.media = None
        self.loaded = False
        self.site_marks = []
        self.sub_choice = None
        self.last_sub_id = None
        self.clip_a = self.clip_b = None
        self.timeline.duration = 0
        self.timeline.set_clip(None, None)
        self.timeline.set_marks(self.bookmarks.get(self.key, []), [])
        self.resume_done = False
        self.set_audio_delay(0, quiet=True)     # 換影片：聲音延遲歸零
        self.crop_cancel(quiet=True)            # 框選是上一部的
        self.reset_view(quiet=True)             # 畫面調整也恢復
        self.canvas_refresh()                   # 擴展畫布換成這支的數值（預覽等讀好再套）
        self.pv_cache.clear()                   # 時間軸預覽圖是上一部的
        self.mpv.pause = False
        local = True
        if local:
            self.loading_since = None
            self.mpv["cache"] = "no"
            self.mpv["http-header-fields"] = []
            self.mpv["force-media-title"] = ""
            self.mpv.play(self.path)
            self.set_titles(os.path.basename(self.path))
            self.status.config(text=f"播放中：{self.path}"
                               + (f"（影片搬過位置，找回 {found} 個書籤）" if found else ""))
            self.idle_job()
        self.update_media_controls()
        self.update_video_parts()
        self.refresh_bookmark_window()
        self.update_fav_button()
        self.pl_redraw()

    def close_media(self):
        """Alt+W：關閉目前的影片，畫面回到還沒開影片的樣子（程式不會關）"""
        if not self.path:
            return
        self.remember_pos()
        self.crop_cancel(quiet=True)
        self.gc_soon()
        if self.busy:
            what = "匯出"
            if not messagebox.askyesno("還在處理中", f"{what}還沒完成，關閉影片會中斷它，"
                                                 "沒做完的檔案會被刪掉。\n確定要關閉影片嗎？"):
                return
            self.cancel_job()
        try:
            self.mpv.command("stop")
            self.mpv["cache"] = "no"
        except Exception:
            pass
        self.path = self.key = None
        if self.info_open():
            self.info_dlg.destroy()      # 影片關了，資訊也收起來
        self.loading_since = None
        self.loaded = False
        self.media = None
        self.site_marks = []
        self.sub_choice = None
        self.clip_a = self.clip_b = None
        self.timeline.duration = 0
        self.timeline.pos = 0
        self.timeline.set_clip(None, None)
        self.timeline.set_marks([], [])
        self.timeline.set_ranges([])
        self.clock.configure(text=fmt_time(0))
        self.dur_label.configure(text=f"/ {fmt_time(0)}")
        set_play_icon(self.play_btn, True)
        self.set_titles("")
        self.update_chips()
        self.update_media_controls()
        self.idle_job()
        if self.bm_win is not None and self.bm_win.winfo_exists():
            self.bm_win.destroy()
        self.update_fav_button()
        self.update_video_parts()
        self.pl_redraw()
        self.status.config(text="已關閉影片（按「開啟檔案」或 Ctrl+O 開別的影片）")


class PlayPart:
    """主畫面：播放控制、字幕、音軌"""

    # ================= 播放控制 =================
    def need_file(self):
        if not self.path:
            self.status.config(text="請先開啟影片")
            return False
        return True

    def toggle_pause(self):
        if not self.path:
            return self.open_file()
        if self.crop_mode and not self.crop and self.mpv.pause:
            self.status.config(text="請先在畫面上拉出框選範圍，框好才能播放（或按 ✕ 取消框選）")
            return
        if self.mpv.pause and self.prop("eof_reached"):
            # 播完停在最後一格：再按播放就從頭開始
            self.seek_to(0)
            self.mpv.pause = False
            return
        self.mpv.pause = not self.mpv.pause

    def on_escape(self):
        """Esc：全螢幕就離開全螢幕，框選中就取消框選"""
        if self.fullscreen:
            self.toggle_fullscreen(False)
        elif self.crop_mode:
            self.crop_cancel()

    def seek(self, sec):
        if self.need_file():
            try:
                self.mpv.command("seek", sec, "relative+exact")
            except Exception:
                pass

    def seek_to(self, sec):
        if self.need_file():
            try:
                self.mpv.command("seek", sec, "absolute+exact")
            except Exception:
                pass

    def preview_seek(self, sec):
        """拖曳時間軸時即時顯示畫面（最多每 0.1 秒跳一次，免得電腦太忙）"""
        now = time.time()
        if now - self._last_preview >= 0.1:
            self._last_preview = now
            self.seek_to(sec)

    def frame_back(self):
        if self.need_file():
            self.mpv.command("frame-back-step")

    def frame_fwd(self):
        if self.need_file():
            self.mpv.command("frame-step")

    def on_seek_step(self, event=None):
        name = self.step_box.get()
        self.seek_step = dict(SEEK_STEPS)[name]
        self.settings["seek_step"] = name
        self.update_step_buttons()
        self.status.config(text=f"← → 每次跳 {name}，Shift + ← → 跳 10 倍")
        self.root.focus_set()

    def update_step_buttons(self):
        pass   # ⏪ ⏩ 是固定的小圖示，間隔寫在中間的選單和說明裡

    def on_zoom(self):
        s, L = self.timeline.view()
        if self.timeline.zoomed():
            self.status.config(text=f"時間軸放大 {self.timeline.zoom_factor():.1f} 倍："
                                    f"畫面顯示 {L:.3f} 秒（滾輪縮放、拖曳下方捲動條左右移動）")
        else:
            self.status.config(text="時間軸：顯示整部影片")

    def jump(self):
        t = parse_time(self.jump_entry.get())
        if t is None:
            self.status.config(text="時間格式看不懂。用點隔開，毫秒打滿 3 位數："
                                    "18.30（18 分 30 秒）、12.500（12.5 秒）、1.18.30.125")
            return
        dur = self.prop("duration")
        if dur and t >= dur:
            t = dur                 # 超過影片長度：跳到結尾
        else:
            t = self.snap(t)        # 剛好沒有畫面時，跳到最近的一格
        self.seek_to(t)
        self.status.config(text=f"跳到 {fmt_time(t)}")
        self.root.focus_set()

    def on_speed(self, event=None):
        v = float(self.speed_box.get().rstrip("x"))
        self.mpv.speed = v
        self.status.config(text=f"播放速度 {v}x")
        self.root.focus_set()

    # ----- 音量 -----
    def set_volume(self, v, from_slider=False):
        v = int(round(max(0, min(VOLUME_MAX, v))))
        if not from_slider:
            self.vol.set(v)  # 移動音量條（有些版本會再呼叫一次這裡，重複設定沒關係）
        self.settings["volume"] = v
        if hasattr(self, "mpv"):
            self.mpv.volume = v
        self.update_volume_label()

    def change_volume(self, delta):
        self.set_volume(self.vol.get() + delta)
        self.status.config(text=f"音量 {self.settings['volume']}%")

    def toggle_mute(self):
        self.mpv.mute = not self.mpv.mute
        self.update_volume_label()
        self.status.config(text=f"已靜音（再按一次或按 {self.kname('mute')} 恢復）" if self.mpv.mute else
                           f"取消靜音，音量 {self.settings['volume']}%")

    def update_volume_label(self):
        muted = bool(self.prop("mute"))
        self.vol_label.configure(text="靜音" if muted else f"{self.settings['volume']}%",
                                 text_color=T["danger"] if muted or
                                 self.settings["volume"] > 100 else T["tx"])

    def is_foreground(self):
        """這個程式是不是目前在最前面的視窗（切到別的程式時，全螢幕工具列不要跳出來）"""
        if os.name != "nt":
            return True
        try:
            import ctypes
            fg = ctypes.windll.user32.GetForegroundWindow()
            mine = {int(self.root.wm_frame(), 16)}
            if self.fs_bar is not None:
                mine.add(int(self.fs_bar.win.wm_frame(), 16))
            return fg in mine
        except Exception:
            return True

    def apply_topmost(self):
        """套用「視窗永遠在最上層」。先設成置頂再設回來：
        Windows 離開全螢幕時不會自己取消置頂，這樣才會真的照設定"""
        try:
            self.root.attributes("-topmost", True)
            self.root.attributes("-topmost", bool(self.settings.get("always_on_top")))
        except tk.TclError:
            pass

    def toggle_fullscreen(self, state=None):
        state = (not self.fullscreen) if state is None else state
        if state == self.fullscreen:
            return
        self.fullscreen = state
        self.root.attributes("-fullscreen", self.fullscreen)
        if not self.fullscreen:
            self.apply_topmost()
        if self.fs_bar is not None:
            self.fs_bar.destroy()
            self.fs_bar = None
        if self.fullscreen:
            self.topbar.pack_forget()
            self.controls.pack_forget()
            self.video_wrap.pack_configure(padx=0)
            self.fs_bar = FullscreenBar(self)
            self.status.config(text="全螢幕：滑鼠移到最下面顯示工具列，按 Esc 離開")
        else:
            self.video_wrap.pack_forget()
            self.topbar.pack(side="top", fill="x", padx=16, pady=(10, 6))
            self.controls.pack(side="bottom", fill="x", padx=14, pady=(0, 6))
            self.video_wrap.pack(side="top", fill="both", expand=True, padx=int(14 * self.S))

    # ================= 字幕 =================
    def is_extra_track(self, t):
        """外掛另外加上去的字幕軌（不算在一般字幕裡）"""
        return False


    def sub_entries(self):
        """所有可以選的字幕：影片裡的、載入的字幕檔"""
        entries, loaded_urls = [], set()
        for t in self.prop("track_list") or []:
            if t.get("type") != "sub" or self.is_extra_track(t):
                continue
            ext = str(t.get("external-filename") or "")
            if ext:
                loaded_urls.add(ext)
            lang, title = t.get("lang") or "", t.get("title") or ""
            source = ("外掛：" + os.path.basename(ext)) if t.get("external") else "內嵌"
            name = title or lang_group(lang, title) or lang or f"字幕 {t.get('id')}"
            entries.append({"kind": "track", "id": t.get("id"), "lang": lang, "title": title,
                            "url": ext if is_stream(ext) else None, "auto": False,
                            "label": f"{name}（{source}）"})
        return entries

    def current_sub_id(self):
        sid = self.prop("sid")
        # 注意：mpv 用 False 表示「沒有字幕」，而 Python 的 False 也算是數字，要排除
        ok = isinstance(sid, int) and not isinstance(sid, bool)
        return sid if ok else None

    def popup_sub_menu(self):
        if self.sub_menu is not None:
            self.sub_menu.close()

        def show():
            self.sub_menu = PopupList(self.root, self.sub_btn, self.sub_menu_items, self.S)
        # 等按鈕做完（它最後會把焦點還給主視窗）再打開，選單才拿得到鍵盤（Esc、上下鍵）
        self.root.after(20, show)

    def sub_menu_items(self):
        """「選擇字幕」選單的每一列（載入的字幕檔可以按右鍵移除）"""
        if not self.path:
            return [{"text": "（請先開啟影片）"}]
        cur = self.current_sub_id()
        rows = [{"text": ("● " if cur is None else "　 ") + "關閉字幕", "cmd": self.set_sub_off}]
        entries = self.sub_entries()
        files = {t.get("id"): f for t, f in self.file_sub_tracks()}
        if entries:
            rows.append(None)
        for e in entries:
            on = e["kind"] == "track" and e["id"] == cur
            row = {"text": ("● " if on else "　 ") + e["label"],
                   "cmd": lambda e=e: self.select_sub(e)}
            f = files.get(e["id"]) if e["kind"] == "track" else None
            if f:
                row["remove"] = lambda f=f: self.remove_sub_file(f)
            rows.append(row)
        if not entries:
            rows.append({"text": "（這部影片沒有字幕）"})
        rows += [None, {"text": "載入字幕檔…（也可以直接拖進畫面）", "cmd": self.load_sub_file},
                 {"text": "匯出字幕…", "cmd": self.export_subtitles}]
        delay = self.prop("sub_delay") or 0
        rows.append({"text": f"字幕時間：{delay:+.1f} 秒（Z 提早 / X 延後）"})
        if files:
            rows.append({"text": "載入的字幕按右鍵可以移除"})
        return rows

    def select_sub(self, e, quiet=False):
        if e["kind"] == "track":
            self.mpv.sid = e["id"]
        else:
            try:
                target = e["url"]
                self.mpv.command("sub-add", target, "select", e["title"], e["lang"])
            except Exception:
                self.status.config(text="字幕載入失敗")
                return
        self.sub_choice = (e["lang"], e["url"])
        if not quiet:
            self.status.config(text=f"字幕：{e['label']}")
            if e["kind"] == "track":
                self.set_sub_pick(e["id"])

    def set_sub_off(self, remember=True):
        cur = self.current_sub_id()
        if cur is not None:
            self.last_sub_id = cur
        try:
            self.mpv.sid = "no"
        except Exception:
            pass
        if remember:
            self.sub_choice = "off"
            self.status.config(text=f"字幕：關閉（按 {self.kname('sub_toggle')} 可以再打開）")

    def auto_select_sub(self):
        """開影片時：照「優先語言」自動挑字幕；換畫質時：還原剛才選的字幕"""
        if self.sub_choice == "off":
            self.set_sub_off(remember=False)
            return
        entries = self.sub_entries()
        if isinstance(self.sub_choice, tuple):
            lang, url = self.sub_choice
            for e in entries:
                if (url and e["url"] == url) or (not url and e["lang"] == lang):
                    self.select_sub(e, quiet=True)
                    return
        for name in self.settings["sub_langs"]:
            matches = [e for e in entries if lang_group(e["lang"], e["title"]) == name]
            if matches:
                matches.sort(key=lambda e: (e["auto"], e["kind"] != "track"))
                self.select_sub(matches[0], quiet=True)
                self.sub_choice = None
                return
        # 本機影片沒有符合的語言：維持 mpv 自己的選擇（例如同檔名的字幕檔）

    def toggle_subtitle(self):
        if not self.need_file():
            return
        if self.current_sub_id() is not None:
            self.set_sub_off()
            return
        ids = [t.get("id") for t in self.prop("track_list") or []
               if t.get("type") == "sub" and not self.is_extra_track(t)]
        if self.last_sub_id in ids:
            self.mpv.sid = self.last_sub_id
            self.sub_choice = None
            self.status.config(text="字幕：開")
            return
        self.sub_choice = None
        self.auto_select_sub()
        if self.current_sub_id() is None:
            entries = self.sub_entries()
            if entries:
                self.select_sub(entries[0])
            else:
                self.status.config(text="這部影片沒有字幕（可以從「字幕」選單載入字幕檔）")

    def shift_sub_delay(self, d):
        if not self.need_file():
            return
        v = round((self.prop("sub_delay") or 0) + d, 1)
        self.mpv.sub_delay = v
        hint = "字幕延後" if v > 0 else "字幕提早" if v < 0 else "沒有調整"
        self.status.config(text=f"字幕時間 {v:+.1f} 秒（{hint}）")

    # ================= 音軌、聲音延遲 =================
    def audio_tracks(self):
        return [t for t in self.prop("track_list") or [] if t.get("type") == "audio"]

    def audio_label(self, t, i):
        lang, title = t.get("lang") or "", t.get("title") or ""
        name = title or lang_group(lang, title) or lang or f"音軌 {i}"
        info = [str(t.get("codec") or "").upper()]
        ch = t.get("demux-channel-count") or t.get("audio-channels")
        if ch:
            info.append({1: "單聲道", 2: "立體聲", 6: "5.1", 8: "7.1"}.get(ch, f"{ch} 聲道"))
        info = "、".join(x for x in info if x)
        return f"{name}（{info}）" if info else name

    def current_audio_id(self):
        aid = self.prop("aid")
        return aid if isinstance(aid, int) and not isinstance(aid, bool) else None

    def popup_audio_menu(self):
        self.audio_menu.destroy()
        self.audio_menu = m = ui_menu(self.root)    # 每次重建，顏色才會跟著主題
        tracks = self.audio_tracks() if self.path else []
        if not self.path:
            m.add_command(label="（請先開啟影片）", state="disabled")
        elif not tracks:
            m.add_command(label="（這部影片沒有聲音）", state="disabled")
        else:
            cur = self.current_audio_id()
            for i, t in enumerate(tracks, 1):
                m.add_command(label=("● " if t.get("id") == cur else "　 ") + self.audio_label(t, i),
                              command=lambda t=t, i=i: self.select_audio(t, i))
            if len(tracks) == 1:
                m.add_command(label="（這部影片只有一條聲音）", state="disabled")
        b = self.audio_btn
        m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)

    def select_audio(self, t, i):
        try:
            self.mpv.aid = t.get("id")
        except Exception:
            return
        self.status.config(text=f"音軌：{self.audio_label(t, i)}")

    def next_audio(self):
        if not self.need_file():
            return
        tracks = self.audio_tracks()
        if len(tracks) < 2:
            self.status.config(text="這部影片只有一條聲音" if tracks else "這部影片沒有聲音")
            return
        ids = [t.get("id") for t in tracks]
        cur = self.current_audio_id()
        i = (ids.index(cur) + 1) % len(ids) if cur in ids else 0
        self.select_audio(tracks[i], i + 1)

    def audio_map(self):
        """只取聲音匯出時：用目前選的音軌（FFmpeg 的編號）"""
        cur = self.current_audio_id()
        for t in self.audio_tracks():
            if t.get("id") == cur and isinstance(t.get("ff-index"), int) and not t.get("external"):
                return ["-map", f"0:{t['ff-index']}"]
        return ["-map", "0:a:0?"]

    def set_audio_delay(self, v, quiet=False):
        v = round(max(-60.0, min(60.0, v)), 1)
        try:
            self.mpv.audio_delay = v
        except Exception:
            return
        self.delay_label.configure(text=f"{v:+.1f} 秒" if v else "0.0 秒")
        if not quiet:
            hint = "聲音延後" if v > 0 else "聲音提早" if v < 0 else "沒有調整"
            self.status.config(text=f"聲音延遲 {v:+.1f} 秒（{hint}）")

    def shift_audio_delay(self, d):
        if not self.need_file():
            return
        self.set_audio_delay((self.prop("audio_delay") or 0) + d)

    def load_sub_file(self):
        if not self.need_file():
            return
        start = self.settings.get("last_sub_dir") or os.path.dirname(self.path)
        f = filedialog.askopenfilename(
            title="選擇字幕檔", filetypes=SUB_TYPES,
            initialdir=start if start and os.path.isdir(start) else None)
        self.root.focus_set()
        if not f:
            return
        self.settings["last_sub_dir"] = os.path.dirname(os.path.abspath(f))
        self.save_settings()
        self.add_sub_files([f])

    def add_sub_files(self, files, note=""):
        """載入字幕檔並記住；好幾個就全部載入，顯示最後一個"""
        done, bad = [], 0
        for f in files:
            f = os.path.abspath(f)
            # 已經載入過的先拿掉再放，清單裡才不會出現兩條一樣的
            try:
                self.drop_sub_tracks([f])
                self.mpv.command("sub-add", f, "select")
            except Exception:
                bad += 1
                continue
            self.sub_choice = None
            self.remember_sub(f)
            done.append(os.path.basename(f))
        if not done:
            self.status.config(text="字幕檔讀不了，請確認格式" + note)
            return
        text = f"已載入字幕：{done[-1]}" if len(done) == 1 else \
            f"已載入 {len(done)} 個字幕，顯示：{done[-1]}"
        if bad:
            text += f"（{bad} 個讀不了）"
        elif self.local_video():
            text += "（下次開這部影片會自動載入）"
        self.status.config(text=text + note)

    def drop_subs(self, files, note=""):
        """拖進來的字幕檔：放到目前這部影片；影片還在開就等它開好"""
        if not self.mod("subtitle"):
            self.status.config(text="字幕功能關掉了（設定 → 功能與卡片 可以打開）" + note)
        elif not self.path:
            self.status.config(text="請先開啟影片，再把字幕檔拖進來")
        elif self.loaded:
            self.add_sub_files(files, note)
        else:
            self.pending_subs = (self.key, files)

    def load_pending_subs(self):
        """影片開好了：載入剛才一起拖進來的字幕"""
        key, files = self.pending_subs or (None, None)
        self.pending_subs = None
        if files and key == self.key:
            self.add_sub_files(files)

    # ================= 字幕記憶：載入過的字幕檔、影片旁邊的字幕檔 =================
    def load_sub_memory(self):
        data = read_json(SUBS_FILE, {})
        return {k: v for k, v in data.items()
                if isinstance(v, dict) and isinstance(v.get("files"), list)}

    def save_sub_memory(self):
        try:
            save_json(SUBS_FILE, self.sub_memory)
        except OSError:
            pass

    def local_video(self):
        return bool(self.path) and not is_stream(self.path)

    def remember_sub(self, path, pick=True):
        """記住這部影片載入過的字幕檔（下次開自動載入）；pick = 也記成「要顯示這條」"""
        if not self.local_video():
            return
        rec = self.sub_memory.get(self.key) or {}
        same = os.path.normcase(path)
        files = [f for f in rec.get("files", []) if isinstance(f, str)
                 and os.path.normcase(f) != same] + [path]
        self.sub_memory[self.key] = {"files": files[-10:],
                                     "pick": path if pick else rec.get("pick"),
                                     "off": [f for f in self.removed_subs()   # 又載入了：不再略過
                                             if os.path.normcase(f) != same],
                                     "t": int(time.time())}
        self.trim_sub_memory()
        self.save_sub_memory()

    def trim_sub_memory(self):
        if len(self.sub_memory) > SUBS_MAX:
            for k in sorted(self.sub_memory, key=lambda k: self.sub_memory[k].get("t", 0))[
                    :len(self.sub_memory) - SUBS_MAX]:
                self.sub_memory.pop(k, None)

    def removed_subs(self):
        """這部影片移除過的字幕檔（影片旁邊的也不要再自動載入）"""
        off = (self.sub_memory.get(self.key) or {}).get("off")
        return [f for f in off if isinstance(f, str)] if isinstance(off, list) else []

    def file_sub_tracks(self):
        """可以移除的字幕 [(軌道, 檔案)]：自己載入的、影片旁邊的字幕檔（影片裡面的不算）"""
        out = []
        for t in self.prop("track_list") or []:
            ext = str(t.get("external-filename") or "")
            if t.get("type") != "sub" or not t.get("external") or not ext \
                    or is_stream(ext) or self.is_extra_track(t):
                continue
            out.append((t, os.path.abspath(ext)))
        return out

    def drop_sub_tracks(self, paths):
        """從播放器拿掉這些字幕檔的軌道（同一個檔載入兩次就兩條都拿掉）"""
        keys = {os.path.normcase(os.path.abspath(f)) for f in paths}
        for t in list(self.prop("track_list") or []):
            ext = str(t.get("external-filename") or "")
            if t.get("type") != "sub" or not t.get("external") or not ext or is_stream(ext) \
                    or os.path.normcase(os.path.abspath(ext)) not in keys:
                continue
            self.mpv.command("sub-remove", t.get("id"))
            # 之後載入的字幕可能用到同一個編號：清掉舊編號的紀錄
            self.sub_cue_cache.pop((self.key, f"t{t.get('id')}"), None)
            if self.last_sub_id == t.get("id"):
                self.last_sub_id = None

    def remove_sub_file(self, path):
        """移除載入的字幕：只從程式裡拿掉、以後不自動載入，不會刪掉硬碟上的檔案"""
        try:
            self.drop_sub_tracks([path])
        except Exception:
            self.status.config(text="字幕移除失敗")
            return
        self.sub_choice = None
        if self.local_video():
            same = os.path.normcase(path)
            rec = self.sub_memory.get(self.key) or {}
            pick = rec.get("pick")
            if isinstance(pick, str) and os.path.normcase(pick) == same:
                pick = None
            self.sub_memory[self.key] = {
                "files": [f for f in rec.get("files", []) if isinstance(f, str)
                          and os.path.normcase(f) != same],
                "pick": pick,
                "off": [f for f in self.removed_subs() if os.path.normcase(f) != same] + [path],
                "t": int(time.time())}
            self.trim_sub_memory()
            self.save_sub_memory()
        if self.sub_win is not None and self.sub_win.alive():
            self.sub_win.refresh(force=True)
        self.status.config(text=f"已移除字幕：{os.path.basename(path)}（檔案還在，要用可以再載入）")

    def set_sub_pick(self, sid):
        """從選單換字幕：字幕檔就記住，換成影片裡的字幕就不再指定字幕檔"""
        if not self.local_video():
            return
        t = next((t for t in self.prop("track_list") or [] if t.get("id") == sid
                  and t.get("type") == "sub"), None)
        ext = str((t or {}).get("external-filename") or "")
        if t and t.get("external") and ext and not is_stream(ext):
            self.remember_sub(os.path.abspath(ext))
        elif (self.sub_memory.get(self.key) or {}).get("pick"):
            self.sub_memory[self.key]["pick"] = None
            self.save_sub_memory()

    def bound_sub_files(self):
        """這部影片要自動載入的字幕檔：記住的 + 影片旁邊檔名是「影片名.xxx.srt」的"""
        rec = self.sub_memory.get(self.key) or {}
        out = [f for f in rec.get("files", []) if isinstance(f, str) and os.path.isfile(f)]
        folder = os.path.dirname(self.path)
        base = os.path.splitext(os.path.basename(self.path))[0].lower()
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        for n in names:
            low = n.lower()
            stem, ext = os.path.splitext(low)
            if ext not in AUTO_SUB_EXTS or not (stem == base or stem.startswith(base + ".")):
                continue
            out.append(os.path.join(folder, n))
        off = {os.path.normcase(os.path.abspath(f)) for f in self.removed_subs()}
        return [f for f in out if os.path.normcase(os.path.abspath(f)) not in off]

    def sub_track_files(self):
        """已經載入的字幕檔：{正規化的路徑: 軌道}"""
        out = {}
        for t in self.prop("track_list") or []:
            ext = str(t.get("external-filename") or "")
            if t.get("type") == "sub" and t.get("external") and ext and not is_stream(ext):
                out[os.path.normcase(os.path.abspath(ext))] = t
        return out

    def load_bound_subs(self):
        """開本機影片時：載入記住的字幕檔、影片旁邊的字幕檔（已經載入的不重複）"""
        if not self.local_video():
            return
        off = self.removed_subs()
        if off:      # 播放器自己載入了移除過的字幕（跟影片同檔名）：拿掉
            try:
                self.drop_sub_tracks(off)
            except Exception:
                pass
        have = set(self.sub_track_files())
        for f in self.bound_sub_files():
            k = os.path.normcase(os.path.abspath(f))
            if k in have:
                continue
            have.add(k)
            try:
                self.mpv.command("sub-add", f, "auto")
            except Exception:
                pass

    def pick_bound_sub(self):
        """上次選的字幕檔優先顯示；都沒有字幕在顯示時，用影片旁邊 / 記住的字幕檔"""
        if not self.local_video() or self.sub_choice == "off":
            return
        tracks = self.sub_track_files()
        pick = (self.sub_memory.get(self.key) or {}).get("pick")
        t = tracks.get(os.path.normcase(os.path.abspath(pick))) if isinstance(pick, str) else None
        if t is None and self.current_sub_id() is None:
            for f in self.bound_sub_files():
                t = tracks.get(os.path.normcase(os.path.abspath(f)))
                if t is not None and not self.is_extra_track(t):
                    break
                t = None
        if t is not None and not self.is_extra_track(t):
            try:
                self.mpv.sid = t["id"]
            except Exception:
                pass


    def on_sub_switch(self):
        want = bool(self.sub_switch.get())
        if want != (self.current_sub_id() is not None):
            self.toggle_subtitle()
        self.sync_sub_switch()
        self.root.focus_set()

    def sync_sub_switch(self):
        """字幕開關跟著實際狀態（按 C 鍵、從選單選字幕時也會變）"""
        on = self.current_sub_id() is not None
        if bool(self.sub_switch.get()) != on:
            self.sub_switch.select() if on else self.sub_switch.deselect()

    def toggle_shot_format(self):
        fmt = "jpg" if self.settings["screenshot_format"] == "png" else "png"
        self.settings["screenshot_format"] = fmt
        self.save_settings()
        self.shot_chip.configure(text=fmt.upper())
        self.status.config(text="截圖格式：" + ("JPG（檔案較小）" if fmt == "jpg"
                                              else "PNG（不失真）"))


class ViewPart:
    """主畫面：畫面調整、影音資訊、時間軸預覽、框選範圍"""

    # ================= 畫面調整（亮度、對比、飽和度、旋轉、翻轉） =================
    def view_active(self):
        return self.view != VIEW_DEFAULT

    def view_text(self):
        """目前的調整（一行字），例如「右轉 90°、亮度 +20」"""
        v, parts = self.view, []
        if v["rot"]:
            parts.append(f"右轉 {v['rot']}°")
        if v["hflip"]:
            parts.append("左右翻轉")
        if v["vflip"]:
            parts.append("上下翻轉")
        parts += [f"{name} {v[k]:+d}" for k, name in VIEW_COLORS if v[k]]
        return "、".join(parts)

    def apply_view(self):
        """把調整套到播放畫面上（截圖也會照這個樣子）"""
        v = self.view
        try:
            self.mpv["video-rotate"] = v["rot"]
            for k, _ in VIEW_COLORS:
                self.mpv[k] = int(v[k])
            # 翻轉用 FFmpeg 的濾鏡：顯示卡解出來的畫面不能直接套（會被 mpv 自動停用），
            # 要翻轉時改成「解碼後複製回來」的模式；不翻轉就換回顯示卡直接解，比較省電
            flips = ",".join(f for f, on in (("hflip", v["hflip"]), ("vflip", v["vflip"])) if on)
            vf = ",".join(f for f in (flips, self.canvas_vf()) if f)
            if vf != self._vf_now:
                if vf:
                    self.mpv["hwdec"] = "auto-copy-safe"
                    self.mpv.command("vf", "set", "")
                    self.mpv.command("vf", "set", vf)
                else:
                    self.mpv.command("vf", "set", "")
                    self.mpv["hwdec"] = "auto-safe"
                self._vf_now = vf
        except Exception:
            pass
        self.media = None              # 轉了 90° 長寬會對調，重新讀
        # 框的位置是照轉之前的畫面算的，轉了方向就對不上了：取消框選
        cut = self.crop_mode and v["rot"] != self.crop_rot
        if cut:
            self.crop_cancel(quiet=True)
        active = self.view_active()
        if getattr(self.view_btn, "_lit", None) != active:
            self.view_btn._lit = active
            styled(self.view_btn, "btn_primary" if active else "btn")
        if self.view_dlg is not None and self.view_dlg.winfo_exists():
            self.view_dlg.refresh()
        return cut

    def set_view(self, quiet=False, **kw):
        self.view.update(kw)
        self.view["rot"] %= 360
        cut = self.apply_view()
        if not quiet:
            self.status.config(text=f"畫面調整：{self.view_text() or '沒有調整'}"
                                    + ("（轉了方向，框選已取消）" if cut else ""))

    def reset_view(self, quiet=False):
        cut = False
        if self.view_active() or not quiet:
            self.view = dict(VIEW_DEFAULT)
            cut = self.apply_view()
        if not quiet:
            self.status.config(text="畫面調整：全部恢復" + ("（轉了方向，框選已取消）" if cut else ""))

    def rotate_view(self, d):
        if not self.need_file():
            return
        self.set_view(rot=self.view["rot"] + d)

    def open_view_dialog(self):
        if self.view_dlg is not None and self.view_dlg.winfo_exists():
            self.view_dlg.lift()
            return
        self.view_dlg = ViewDialog(self)

    def view_filters(self):
        """匯出時要加的 FFmpeg 濾鏡（照播放畫面的順序：先翻轉、再旋轉、最後調顏色）"""
        v, out = self.view, []
        if v["hflip"]:
            out.append("hflip")
        if v["vflip"]:
            out.append("vflip")
        out += {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}.get(v["rot"], [])
        if any(v[k] for k, _ in VIEW_COLORS):
            out.append(f"eq=brightness={v['brightness'] / 100:.3f}:"
                       f"contrast={1 + v['contrast'] / 100:.3f}:"
                       f"saturation={1 + v['saturation'] / 100:.3f}")
        return out

    def export_pre_vf(self, opt):
        """匯出時要加在最前面的濾鏡（勾了「套用畫面調整」或「框選範圍」、而且會重新壓縮時才加）。
        順序跟播放畫面一樣：翻轉 → 旋轉 → 框選（框是照轉好的畫面框的）→ 顏色"""
        if opt["mode"] == "fast" or opt["ext"] in AUDIO_EXTS:
            return []
        ex = opt.get("extras") or {}
        view = ex.get("view")
        box = self.crop_int() if ex.get("crop") else None
        filters = self.view_filters()
        out = []
        if view or box:
            out += [f for f in filters if not f.startswith("eq=")]
        if box:
            out.append(f"crop={box[2]}:{box[3]}:{box[0]}:{box[1]}")
        if view:
            out += [f for f in filters if f.startswith("eq=")]
        return out

    def export_size(self, media, opt=None):
        """匯出後的畫面大小（opt=None：照目前畫面上的樣子，給匯出視窗用）。
        mpv 回報的大小已經算進「右轉 90°」，沒套用的話要轉回來"""
        size = media["size"] if media["video"] else None
        if not size:
            return None
        ex = (opt.get("extras") or {}) if opt else {"view": True, "crop": True}
        applied = opt is None or bool(self.export_pre_vf(opt))
        box = self.crop_int()
        if applied and ex.get("crop") and box:
            return box[2], box[3]
        if not (applied and (ex.get("view") or (ex.get("crop") and box))) and \
                self.view["rot"] in (90, 270):
            size = (size[1], size[0])
        return size

    # ================= 影音資訊 =================
    def info_open(self):
        return bool(self.info_dlg is not None and self.info_dlg.winfo_exists())

    def show_info(self):
        """按鈕 / 快捷鍵是開關：開著就關掉，關著就打開"""
        if self.info_open():
            self.info_dlg.destroy()
            return
        if not self.need_file():
            return
        self.info_dlg = dlg = InfoDialog(self)
        # 不管是按鈕、快捷鍵、「關閉」還是右上角 X 關掉，按鈕顏色都跟著恢復
        dlg.bind("<Destroy>", lambda e: e.widget is dlg and self.root.after_idle(self.info_btn_color),
                 add="+")
        self.info_btn_color()

    def info_btn_color(self):
        lit = self.info_open()
        if getattr(self, "info_btn", None) is None:
            return
        if getattr(self.info_btn, "_lit", None) != lit:
            self.info_btn._lit = lit
            styled(self.info_btn, "btn_primary" if lit else "btn")

    def refresh_info(self):
        """換了影片：開著的影音資訊換成新影片的內容"""
        if self.info_open():
            self.info_dlg.destroy()
            self.info_dlg = None
            self.show_info()

    def info_rows(self):
        """影音資訊：[(分類, [(名稱, 內容)])]"""
        p = self.prop

        def num(v, unit="", digits=0):
            return f"{v:,.{digits}f}{unit}" if isinstance(v, (int, float)) and v else None

        def size_text(n):
            if not n:
                return None
            for u in ("B", "KB", "MB", "GB"):
                if n < 1024 or u == "GB":
                    return f"{n:,.1f} {u}" if u != "B" else f"{n} B"
                n /= 1024

        rows = []
        local = not is_stream(self.path)
        size = os.path.getsize(self.path) if local and os.path.isfile(self.path) else p("file_size")
        dur = p("duration")
        br = size * 8 / dur / 1000 if size and dur else None
        rows.append(("檔案", [("名稱", os.path.basename(self.path) if local else self.display_name()),
                            ("位置", os.path.dirname(self.path) if local else self.path),
                            ("大小", size_text(size)),
                            ("長度", fmt_time(dur) if dur else None),
                            ("格式", str(p("file_format") or "").upper() or None),
                            ("整體位元率", num(br, " kbps"))]))
        tracks = p("track_list") or []
        vp = p("video_params") or {}
        for t in tracks:
            if t.get("type") != "video" or t.get("albumart"):
                continue
            w, h = t.get("demux-w") or vp.get("w"), t.get("demux-h") or vp.get("h")
            fps = t.get("demux-fps") or p("container_fps")
            items = [("編碼", str(t.get("codec") or "").upper() or None),
                     ("解析度", f"{w} × {h}" if w and h else None),
                     ("每秒格數", f"{fps:.3f}".rstrip("0").rstrip(".") + " fps"
                      if isinstance(fps, (int, float)) and fps else None),
                     ("色彩", " / ".join(str(x) for x in (vp.get("hw-pixelformat")
                                                         or vp.get("pixelformat"),
                                                         vp.get("colormatrix"))
                                       if x) or None),
                     ("HDR", "是（" + str(vp.get("gamma")) + "）"
                      if str(vp.get("gamma")) in ("pq", "hlg") else "否"),
                     # mpv 回報的旋轉包含「畫面調整」轉的，扣掉才是檔案本身的
                     ("檔案旋轉資訊", f"{file_rot}°（手機直拍常見）" if (
                         file_rot := ((vp.get("rotate") or 0) - self.view["rot"]) % 360)
                      else None),
                     ("解碼方式", "顯示卡" if p("hwdec_current") not in (None, "", "no")
                      else "處理器")]
            rows.append(("畫面" + (f"（{t.get('title')}）" if t.get("title") else ""), items))
        for i, t in enumerate([t for t in tracks if t.get("type") == "audio"], 1):
            ch = t.get("demux-channel-count")
            rows.append((f"聲音 {i}" + ("（播放中）" if t.get("selected") else ""),
                         [("語言 / 名稱", self.audio_label(t, i).split("（")[0]),
                          ("編碼", str(t.get("codec") or "").upper() or None),
                          ("取樣率", num(t.get("demux-samplerate"), " Hz")),
                          ("聲道", {1: "單聲道", 2: "立體聲", 6: "5.1", 8: "7.1"}.get(
                              ch, f"{ch} 聲道") if ch else None),
                          ("位元率", num((t.get("demux-bitrate") or 0) / 1000, " kbps"))]))
        subs = [t for t in tracks if t.get("type") == "sub" and not self.is_extra_track(t)]
        if subs:
            rows.append(("字幕", [(f"字幕 {i}", " ".join(
                x for x in (t.get("title") or "", t.get("lang") or "",
                            "（外掛字幕檔）" if t.get("external") else "",
                            str(t.get("codec") or "").upper()) if x))
                for i, t in enumerate(subs, 1)]))
        chapters = p("chapters")
        if chapters:
            rows.append(("其他", [("章節", f"{chapters} 個")]))
        return [(title, [(k, v) for k, v in items if v]) for title, items in rows]

    # ================= 時間軸預覽 =================
    def preview_ok(self):
        return (self.settings.get("timeline_preview", True) and self.path and self.loaded
                and not is_stream(self.path) and self.get_media()["video"]
                and find_ffmpeg() is not None)

    def preview_hover(self, x_root, y_top, t):
        """滑鼠在時間軸上：顯示那個時間的小圖（還沒做好的先顯示時間，做好再換上）"""
        if not self.preview_ok():
            return False
        dur = self.prop("duration") or 0
        step = max(1.0, dur / 300)          # 最多 300 個位置，相近的時間共用同一張
        q = min(round(t / step) * step, max(0.0, dur - 0.5))
        if self.pv_tip is None:
            self.pv_tip = PreviewTip(self)
        self.pv_tip.show(x_root, y_top, t, self.pv_cache.get(q), q)
        if q not in self.pv_cache:
            filt = ",".join(f for f in self.view_filters() if not f.startswith("eq="))
            self.pv_want = (self.key, self.path, q, filt)
            self.pv_event.set()
        return True

    def preview_hide(self):
        if self.pv_tip is not None:
            self.pv_tip.hide()

    def preview_worker(self):
        """（背景）用 FFmpeg 抓一張小圖。只做最新的要求，滑鼠移走了就不做舊的"""
        while True:
            self.pv_event.wait()
            self.pv_event.clear()
            want = self.pv_want
            ff = find_ffmpeg()
            if not want or not ff:
                continue
            key, path, t, filt = want
            w = int(PREVIEW_W * self.S) // 2 * 2
            vf = (filt + "," if filt else "") + f"scale={w}:-2"
            try:
                r = subprocess.run([ff, "-v", "error", "-ss", f"{t:.3f}", "-i", path,
                                    "-frames:v", "1", "-an", "-sn", "-vf", vf,
                                    "-f", "image2pipe", "-vcodec", "ppm", "-"],
                                   capture_output=True, timeout=15, creationflags=NO_WINDOW)
                data = r.stdout
            except Exception:
                data = b""
            self.q.put(("call", lambda k=key, t=t, d=data: self.preview_done(k, t, d)))

    def preview_done(self, key, t, data):
        if key != self.key or not data:
            return
        try:
            img = tk.PhotoImage(data=data, format="ppm")
        except tk.TclError:
            return
        if len(self.pv_cache) >= PREVIEW_CACHE:
            self.pv_cache.pop(next(iter(self.pv_cache)))
        self.pv_cache[t] = img
        if self.pv_tip is not None and self.pv_tip.shown and self.pv_tip.t == t:
            self.pv_tip.set_image(img)

    # ================= 框選範圍 =================
    # 框是畫在影片上（mpv 的 OSD，不會出現在截圖、匯出裡）：框外變暗、框內原色。
    # 滑鼠按下 / 放開由 mpv 告訴我們，位置用 mouse-pos。框的座標用「影片的像素」記
    # （算進了「畫面調整」的旋轉），所以視窗大小改了、全螢幕都不會跑掉
    # ================= 影片放大 / 縮小（通用：局部放大某個區塊、或縮小播放） =================
    # mpv 的 video-zoom（2 的次方）＋ video-pan-x/y（移動量 = 縮放後影片寬 / 高的幾分之幾）
    # 字幕不跟著縮放：一直留在原本的位置、原本的大小
    def zoom_geom(self):
        """目前影片畫在視窗哪裡：(視窗寬, 高, 影片中心 x, y, 影片寬, 高, 沒移動時的中心 x, y, 可用的高)
        自己算（播放核心回報的位置在連續滾動時會慢一步）"""
        d = self.prop("osd_dimensions") or {}
        vp = self.prop("video_out_params") or {}
        W, H = d.get("w"), d.get("h")
        dw, dh = vp.get("dw") or vp.get("w"), vp.get("dh") or vp.get("h")
        if not W or not H or not dw or not dh:
            return None
        ah = H * (1 - int(self.settings.get("video_margin") or 0) / 100)
        fit = min(W / dw, ah / dh)                      # 原本大小時塞進畫面的比例
        k = 2 ** (self.prop("video_zoom") or 0.0)
        vw, vh = dw * fit * k, dh * fit * k
        px, py = self.prop("video_pan_x") or 0.0, self.prop("video_pan_y") or 0.0
        bx, by = W / 2, ah / 2
        return W, H, bx + px * vw, by + py * vh, vw, vh, bx, by, ah

    @staticmethod
    def pan_clamp(pan, size, area):
        """不讓影片移出畫面：影片比畫面小就置中，比畫面大就最多移到邊緣貼齊"""
        if size <= area + 1:
            return 0.0
        lim = (size - area) / 2 / size
        return max(-lim, min(lim, pan))

    def video_wheel(self, e):
        # 滾得快時好幾格會併成一個事件（delta = 120 的倍數）
        n = max(1, round(abs(e.delta) / 120)) * (1 if e.delta > 0 else -1)
        if e.state & 0x4 or ctrl_down():
            self.video_zoom(VZOOM_STEP * n, at_mouse=True, pos=(e.x, e.y))
        else:
            self.change_volume(5 * n)
        return "break"

    def video_zoom(self, d, at_mouse=False, pos=None):
        """放大 / 縮小影片（d = None 回到原本大小）；at_mouse = 對著滑鼠指的地方放大
        （pos = 滑鼠在影片上的位置，沒給就問播放核心）"""
        if not self.need_file():
            return
        old = self.prop("video_zoom") or 0.0
        z = 0.0 if d is None else round(min(VZOOM_MAX, max(VZOOM_MIN, old + d)), 2)
        px = py = 0.0
        g = self.zoom_geom()
        if z > 0 and g:
            W, H, cx, cy, vw, vh, bx, by, ah = g
            k = 2 ** (z - old)
            mp = {"x": pos[0], "y": pos[1]} if pos else (self.prop("mouse_pos") or {})
            # 滾輪只會在影片上發生，所以位置在視窗裡就用（不看 hover，有時候會慢一步）
            if at_mouse and mp.get("x") is not None and 0 <= mp["x"] < W and 0 <= mp["y"] < H:
                mx, my = mp["x"], mp["y"]
            else:
                mx, my = W / 2, ah / 2         # 用鍵盤：對著畫面中間
            nvw, nvh = vw * k, vh * k
            ncx, ncy = mx - (mx - cx) * k, my - (my - cy) * k   # 滑鼠指的那一點不動
            px = self.pan_clamp((ncx - bx) / nvw, nvw, W)
            py = self.pan_clamp((ncy - by) / nvh, nvh, ah)
        try:
            self.mpv.video_zoom = z
            self.mpv.video_pan_x = px
            self.mpv.video_pan_y = py
        except Exception:
            return
        pct = round(2 ** z * 100)
        tip = ""
        if z > 0:
            tip = f"（按住左鍵拖曳可以移動，{self.kname('vzoom_reset')} 回到原本大小）"
        elif z < 0:
            tip = f"（{self.kname('vzoom_reset')} 回到原本大小）"
        self.status.config(text=f"影片大小 {pct}%{tip}")
        try:
            self.mpv.command("show-text", f"{pct}%", 800)
        except Exception:
            pass

    def pan_start(self, mp=None, poll=True):
        """放大時按住左鍵：開始拖曳移動畫面（mp = 按下時的滑鼠位置；
        poll = 位置要自己去問播放核心，不然由 pan_move 告訴我們）"""
        self.pan_drag = None
        if (self.prop("video_zoom") or 0) <= 0 or self.crop_mode or not self.path:
            return
        mp = mp or self.prop("mouse_pos") or {}
        if mp.get("x") is None or not self.zoom_geom():
            return
        self.pan_drag = (mp["x"], mp["y"], self.prop("video_pan_x") or 0.0,
                         self.prop("video_pan_y") or 0.0)
        if poll:
            self.pan_loop()

    def pan_end(self):
        self.pan_drag = None

    def pan_move(self, x, y):
        drag, g = self.pan_drag, self.zoom_geom()
        if not drag or not g:
            return
        W, H, cx, cy, vw, vh, bx, by, ah = g
        x0, y0, px0, py0 = drag
        try:
            self.mpv.video_pan_x = self.pan_clamp(px0 + (x - x0) / vw, vw, W)
            self.mpv.video_pan_y = self.pan_clamp(py0 + (y - y0) / vh, vh, ah)
        except Exception:
            pass

    def pan_loop(self):
        if not self.pan_drag:
            return
        mp = self.prop("mouse_pos") or {}
        if mp.get("x") is not None:
            self.pan_move(mp["x"], mp["y"])
        self.root.after(20, self.pan_loop)

    def crop_int(self):
        """框選範圍，整數、長寬是偶數（影片壓縮的限制）：(x, y, 寬, 高) 或 None"""
        if not self.crop:
            return None
        x, y, w, h = self.crop
        size = self.get_media().get("size") or (x + w, y + h)
        w = max(2, int(round(w)) // 2 * 2)
        h = max(2, int(round(h)) // 2 * 2)
        x = min(max(0, int(round(x))), max(0, int(size[0]) - w))
        y = min(max(0, int(round(y))), max(0, int(size[1]) - h))
        return x, y, w, h

    def crop_geom(self):
        """影片在播放視窗裡的位置：(左, 上, 寬, 高, 縮放, 影片寬, 影片高, 視窗寬, 視窗高)"""
        d = self.prop("osd_dimensions") or {}
        size = self.get_media().get("size")
        if not d.get("w") or not d.get("h") or not size:
            return None
        vx, vy = d.get("ml") or 0, d.get("mt") or 0
        vw, vh = d["w"] - vx - (d.get("mr") or 0), d["h"] - vy - (d.get("mb") or 0)
        if vw <= 0 or vh <= 0:
            return None
        return vx, vy, vw, vh, vw / size[0], size[0], size[1], d["w"], d["h"]

    def crop_toggle(self):
        if self.crop_mode:
            self.crop_cancel()
        else:
            self.crop_start()

    def crop_start(self):
        if not self.need_file():
            return
        if self.canvas_preview:
            self.set_canvas_preview(False)      # 框選要照原本的畫面框
        if not self.get_media()["video"]:
            self.status.config(text="這個檔案沒有畫面，不能框選")
            return
        if self.crop_geom() is None:
            self.status.config(text="影片還在讀取，等一下再框選")
            return
        self.mpv.pause = True
        self.crop_mode = True
        self.crop = self.crop_drag = self.crop_last = None
        self.crop_ratio, self.crop_ratio_name = None, "自由"
        self.crop_rot = self.view["rot"]
        self.crop_catch = CropCatcher(self)   # 蓋在影片上、接滑鼠的透明視窗
        self.crop_bar = CropBar(self)
        styled(self.crop_btn, "btn_primary")
        self.status.config(text="在畫面上拖出要的範圍（可以先選比例；按 ✕ 或 Esc 取消）。"
                                "框好之後才能播放")
        self.crop_loop()

    def crop_cancel(self, quiet=False):
        was = self.crop_mode
        self.crop_mode = False
        self.crop = self.crop_drag = None
        if self.crop_catch is not None:
            self.crop_catch.destroy()
            self.crop_catch = None
        try:
            self.mpv.command("osd-overlay", 1, "none", "")
        except Exception:
            pass
        if self.crop_bar is not None:
            self.crop_bar.destroy()
            self.crop_bar = None
        styled(self.crop_btn, "btn")
        if was and not quiet:
            self.status.config(text="已取消框選（截圖、匯出恢復成整個畫面）")

    # 滑鼠：影片畫面是 mpv 自己的視窗，在上面按滑鼠不一定會通知我們，
    # 所以框選時在影片上蓋一層幾乎透明的視窗（CropCatcher）來接滑鼠
    def crop_mouse_down(self, x, y):
        if self.crop_mode:
            self.crop_mouse = (x, y)
            self.crop_press((x, y))

    def crop_mouse_drag(self, x, y):
        if self.crop_mode and self.crop_drag:
            self.crop_mouse = (x, y)
            self.crop_update_drag()

    def crop_mouse_up(self, x, y):
        if self.crop_mode:
            self.crop_mouse = (x, y)
            self.crop_release()

    def crop_cursor(self, x, y):
        """滑鼠游標的樣子：拉把 → 調整大小的箭頭，框裡 → 移動，其他 → 十字"""
        g = self.crop_geom()
        hit = self.crop_hit(x, y, g) if g and self.crop else None
        return {"nw": "size_nw_se", "se": "size_nw_se", "ne": "size_ne_sw", "sw": "size_ne_sw",
                "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
                "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
                "move": "fleur"}.get(hit, "crosshair")

    def crop_hit(self, mx, my, g):
        """滑鼠按在哪：四個角（nw…）、四條邊（n / s / w / e）、"move"（框裡面）或 None。
        框上沒有畫拉把，所以靠近邊線任何地方都可以拉"""
        vx, vy, _, _, sc = g[:5]
        x, y, w, h = self.crop
        x0, y0 = vx + x * sc, vy + y * sc
        x1, y1 = x0 + w * sc, y0 + h * sc
        r = 10 * self.S
        left, right = abs(mx - x0) <= r, abs(mx - x1) <= r
        top, bottom = abs(my - y0) <= r, abs(my - y1) <= r
        in_x, in_y = x0 - r <= mx <= x1 + r, y0 - r <= my <= y1 + r
        for name, hit in (("nw", top and left), ("ne", top and right),
                          ("sw", bottom and left), ("se", bottom and right),
                          ("n", top and in_x), ("s", bottom and in_x),
                          ("w", left and in_y), ("e", right and in_y)):
            if hit:
                return name
        if x0 < mx < x1 and y0 < my < y1:
            return "move"
        return None

    def crop_press(self, pos):
        g = self.crop_geom()
        if not g or pos is None:
            return
        vx, vy, _, _, sc, fw, fh = g[:7]
        fx, fy = (pos[0] - vx) / sc, (pos[1] - vy) / sc
        hit = self.crop_hit(pos[0], pos[1], g) if self.crop else None
        if hit == "move":
            self.crop_drag = ("move", self.crop, fx, fy)
        elif hit:
            self.crop_drag = ("resize", hit, self.crop)
        elif 0 <= fx <= fw and 0 <= fy <= fh:
            self.crop_drag = ("new", fx, fy, self.crop)

    def crop_release(self):
        drag = self.crop_drag
        if not drag:
            return
        self.crop_update_drag()
        self.crop_drag = None
        if drag[0] == "new":
            box = self.crop
            if not box or box[2] < CROP_MIN or box[3] < CROP_MIN:
                self.crop = drag[3]            # 只是點一下：保留原本的框
                return
        self.crop_done_msg()

    def crop_done_msg(self):
        box = self.crop_int()
        if box:
            self.status.config(text=f"框選範圍 {box[2]}×{box[3]}：截圖、匯出片段、匯出整部和 GIF "
                                    "都只會輸出框裡的範圍（現在可以播放了；按 ✕ 取消框選）")

    @staticmethod
    def crop_anchor(ax, ay, fx, fy, ratio, fw, fh):
        """從固定的一角 (ax, ay) 拉到 (fx, fy) 的框（有比例的話照比例，不超出畫面）"""
        w, h = abs(fx - ax), abs(fy - ay)
        sx, sy = (1 if fx >= ax else -1), (1 if fy >= ay else -1)
        maxw = fw - ax if sx > 0 else ax
        maxh = fh - ay if sy > 0 else ay
        if ratio:
            if w >= h * ratio:
                h = w / ratio
            else:
                w = h * ratio
            k = min(1.0, maxw / w if w else 1.0, maxh / h if h else 1.0)
            w, h = w * k, h * k
        else:
            w, h = min(w, maxw), min(h, maxh)
        return (ax if sx > 0 else ax - w, ay if sy > 0 else ay - h, w, h)

    def crop_update_drag(self):
        g, pos, drag = self.crop_geom(), self.crop_mouse, self.crop_drag
        if not g or not pos or not drag:
            return
        vx, vy, _, _, sc, fw, fh = g[:7]
        rx, ry = (pos[0] - vx) / sc, (pos[1] - vy) / sc          # 可以超出畫面（移動用）
        fx, fy = min(max(rx, 0), fw), min(max(ry, 0), fh)
        ratio = self.crop_ratio
        if drag[0] == "new":
            self.crop = self.crop_anchor(drag[1], drag[2], fx, fy, ratio, fw, fh)
        elif drag[0] == "move":
            _, (x, y, w, h), sx, sy = drag
            self.crop = (min(max(x + rx - sx, 0), fw - w), min(max(y + ry - sy, 0), fh - h), w, h)
        else:
            _, hit, (x, y, w, h) = drag
            x1, y1 = x + w, y + h
            if len(hit) == 2:                    # 四個角：對角固定
                ax = x1 if "w" in hit else x
                ay = y1 if "n" in hit else y
                self.crop = self.crop_anchor(ax, ay, fx, fy, ratio, fw, fh)
            elif hit in ("e", "w"):              # 左右邊：只改寬（有比例的話高跟著變，置中）
                ax = x if hit == "e" else x1
                nw = abs(fx - ax)
                nx = min(ax, fx)
                nh = h
                if ratio:
                    nh = min(nw / ratio, fh)
                    nw = nh * ratio
                    nx = ax if fx >= ax else ax - nw
                ny = min(max(y + h / 2 - nh / 2, 0), fh - nh)
                self.crop = (nx, ny, nw, nh)
            else:                                # 上下邊
                ay = y if hit == "s" else y1
                nh = abs(fy - ay)
                ny = min(ay, fy)
                nw = w
                if ratio:
                    nw = min(nh * ratio, fw)
                    nh = nw / ratio
                    ny = ay if fy >= ay else ay - nh
                nx = min(max(x + w / 2 - nw / 2, 0), fw - nw)
                self.crop = (nx, ny, nw, nh)

    def crop_set_ratio(self, ratio, name):
        """選比例：有框就照比例調整（中心不變），還沒有框就在中間放一個"""
        self.crop_ratio, self.crop_ratio_name = ratio, name
        g = self.crop_geom()
        if g and ratio:
            fw, fh = g[5], g[6]
            if self.crop:
                x, y, w, h = self.crop
                cx, cy = x + w / 2, y + h / 2
                area = w * h
            else:
                cx, cy, area = fw / 2, fh / 2, fw * fh * 0.5
            nw = math.sqrt(area * ratio)
            nh = nw / ratio
            k = min(1.0, fw / nw, fh / nh)
            nw, nh = nw * k, nh * k
            self.crop = (min(max(cx - nw / 2, 0), fw - nw), min(max(cy - nh / 2, 0), fh - nh),
                         nw, nh)
            self.crop_done_msg()
        if self.crop_bar is not None:
            self.crop_bar.refresh()

    def crop_draw(self):
        """把框畫到影片上：框外變暗、藍色框線"""
        g = self.crop_geom()
        if not g:
            return
        vx, vy, vw, vh, sc, _, _, ow, oh = g

        def rect(x0, y0, x1, y1):
            return f"m {x0:.0f} {y0:.0f} l {x1:.0f} {y0:.0f} l {x1:.0f} {y1:.0f} l {x0:.0f} {y1:.0f}"

        head = r"{\an7\pos(0,0)\bord0\shad0\1c&H000000&\1a&H70&\p1}"
        if not self.crop:
            events = [head + rect(vx, vy, vx + vw, vy + vh)]
        else:
            x, y, w, h = self.crop
            x0, y0 = vx + x * sc, vy + y * sc
            x1, y1 = x0 + w * sc, y0 + h * sc
            dark = [(vx, vy, vx + vw, y0), (vx, y1, vx + vw, vy + vh),
                    (vx, y0, x0, y1), (x1, y0, vx + vw, y1)]
            events = [head + " ".join(rect(*r) for r in dark if r[2] - r[0] >= 1 and r[3] - r[1] >= 1)]
            t = max(3, round(3 * self.S))       # 微粗的藍框（框在範圍外面，不蓋到框裡的畫面）
            line = r"{\an7\pos(0,0)\bord1\shad0\1c&HED802F&\3c&H202020&\3a&H90&\1a&H00&\p1}"
            events.append(line + " ".join(rect(*r) for r in (
                (x0 - t, y0 - t, x1 + t, y0), (x0 - t, y1, x1 + t, y1 + t),
                (x0 - t, y0, x0, y1), (x1, y0, x1 + t, y1))))
        try:
            self.mpv.command("osd-overlay", 1, "ass-events", "\n".join(events), ow, oh)
        except Exception:
            pass

    def crop_loop(self):
        """框選時每 0.03 秒：跟著滑鼠拉框、重畫、工具列跟著框移動"""
        if not self.crop_mode:
            return
        if self.crop_drag:
            self.crop_update_drag()
        g = self.crop_geom()
        sig = (self.crop, g)
        if sig != self.crop_last:
            self.crop_last = sig
            self.crop_draw()
            if self.crop_bar is not None:
                self.crop_bar.refresh()
        self.crop_place_bar(g)
        self.root.after(30, self.crop_loop)

    def crop_foreground(self):
        """主視窗（或框選的工具列、接滑鼠的視窗）是不是在最前面"""
        if os.name != "nt":
            return True
        try:
            import ctypes
            fg = ctypes.windll.user32.GetForegroundWindow()
            mine = {int(self.root.wm_frame(), 16)}
            for part in (self.crop_bar, self.crop_catch, self.fs_bar):
                if part is not None:
                    mine.add(int(part.win.wm_frame(), 16))
            return fg in mine
        except Exception:
            return True

    def crop_place_bar(self, g):
        bar = self.crop_bar
        if bar is None:
            return
        catch = self.crop_catch
        if not g or self.root.state() == "iconic" or not self.crop_foreground():
            # 縮小了、或是別的視窗（匯出視窗、別的程式）在前面：不要蓋到它們
            bar.hide()
            if catch is not None:
                catch.hide()
            return
        if catch is not None:
            catch.place(self.video.winfo_rootx(), self.video.winfo_rooty(),
                        self.video.winfo_width(), self.video.winfo_height())
        vx, vy, vw, vh, sc, _, _, ow, oh = g
        bw, bh = bar.size_wh()
        rx, ry = self.video.winfo_rootx(), self.video.winfo_rooty()
        gap = int(8 * self.S)
        if self.crop:
            x, y, w, h = self.crop
            x0, y0 = vx + x * sc, vy + y * sc
            x1, y1 = x0 + w * sc, y0 + h * sc
            bx = x0
            by = y1 + gap                         # 框的下面
            if by + bh > oh:
                by = y0 - bh - gap                # 放不下：框的上面
            if by < 0:
                by = y1 - bh - gap                # 還是放不下：框裡面的下緣
        else:
            bx, by = (ow - bw) / 2, gap
        bx = min(max(bx, 0), max(0, ow - bw))
        bar.place(rx + bx, ry + max(0, by))


class MarksPart:
    """主畫面：章節、存檔位置、截圖、書籤、片段"""

    # ================= 章節 =================
    def refresh_site_marks(self):
        """影片本身的章節 → 藍色 ▼。跟我的書籤重複的就不再顯示"""
        chapters = []
        local = True
        if local:
            for c in self.prop("chapter_list") or []:
                try:
                    chapters.append({"time": round(float(c.get("time", 0)), 3),
                                     "note": str(c.get("title") or "")})
                except (TypeError, ValueError):
                    continue
            # 匯出時自動補的「開頭」章節不用顯示
            chapters = [c for c in chapters if not (c["time"] == 0 and c["note"] == "開頭")]
        mine = self.bookmarks.get(self.key, [])
        self.site_marks = [c for c in chapters if not any(
            abs(c["time"] - m["time"]) < 0.05 and (c["note"] == m["note"] or not c["note"])
            for m in mine)]
        self.timeline.set_marks(mine, self.site_marks)
        self.refresh_bookmark_window()

    # ================= 存檔位置 =================
    def choose_output(self, setting, filename, ext, types, title, initialdir):
        """設定裡有指定資料夾就直接存進去，沒有就跳出存檔視窗"""
        folder = self.settings.get(setting)
        if folder:
            try:
                os.makedirs(folder, exist_ok=True)
                return unique_path(os.path.join(folder, filename))
            except OSError:
                pass  # 資料夾不能用，改成問使用者
        return filedialog.asksaveasfilename(
            title=title, initialdir=initialdir, initialfile=filename,
            defaultextension=ext, filetypes=types)

    def source_dir(self):
        return os.path.dirname(self.path)

    # ================= 截圖 =================
    def screenshot(self):
        if not self.need_file():
            return
        s = self.settings
        ext = ".jpg" if s["screenshot_format"] == "jpg" else ".png"
        name = fit_name(self.display_name(), f"_{fmt_time(self.prop('time_pos'), True)}{ext}")
        folder = s["screenshot_dir"]
        if folder:
            # 設定了資料夾：直接存進去
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                self.status.config(text=f"截圖失敗：資料夾不能用（{e}）")
                return
            self.take_shot(unique_path(os.path.join(folder, name)))
            return
        # 每次都問：先截到暫存檔（畫面才不會因為跳出視窗而變掉），選好位置再搬過去
        tmp = os.path.join(DATA_DIR, "shot_tmp" + ext)
        if not self.take_shot(tmp, quiet=True):
            return
        start = s.get("last_shot_dir") or SCREENSHOT_DIR
        out = filedialog.asksaveasfilename(
            title="截圖存到哪裡", initialfile=name, defaultextension=ext,
            initialdir=start if os.path.isdir(start) else None,
            filetypes=[("JPG 圖片" if ext == ".jpg" else "PNG 圖片", f"*{ext}")])
        self.root.focus_set()
        if not out:
            try:
                os.remove(tmp)
            except OSError:
                pass
            self.status.config(text="已取消截圖")
            return
        out = os.path.splitext(os.path.abspath(out))[0] + ext
        try:
            shutil.move(tmp, out)
            s["last_shot_dir"] = os.path.dirname(out)
            self.save_settings()
            self.status.config(text=f"截圖已存：{out}")
        except OSError as e:
            self.status.config(text=f"截圖存檔失敗：{e}")

    def take_shot(self, out, quiet=False):
        """截目前的畫面（副檔名決定格式 .jpg / .png）"""
        try:
            self.mpv.command("screenshot-to-file", out,
                             "subtitles" if self.settings["screenshot_subs"] else "video")
        except Exception as e:
            self.status.config(text=f"截圖失敗：{e}")
            return False
        box = self.crop_int()
        if box:
            # 有框選：只留框裡的範圍（截圖跟影片一樣大，照比例換算以防萬一）
            try:
                from PIL import Image
                with Image.open(out) as im:
                    im.load()
                    size = self.get_media().get("size") or im.size
                    kx, ky = im.width / size[0], im.height / size[1]
                    x, y, w, h = box
                    part = im.crop((round(x * kx), round(y * ky),
                                    round((x + w) * kx), round((y + h) * ky)))
                if out.lower().endswith(".jpg"):
                    part.convert("RGB").save(out, quality=int(self.settings["jpg_quality"]))
                else:
                    part.save(out)
            except Exception as e:
                self.status.config(text=f"截圖已存，但裁切失敗（存的是整個畫面）：{e}")
                return True
        if not quiet:
            self.status.config(text=f"截圖已存{'（框選範圍）' if box else ''}：{out}")
        return True

    # ================= 書籤 =================
    def load_bookmarks(self):
        try:
            with open(BOOKMARK_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except OSError:
            return {}
        except ValueError:
            # 檔案壞掉了：先另存一份 .bak，免得下次存書籤時把舊資料整個蓋掉
            try:
                shutil.copyfile(BOOKMARK_FILE, BOOKMARK_FILE + ".bak")
            except OSError:
                pass
            return {}

    def save_bookmarks(self):
        try:
            save_json(BOOKMARK_FILE, self.bookmarks)
        except OSError as e:
            messagebox.showerror("書籤存檔失敗", str(e))
        if self.loaded:
            self.refresh_site_marks()   # 也會更新時間軸和書籤清單
        else:
            self.timeline.set_marks(self.bookmarks.get(self.key, []))
            self.refresh_bookmark_window()

    def recover_bookmarks(self):
        """開本機影片時這部沒有書籤：看是不是影片搬了位置，
        照檔名把舊位置的書籤搬過來。回傳找回幾個（沒有就 0）"""
        if is_stream(self.path) or self.bookmarks.get(self.key):
            return 0
        old = find_moved_key(self.bookmarks, self.path)
        if not old:
            return 0
        self.bookmarks[self.key] = self.bookmarks.pop(old)
        try:
            save_json(BOOKMARK_FILE, self.bookmarks)
        except OSError:
            pass            # 存不進去也沒關係，這次還是看得到，下次開會再找一次
        return len(self.bookmarks[self.key])

    def add_bookmark(self):
        if not self.need_file():
            return
        t = self.cur_pos() or 0
        was_paused = self.mpv.pause
        self.mpv.pause = True
        note = ask_string(self.root, "加書籤", f"在 {fmt_time(t)} 加書籤\n備註（可留空）：")
        self.mpv.pause = was_paused
        self.root.focus_set()
        if note is None:
            return
        self.add_mark(t, note)
        self.status.config(text=f"已加書籤 {fmt_time(t)} {note}")

    def add_mark(self, t, note):
        marks = self.bookmarks.setdefault(self.key, [])
        marks.append({"time": round(t, 3), "note": note})
        marks.sort(key=lambda m: m["time"])
        self.save_bookmarks()

    def refresh_bookmark_window(self):
        if self.bm_win is not None and self.bm_win.winfo_exists():
            self.bm_refresh()

    def open_sub_list(self):
        """字幕列表（再按一次就關掉）"""
        if self.sub_win is not None and self.sub_win.alive():
            self.sub_win.close()
            return
        if not self.need_file():
            return
        self.sub_win = SubListWindow(self)

    def sub_list_tick(self):
        w = self.sub_win
        if w is None:
            return
        if not w.alive():
            self.sub_win = None
            return
        if self._tick_n % 20 == 0:
            w.refresh()
        w.follow()

    def show_bookmarks(self):
        """書籤清單：上面是我的書籤，下面是影片的章節（藍色）。
        永遠顯示「目前這部影片」的；換影片時清單也會跟著換"""
        if not self.need_file():
            return
        if self.bm_win is not None and self.bm_win.winfo_exists():
            self.bm_refresh()
            self.bm_win.deiconify()
            self.bm_win.lift()
            return
        S = self.S
        win = ctk.CTkToplevel(self.root, fg_color=T["bg"])
        win.after(50, lambda: titlebar_theme(win))
        win.geometry("560x420")
        win.transient(self.root)
        win.bind("<Escape>", lambda e: (win.destroy(), self.root.focus_force()))
        body = ui_frame(win, on="bg")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        card = ui_card(body, on="bg", radius=12)
        card.pack(fill="both", expand=True)
        lb = tk.Listbox(card, font=FONTS["tk10"], activestyle="none", bd=0, highlightthickness=0,
                        bg=T["card"], fg=T["tx"], selectbackground=T["acs"],
                        selectforeground=T["tx"], relief="flat", selectmode="extended")
        lb.pack(fill="both", expand=True, padx=int(12 * S), pady=int(10 * S))
        rows = []   # 每一行對應的 ("mine", 第幾個) / ("site", 第幾個) / None

        def marks():
            return self.bookmarks.get(self.key, [])

        def refresh():
            name = self.display_name() if self.path else ""
            win.title(f"書籤清單 - {name}")
            lb.delete(0, "end")
            rows.clear()
            for i, m in enumerate(marks()):
                lb.insert("end", f"▼  {fmt_time(m['time'])}   {m['note']}")
                lb.itemconfig("end", foreground=Timeline.mark_colors(False, mark_color(m))["text"])
                rows.append(("mine", i))
            if not marks():
                lb.insert("end", f"（這部影片還沒有書籤，按 {self.kname('bookmark')} 可以新增）")
                lb.itemconfig("end", foreground=T["mu"])
                rows.append(None)
            if self.site_marks:
                lb.insert("end", "")
                rows.append(None)
                lb.insert("end", f"── {self.chapter_label()}（可以加入我的書籤）──")
                lb.itemconfig("end", foreground=T["mu"])
                rows.append(None)
                for i, m in enumerate(self.site_marks):
                    lb.insert("end", f"▼  {fmt_time(m['time'])}   {m['note']}")
                    lb.itemconfig("end", foreground=C_SITE_LINE)
                    rows.append(("site", i))

        def selected():
            """選到的第一行（有按右鍵的話就是右鍵點的那行）"""
            if menu_row[0] is not None:
                return menu_row[0]
            sel = lb.curselection()
            return rows[sel[0]] if sel and sel[0] < len(rows) else None

        def selected_mine():
            """選到的「我的書籤」（可以好幾個），回傳第幾個"""
            return [rows[i][1] for i in lb.curselection()
                    if i < len(rows) and rows[i] and rows[i][0] == "mine"]

        def reselect(idx):
            """存檔後清單會重畫，把原本選的書籤再選回來"""
            lb.selection_clear(0, "end")
            for n, r in enumerate(rows):
                if r and r[0] == "mine" and r[1] in idx:
                    lb.selection_set(n)

        def item(row):
            kind, i = row
            src = marks() if kind == "mine" else self.site_marks
            return src[i] if i < len(src) else None

        def go(_=None):
            row = selected()
            if row and item(row):
                self.seek_to(item(row)["time"])

        def only_mine(what):
            row = selected()
            if row and row[0] == "site":
                messagebox.showinfo(what, f"{self.chapter_label()}不能{what}。\n"
                                          "可以先按「加入我的書籤」，再修改。", parent=win)
                return None
            return row

        def edit():
            row = only_mine("修改")
            if row and item(row):
                note = ask_string(win, "修改備註", "備註：", item(row)["note"])
                if note is not None:
                    item(row)["note"] = note
                    self.save_bookmarks()
                    reselect([row[1]])

        def delete():
            if selected() and selected()[0] == "site":
                only_mine("刪除")
                return
            idx = selected_mine()
            if not idx:
                return
            if len(idx) > 1 and not messagebox.askyesno(
                    "刪除書籤", f"要刪除選到的 {len(idx)} 個書籤嗎？", parent=win):
                return
            for i in sorted(idx, reverse=True):
                del marks()[i]
            self.save_bookmarks()

        def set_color(name, idx):
            for i in idx:
                m = marks()[i]
                if name == MARK_COLORS[0][0]:
                    m.pop("color", None)        # 紅色是預設，不用另外記
                else:
                    m["color"] = name
            self.save_bookmarks()
            reselect(idx)

        def color_menu(idx, parent=None):
            """顏色選單：前面的 ● 就是那個顏色；選到的書籤現在的顏色打勾
            （當右鍵選單的子選單時，parent 要是那個右鍵選單）"""
            m = ui_menu(parent or win)
            now = {marks()[i].get("color", MARK_COLORS[0][0]) for i in idx}
            for name, hexc in MARK_COLORS:
                tick = "✓" if now == {name} else "   "
                m.add_command(label=f"{tick} ●  {name}", foreground=hexc, activeforeground=hexc,
                              command=lambda n=name: set_color(n, idx))
            return m

        def pick_color():
            idx = selected_mine()
            if not idx:
                messagebox.showinfo("書籤顏色", "請先選一個（或按住 Ctrl 選好幾個）我的書籤。\n"
                                            f"{self.chapter_label()}不能換顏色。", parent=win)
                return
            m = color_menu(idx)
            m.tk_popup(color_btn.winfo_rootx(), color_btn.winfo_rooty() + color_btn.winfo_height() + 2)

        def adopt():
            row = selected()
            if not row or row[0] != "site":
                messagebox.showinfo("加入我的書籤", "請先在下方選一個章節。", parent=win)
                return
            m = item(row)
            if m:
                self.add_mark(m["time"], m["note"])
                self.status.config(text=f"已加入我的書籤：{fmt_time(m['time'])} {m['note']}")

        menu_row = [None]      # 右鍵選單開著時：右鍵點的那一行

        def run_on(row, fn):
            """右鍵選單的項目：對右鍵點的那一行做事"""
            menu_row[0] = row
            try:
                fn()
            finally:
                menu_row[0] = None

        def on_menu(e):
            n = lb.nearest(e.y)
            if n < 0 or n >= len(rows) or not rows[n]:
                return
            bb = lb.bbox(n)
            if not bb or not (bb[1] <= e.y < bb[1] + bb[3]):
                return                          # 點在最後一行下面的空白
            if n not in lb.curselection():      # 點到沒選的那行：改成只選它
                lb.selection_clear(0, "end")
                lb.selection_set(n)
            row = rows[n]
            m = ui_menu(win)
            if row[0] == "mine":
                idx = selected_mine()
                m.add_command(label="修改備註", command=lambda: run_on(row, edit))
                m.add_cascade(label=f"顏色（{len(idx)} 個）" if len(idx) > 1 else "顏色",
                              menu=color_menu(idx, m))
                m.add_command(label="跳到這裡", command=lambda: run_on(row, go))
                m.add_separator()
                m.add_command(label=f"刪除（{len(idx)} 個）" if len(idx) > 1 else "刪除",
                              command=delete)
            else:
                m.add_command(label="跳到這裡", command=lambda: run_on(row, go))
                m.add_command(label="加入我的書籤", command=lambda: run_on(row, adopt))
            m.tk_popup(e.x_root, e.y_root)

        bar = ui_frame(body, on="bg")
        bar.pack(fill="x", pady=(10, 0))
        ui_button(bar, "跳到這裡", go, kind="btn_primary", on="bg").pack(side="left")
        ui_button(bar, "修改備註", edit, on="bg").pack(side="left", padx=6)
        color_btn = ui_button(bar, "顏色 ▾", pick_color, on="bg", width=64)
        color_btn.pack(side="left")
        ui_button(bar, "刪除", delete, on="bg").pack(side="left", padx=6)
        ui_button(bar, "加入我的書籤", adopt, on="bg").pack(side="left")
        ui_button(bar, "關閉", win.destroy, on="bg", width=64).pack(side="right")
        lb.bind("<Double-Button-1>", go)
        lb.bind("<Button-3>", on_menu)
        self.bm_win, self.bm_refresh = win, refresh
        refresh()

    # ================= 片段 =================
    def set_clip_a(self):
        if not self.need_file():
            return
        self.clip_a = self.snap(self.cur_pos() or 0)
        if self.clip_b is not None and self.clip_b <= self.clip_a:
            self.clip_b = None
        self.update_clip()

    def set_clip_b(self):
        if not self.need_file():
            return
        t = self.snap(self.cur_pos() or 0)
        a = 0.0 if self.clip_a is None else self.clip_a   # 還沒設起點：從影片開頭算
        if t <= a:
            self.status.config(text="終點要在起點之後")
            return
        self.clip_a, self.clip_b = a, t
        self.update_clip()

    def drag_clip(self, which, t):
        """在時間軸上拖曳 [ 或 ]；回傳實際設定的時間（已對齊畫面格）"""
        gap = self.frame_len() or 0.001   # [ 和 ] 至少差一格
        t = self.snap(t)
        if which == "a":
            if self.clip_b is not None:
                t = min(t, self.snap(self.clip_b - gap))
            self.clip_a = max(0.0, t)
            t = self.clip_a
        else:
            if self.clip_a is None:
                self.clip_a = 0.0     # 還沒設起點：從影片開頭算
            t = max(t, self.snap(self.clip_a + gap))
            dur = self.prop("duration")
            if dur:
                t = min(t, dur)
            self.clip_b = t
        self.update_clip()
        return t

    def clear_clip(self):
        self.clip_a = self.clip_b = None
        self.update_clip()

    def update_clip(self):
        self.timeline.set_clip(self.clip_a, self.clip_b)
        a = fmt_time(self.clip_a) if self.clip_a is not None else "--"
        b = fmt_time(self.clip_b) if self.clip_b is not None else "--"
        extra = ""
        if self.clip_a is not None and self.clip_b is not None:
            extra = f"（長度 {fmt_time(self.clip_b - self.clip_a)}）"
        self.status.config(text=f"片段：起點 {a} → 終點 {b} {extra}")

    def check_busy(self):
        """有工作在跑時問要不要取消；回傳 True = 可以開始新工作"""
        if self.busy:
            if messagebox.askyesno("工作進行中", "上一個工作還沒完成。\n要取消它嗎？"):
                self.cancel_job()
            return False
        return True

    def check_ffmpeg(self):
        if not self.check_busy():
            return None
        ff = find_ffmpeg()
        if not ff:
            messagebox.showerror("缺少 FFmpeg",
                                 "找不到 ffmpeg.exe。\n請把 ffmpeg.exe 放到程式同一個資料夾。")
        return ff

    def import_bookmarks(self, path, marks):
        key = media_key(path)
        existing = self.bookmarks.setdefault(key, [])
        have = {(m["time"], m["note"]) for m in existing}
        existing += [m for m in marks if (m["time"], m["note"]) not in have]
        existing.sort(key=lambda m: m["time"])
        self.save_bookmarks()


class ExportPart:
    """主畫面：匯出（片段、整部、字幕）、背景工作"""

    def keyframe_before(self, t):
        """找出 t 之前最近的「關鍵畫格」時間（快速匯出時，檔案會從這裡開始）"""
        if t <= 0.05:
            return 0.0
        ev = threading.Event()

        @self.mpv.event_callback("playback-restart")
        def _restart(event):
            ev.set()

        pos = self.prop("time_pos") or 0
        try:
            self.mpv.command("seek", t, "absolute+keyframes")
            ev.wait(4)
            kf = self.prop("time_pos")
        finally:
            self.mpv.unregister_event_callback(_restart)
            self.mpv.command("seek", pos, "absolute+exact")
        return min(t, kf) if kf is not None else t

    # ================= 字幕軌：匯出 / 轉檔時放進影片 =================
    def subtitle_sources(self):
        """這部影片所有可以匯出的字幕：內嵌、外掛字幕檔"""
        out = []
        cur = self.current_sub_id()
        loaded = set()
        for t in self.prop("track_list") or []:
            if t.get("type") != "sub":
                continue
            ext_name = str(t.get("external-filename") or "")
            is_dm = self.is_extra_track(t)
            lang, title = t.get("lang") or "", t.get("title") or ""
            name = title or lang_group(lang, title) or lang or f"字幕 {t.get('id')}"
            src = {"key": f"t{t.get('id')}", "lang": lang, "title": title, "name": name,
                   "selected": t.get("id") == cur, "extra": is_dm, "bitmap": False}
            if t.get("external"):
                if os.path.splitext(ext_name)[1].lower() not in TEXT_SUB_EXTS:
                    continue
                src.update(kind="file", path=ext_name, ext=sub_ext_of(ext_name),
                           label=f"{name}（外掛：{os.path.basename(ext_name)}）")
            else:
                codec = str(t.get("codec") or "")
                if t.get("ff-index") is None:
                    continue
                src.update(kind="internal", ff_index=t.get("ff-index"), codec=codec,
                           source=self.path, bitmap=codec in BITMAP_CODECS,
                           ext=".ass" if codec in ("ass", "ssa") else ".srt",
                           label=f"{name}（內嵌）")
            out.append(src)
        return out

    def load_sub_text(self, src, ff):
        """（可以在背景執行）讀出一條字幕的文字，回傳 (文字, 副檔名)"""
        kind = src["kind"]
        if kind == "file":
            return read_text_file(src["path"]), src["ext"]
        if kind == "internal":
            if not ff:
                raise RuntimeError("需要 FFmpeg 才能取出內嵌字幕")
            ext = src["ext"]
            tmp = os.path.join(CACHE_DIR, f"sub_{time.time_ns()}{ext}")
            r = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error",
                                "-i", src["source"], "-map", f"0:{src['ff_index']}",
                                "-c:s", "ass" if ext == ".ass" else "srt", tmp],
                               capture_output=True, creationflags=NO_WINDOW)
            try:
                if r.returncode != 0:
                    raise RuntimeError(r.stderr.decode("utf-8", "replace").strip() or
                                       "取不出內嵌字幕")
                return read_text_file(tmp), ext
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        raise RuntimeError("不支援的字幕")

    def export_subs(self):
        """匯出影片時要帶上的字幕：原本的字幕軌 + 載入的字幕檔"""
        if not self.mod("subtitle"):
            return []
        srcs = self.subtitle_sources()
        return [s for s in srcs if s["kind"] in ("internal", "file")]

    def burn_source(self):
        """「把字幕放進畫面」要用的字幕：畫面上正在顯示的那一條（沒有回傳 None）"""
        if not self.mod("subtitle") or self.prop("sub_visibility") is False:
            return None
        return next((s for s in self.subtitle_sources()
                     if s["selected"] and not s["extra"]), None)

    def video_extras(self, subs):
        """匯出視窗裡「一起放進去」的字幕選項"""
        extras = []
        if self.mod("subtitle"):
            src = self.burn_source()
            if src and src.get("bitmap"):
                text, ok = f"把字幕放進畫面（{src['name']} 是圖片字幕，不能放）", False
            elif src:
                text, ok = (f"把字幕放進畫面：{src['name']}"
                            "（直接畫在影片上、不能關，外觀照「字幕」設定）"), True
            else:
                text, ok = "把字幕放進畫面（目前沒有顯示字幕）", False
            extras.append(("burn", text, ok, False))
            if subs:
                names = "、".join(s["name"] for s in subs[:3]) + ("…" if len(subs) > 3 else "")
                text = f"字幕 {len(subs)} 條：{names}（放進影片、可以開關，預設顯示）"
            else:
                text = "字幕（這部影片沒有字幕）"
            extras.append(("subs", text, bool(subs), True))
        if self.view_active() and self.get_media()["video"]:
            extras.append(("view", f"套用畫面調整：{self.view_text()}", True, True))
        box = self.crop_int()
        if box and self.get_media()["video"]:
            geo = self.view["rot"] or self.view["hflip"] or self.view["vflip"]
            extras.append(("crop", f"只輸出框選範圍 {box[2]}×{box[3]}"
                                   + ("（會連同旋轉、翻轉一起套用）" if geo else ""), True, True))
        return extras

    def subtitle_plan(self, opt, container, subs, in_off, real_off, end):
        """匯出時字幕怎麼處理。
        in_off：放進 FFmpeg 的字幕要從原影片的第幾秒算起；real_off：輸出檔的 0 秒 = 原影片第幾秒"""
        extras = opt.get("extras") or {}
        video_out = container not in AUDIO_EXTS and container != ".gif"
        plan = {"internal": [], "files": [], "externals": [],
                "notes": [], "in_off": in_off, "end": end, "temps": [],
                "settings": copy.deepcopy(self.settings)}
        plan["burn"] = None
        src = self.burn_source() if extras.get("burn") and container not in AUDIO_EXTS \
            and opt.get("mode") != "fast" else None
        if src and not src.get("bitmap"):
            # 畫進畫面：照目前的字幕延遲對齊（字幕第 t 秒的句子顯示在影片的 t + 延遲 秒）
            delay = float(self.prop("sub_delay") or 0)
            size = self.export_size(self.get_media(), opt)
            plan["burn"] = {"src": src, "start": in_off - delay,
                            "end": end - delay if end is not None else None, "frame": size,
                            "path": os.path.join(CACHE_DIR, f"burn_{time.time_ns()}.ass")}
            plan["temps"].append(plan["burn"]["path"])
        if extras.get("subs") and video_out and not plan["burn"]:   # 畫進畫面就不另外放字幕軌
            first = True
            for s in sorted(subs, key=lambda s: not s["selected"]):   # 目前選的排第一、預設顯示
                s = dict(s, default=first)
                if s["kind"] == "internal" and s["bitmap"]:
                    if container != ".mkv":
                        plan["notes"].append(f"{s['name']} 是圖片字幕，"
                                             f"{container[1:].upper()} 放不下，略過")
                        continue
                    plan["internal"].append((s["ff_index"], s["codec"],
                                             s["title"] or s["name"], s["lang"], first))
                else:
                    plan["files"].append(s)
                first = False
        return plan

    def prepare_subtitles(self, plan, ff, container, tag):
        """（背景）把要放進影片的字幕準備成暫存檔：轉格式、只留這一段"""
        burn = plan.get("burn")
        if burn:
            text, n = "", 0
            try:
                src_text, src_ext = self.load_sub_text(burn["src"], ff)
                text, n = burn_subtitle(src_text, src_ext, burn["start"], burn["end"],
                                        plan["settings"], burn["frame"])
                if not n:
                    plan["notes"].append("這一段沒有字幕")
            except Exception:
                plan["notes"].append(f"{burn['src']['name']} 字幕讀取失敗，畫面裡沒有字幕")
            if not n and not text:     # 還是要有一個檔案，FFmpeg 的濾鏡才不會出錯
                text, _ = burn_subtitle("", ".srt", 0, None, plan["settings"], burn["frame"])
            with open(burn["path"], "w", encoding="utf-8") as f:
                f.write(text)
            burn["n"] = n
        out = []
        for i, s in enumerate(plan["files"]):
            try:
                text, src_ext = self.load_sub_text(s, ff)
                keep_ass = container == ".mkv" and src_ext in (".ass", ".ssa")
                out_ext = ".ass" if keep_ass else ".srt"
                body = convert_subtitle(text, src_ext, out_ext, plan["in_off"], plan["end"])
                if "-->" not in body and "Dialogue:" not in body:
                    plan["notes"].append(f"{s['name']}：這一段沒有字幕")
                    continue
                p = os.path.join(CACHE_DIR, f"{tag}_sub{i}{out_ext}")
                with open(p, "w", encoding="utf-8") as f:
                    f.write(body)
                plan["temps"].append(p)
                out.append((p, out_ext, s["title"] or s["name"], s["lang"], s["default"]))
            except Exception:
                plan["notes"].append(f"{s['name']} 字幕讀取失敗，略過")
        plan["externals"] = out

    @staticmethod
    def export_cmd(ff, pre, src, plan, av_maps, out_opts, container, out):
        """組出 FFmpeg 指令：主影片 + 字幕檔，字幕都是「可以開關的軌道」（不燒進畫面）"""
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1",
               "-nostats"] + pre + ["-i", src]
        for p, *_ in plan["externals"]:
            cmd += ["-i", p]
        cmd += av_maps
        subs = []
        for idx, codec, title, lang, default in plan["internal"]:
            oc = sub_codec_for(container, codec, codec in BITMAP_CODECS)
            if oc:
                cmd += ["-map", f"0:{idx}"]
                subs.append((oc, title, lang, default))
        for k, (p, ext, title, lang, default) in enumerate(plan["externals"], 1):
            oc = sub_codec_for(container, ext)
            if oc:
                cmd += ["-map", f"{k}:0"]
                subs.append((oc, title, lang, default))
        cmd += out_opts
        for i, (oc, title, lang, default) in enumerate(subs):
            cmd += [f"-c:s:{i}", oc, f"-disposition:s:{i}", "default" if default else "0"]
            if title:
                cmd += [f"-metadata:s:s:{i}", f"title={title}"]
            l3 = lang3(lang)
            if l3:
                cmd += [f"-metadata:s:s:{i}", f"language={l3}"]
        if not subs:
            cmd.append("-sn")
        cmd.append(out)
        return cmd + plan.get("tail_out", [])   # GIF：多一條空輸出回報進度

    @staticmethod
    def finish_subtitles(plan, base, settings):
        """（背景）整理說明文字"""
        extra = []
        n_sub = len(plan["internal"]) + len(plan["externals"])
        if n_sub:
            extra.append(f"字幕 {n_sub} 條（放進影片）")
        if (plan.get("burn") or {}).get("n"):
            extra.append("字幕已畫進畫面")
        return extra + plan["notes"]

    @staticmethod
    def remove_temps(plan):
        for p in plan["temps"]:
            try:
                os.remove(p)
            except OSError:
                pass

    def save_path(self, setting, filename, ext, title, initialdir):
        """問存檔位置（格式已經在匯出視窗選好了，副檔名固定）"""
        names = {".mp4": "MP4 影片", ".mkv": "MKV 影片", ".webm": "WebM 影片", ".mov": "MOV 影片",
                 ".gif": "GIF 動圖", ".mp3": "MP3 音訊", ".m4a": "M4A 音訊", ".wav": "WAV 音訊"}
        out = self.choose_output(setting, filename, ext,
                                 [(names.get(ext, ext[1:].upper()), f"*{ext}")], title, initialdir)
        if not out:
            return None
        return os.path.splitext(os.path.abspath(out))[0] + ext

    # ================= 匯出片段 / 匯出整部 =================
    def clip_range(self):
        if self.mod("clip") and self.clip_a is not None and self.clip_b is not None:
            return self.clip_a, self.clip_b
        return None

    def local_formats(self, media, whole):
        """本機影片可以選的格式"""
        src_ext = os.path.splitext(self.path)[1].lower() or ".mkv"
        fast = [(f"原格式 {src_ext[1:].upper()}", src_ext)]
        if src_ext != ".mkv" and media["video"]:
            fast.append(("MKV", ".mkv"))
        precise = video_formats(media["video"])
        if whole and media["video"]:
            precise += [("M4A", ".m4a"), ("WAV", ".wav")]
        out = {"fast": fast, "precise": precise}
        if not whole:
            out["gif"] = [("GIF", ".gif")]
        return out

    def default_ext(self, media):
        return ".mp4" if media["video"] else ".mp3"


    def export_clip(self):
        """打開匯出視窗，範圍先選「片段」"""
        self.export("clip")

    def export_whole(self):
        """打開匯出視窗，範圍先選「整部」"""
        self.export("whole")

    def export(self, prefer=None):
        """匯出：視窗最上面選範圍（片段 / 整部），下面的選項跟著範圍換。
        有設起點、終點就先選片段，沒有就是整部"""
        if not self.need_file():
            return
        if not self.check_ffmpeg():
            return
        clip = self.clip_range()
        media = self.get_media()
        size = self.export_size(media)   # 算進畫面調整、框選
        subs = self.export_subs()
        dur = self.prop("duration") or 0
        dext = self.default_ext(media)
        extras = self.video_extras(subs) if media["video"] else []

        # 片段
        clip_tabs = []
        if clip:
            a, b = clip
            info = ""   # 起訖時間已經寫在最上面的「範圍」
            formats = self.local_formats(media, False)
            cextras = extras

            def build_clip(d, f):
                return ExportPanel(d, f, size, ["fast", "precise", "gif"], formats, info,
                                   cextras, dext)
            clip_tabs = [("clip", "片段", True, "", build_clip)]
            ctext = f"片段　{fmt_time(a)} → {fmt_time(b)}（長度 {fmt_time(b - a)}）"
        else:
            ctext = "片段（還沒設定：先按「[ 起點」再按「終點 ]」）"

        # 整部
        intro = "整部影片轉成其他格式（快速：格式相同時不重新壓縮，幾秒完成）。"

        def build_local(d, f):
            return ExportPanel(d, f, size, ["fast", "precise"], self.local_formats(media, True),
                               intro, extras, dext)
        whole_tabs, whole_tab = [("local", "本機轉檔", True, "", build_local)], "local"

        ranges = [("whole", f"整部　{fmt_time(dur)}", True, whole_tabs, whole_tab)]
        if self.mod("clip"):
            ranges.insert(0, ("clip", ctext, bool(clip), clip_tabs, "clip"))
        current = "clip" if clip and prefer != "whole" else "whole"
        styled(self.export_btn, "btn_primary")     # 匯出視窗開著時亮起來
        try:
            dlg = ExportRangeDialog(self.root, "匯出", ranges, current)
        finally:
            if self.export_btn.winfo_exists():
                styled(self.export_btn, "btn")
        self.root.focus_set()
        opt = dlg.result
        del dlg
        gc.collect()   # 在主程式清掉對話框，避免之後在背景清理時出錯
        if not opt:
            return
        if opt["range"] == "clip":
            a, b = clip
            if opt["mode"] == "gif" and b - a > 30 and not messagebox.askyesno(
                    "片段很長", f"這段有 {b - a:.0f} 秒，做成 GIF 會很大也很慢。\n確定要繼續嗎？"):
                return
            self.run_local(opt, a, b, False, subs)
            return
        if opt["tab"] == "local":
            self.run_local(opt, 0.0, dur, True, subs)


    def run_local(self, opt, a, b, whole, subs):
        """本機影片：匯出片段 / 整部轉檔"""
        ff = find_ffmpeg()
        media = self.get_media()
        pre_vf = self.export_pre_vf(opt)      # 畫面調整（旋轉、翻轉、顏色）
        size = self.export_size(media, opt)
        portrait = bool(size) and size[1] > size[0]
        mode, ext = opt["mode"], opt["ext"]
        if whole:
            out = self.save_path("convert_dir", fit_name(self.display_name(), f"_匯出{ext}"), ext,
                                 "匯出整部存成", self.source_dir())
        else:
            out = self.save_path("export_dir", fit_name(self.display_name(), f"_{fmt_time(a, True)}{ext}"),
                                 ext, "片段存成", self.source_dir())
        if not out:
            return
        if os.path.normcase(out) == os.path.normcase(self.path):
            messagebox.showerror("錯誤", "輸出檔不能跟原始檔同一個")
            return
        length = b - a
        if whole:
            real_off, pre, out_opts, end = 0.0, [], [], b   # b = 影片長度：字幕不會超出
        else:
            # 快速模式：FFmpeg 會從起點前最近的關鍵畫格開始，輸出檔的 0 秒在那裡
            real_off = self.keyframe_before(a) if mode == "fast" else a
            pre, out_opts, end = ["-ss", f"{a:.3f}"], ["-t", f"{length:.3f}"], b
        plan = self.subtitle_plan(opt, ext, subs, a, real_off, end)
        if plan["burn"]:
            pre_vf = pre_vf + [burn_filter(plan["burn"]["path"])]   # 框選、畫面調整之後才畫字幕
        if mode == "gif":
            maps = ["-map", "0:v:0"]
            pre, out_opts = gif_time_args(pre, out_opts)
            out_opts += add_filters(pre_vf, gif_args(opt["height"], portrait, opt["fps"]))
            maps, out_opts, plan["tail_out"] = gif_progress_args(maps, out_opts)
        elif ext in AUDIO_EXTS:
            maps = self.audio_map()          # 目前選的那條音軌
            out_opts += encode_args(ext)
        elif mode == "fast":
            maps = ["-map", "0:v:0?", "-map", "0:a?"]
            out_opts += ["-c:v", "copy", "-c:a", "copy"]
            if not whole:
                out_opts += ["-avoid_negative_ts", "make_zero"]
            if ext in (".mp4", ".mov", ".m4v"):
                out_opts += ["-movflags", "+faststart"]
        else:
            maps = ["-map", "0:v:0?", "-map", "0:a?"]
            out_opts += add_filters(pre_vf, scale_args(opt["height"], portrait)) + encode_args(ext)
        self.run_export(ff, pre, self.path, plan, maps, out_opts, ext, out, length,
                        "匯出整部" if whole else "匯出")

    def run_export(self, ff, pre, src, plan, maps, out_opts, ext, out, total, label,
                   before=None, after=None, cleanup=None):
        """匯出共用：背景準備字幕 → 跑 FFmpeg → 整理"""
        base = os.path.splitext(out)[0]
        tag = f"x{int(time.time() * 1000)}"
        settings = copy.deepcopy(self.settings)

        def do_before():
            if before:
                before()
            need = plan["files"]
            if need or plan["burn"]:
                self.q.put(("progress", ("準備字幕", None)))
                self.prepare_subtitles(plan, ff, ext, tag)
                self.q.put(("progress", (label, None)))   # 字幕好了，換回「匯出」，免得看起來卡住

        def make_cmd():
            return self.export_cmd(ff, pre, src, plan, maps, out_opts, ext, out)

        def do_after():
            extra = self.finish_subtitles(plan, base, settings)
            if after:
                extra = after() + extra
            return ("\n" + "、".join(extra)) if extra else ""

        def do_cleanup():
            self.remove_temps(plan)
            if cleanup:
                cleanup()

        tail = "GIF 收尾中" if plan.get("tail_out") else None
        self.run_job(make_cmd, label, out, ffmpeg_progress(total, label, tail), do_after,
                     before=do_before, cleanup=do_cleanup)

    # ================= 匯出字幕 =================
    def export_subtitles(self):
        if not self.need_file():
            return
        if not self.loaded:
            messagebox.showinfo("匯出字幕", "影片還在讀取中，請等它開始播放後再匯出。")
            return
        srcs = self.subtitle_sources()
        if not srcs:
            messagebox.showinfo("匯出字幕", "這部影片沒有字幕可以匯出。\n"
                                          "（可以從「選擇字幕」載入字幕檔）")
            return
        if not self.check_busy():
            return
        ff = find_ffmpeg()
        clip = (self.clip_a, self.clip_b) if (self.clip_a is not None and
                                              self.clip_b is not None) else None
        dlg = SubExportDialog(self.root, srcs, clip)
        self.root.focus_set()
        opt = dlg.result
        del dlg
        gc.collect()
        if not opt:
            return
        chosen = [s for s in srcs if s["key"] in opt["keys"]]
        if any(s["kind"] == "internal" for s in chosen) and not ff:
            messagebox.showerror("缺少 FFmpeg", "取出影片裡的字幕需要 ffmpeg.exe，"
                                              "請把它放到程式同一個資料夾。")
            return
        start, end = clip if opt["range"] == "clip" else (0.0, None)
        name = self.display_name()
        when = f"_{fmt_time(start, True)}" if end is not None else ""

        def sub_name(tail):
            # 字幕要跟影片同名才會自動載入，所以放得下就不縮短（250：留給 (2)）
            return fit_name(name, when + tail, 250)

        def target(s):
            if s["bitmap"]:
                ext = ".sup" if s.get("codec") in ("hdmv_pgs_subtitle", "pgssub") else ".mks"
            else:
                ext = opt["ext"]
            # 檔名要讓播放器自動讀得到：只有一條 →「影片名.srt」；有語言代號 →「影片名.zh.srt」
            lang = s["lang"] or ""
            tag = lang if re.fullmatch(r"[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,4})?", lang) and \
                lang.lower() != "und" else ""
            if not tag and len(chosen) > 1:
                tag = os.path.splitext(s["name"])[0] if sub_ext_of(s["name"], "") else s["name"]
                tag = safe_filename(tag, 30)
            return sub_name(f".{tag}{ext}" if tag else ext)

        def free_target(folder, s):
            """檔名已經有了：改成「影片名.名稱.srt」（還是讀得到），再重複才加 (2)"""
            path = os.path.join(folder, target(s))
            if os.path.exists(path) and not s["extra"]:
                tag = safe_filename(os.path.splitext(s["name"])[0] if sub_ext_of(s["name"], "")
                                    else s["name"], 30)
                if tag and tag.lower() != (s["lang"] or "").lower():
                    path = os.path.join(folder, sub_name(f".{tag}{os.path.splitext(path)[1]}"))
            return unique_path(path)

        folder = self.settings.get("export_dir")
        if len(chosen) == 1 and not folder:
            fn = os.path.basename(free_target(self.source_dir() or "", chosen[0]))
            ext = os.path.splitext(fn)[1]
            path = filedialog.asksaveasfilename(
                title="字幕存成", initialdir=self.source_dir(), initialfile=fn,
                defaultextension=ext, filetypes=[(ext[1:].upper(), f"*{ext}")])
            if not path:
                return
            outs = [(chosen[0], os.path.abspath(path))]
        else:
            if not folder:
                folder = filedialog.askdirectory(title="字幕要存在哪個資料夾",
                                                 initialdir=self.source_dir())
                if not folder:
                    return
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                messagebox.showerror("匯出字幕", f"資料夾不能用：{e}")
                return
            outs = []
            for s in chosen:
                path, n = free_target(folder, s), 2
                base, ext = os.path.splitext(path)
                while any(o == path for _, o in outs) or os.path.exists(path):
                    path = f"{base} ({n}){ext}"         # 同一次匯出的檔名也不要撞
                    n += 1
                outs.append((s, path))
        settings = copy.deepcopy(self.settings)

        def task():
            done, notes = [], []
            for s, path in outs:
                if self.cancelled:
                    break
                self.q.put(("progress", (f"字幕 {len(done) + 1}/{len(outs)}", None)))
                try:
                    out_ext = os.path.splitext(path)[1].lower()
                    if s["bitmap"]:
                        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
                        if start:
                            cmd += ["-ss", f"{start:.3f}"]
                        cmd += ["-i", s["source"]]
                        if end is not None:
                            cmd += ["-t", f"{end - start:.3f}"]
                        cmd += ["-map", f"0:{s['ff_index']}", "-c:s", "copy", path]
                        r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
                        if r.returncode != 0:
                            raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
                    else:
                        if out_ext not in TEXT_SUB_EXTS:
                            out_ext = ".srt"
                        text, src_ext = self.load_sub_text(s, ff)
                        body = convert_subtitle(text, src_ext, out_ext, start, end)
                        with open(path, "w",
                                  encoding="utf-8" if out_ext == ".vtt" else "utf-8-sig") as f:
                            f.write(body)
                    done.append(path)
                except Exception as e:
                    notes.append(f"{s['name']}：{clean_error(str(e)) or e}")
            if not done:
                raise RuntimeError("\n".join(notes) or "沒有匯出任何字幕")
            msg = f"字幕匯出完成（{len(done)} 個）：\n" + "\n".join(done)
            if notes:
                msg += "\n\n沒成功的：\n" + "\n".join(notes)
            return msg

        self.run_task("匯出字幕", task)

    # ================= 背景工作（FFmpeg 等） =================
    def run_ffmpeg(self, cmd, total, label, out):
        cmd = [cmd[0], "-y", "-hide_banner", "-loglevel", "error",
               "-progress", "pipe:1", "-nostats"] + cmd[1:]
        self.run_job(cmd, label, out, ffmpeg_progress(total, label))

    def run_job(self, cmd, label, out, parse, after=None, before=None, cleanup=None,
                retry=False):
        """在背景執行外部程式，不會讓畫面卡住；進度顯示在「設定」旁邊和狀態列。
        parse(一行輸出) 回傳 (百分比, 說明) 或 None；before() 在開始前、after() 在成功後執行。
        cmd 也可以是函式：等 before() 做完才組出指令（例如要先準備好字幕檔）。
        retry=True：暫時性的錯誤時，自動等 20 秒再試一次"""
        self.busy = True
        self.cancelled = False
        self.job_out = out
        self.set_job(label)
        self.status.config(text=f"{label}中…（按進度條旁的 ✕ 可以取消）")

        def run_once():
            err_lines = []
            proc = subprocess.Popen(cmd() if callable(cmd) else cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace",
                                    creationflags=NO_WINDOW,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.proc = proc
            if self.cancelled:
                kill_tree(proc)
            # 錯誤訊息另外用一條執行緒讀，免得輸出太多卡住
            t_err = threading.Thread(target=lambda: err_lines.extend(proc.stderr), daemon=True)
            t_err.start()
            last, t0 = 0.0, time.time()
            for line in proc.stdout:
                res = parse(line.strip())
                if res is not None and time.time() - last > 0.2:
                    last = time.time()
                    pct, text = res
                    if pct is None:       # 收尾中：不知道還要多久
                        self.q.put(("progress", (text, None)))
                        self.q.put(("status", f"{text}…"))
                        continue
                    pct = max(0, min(100, pct))
                    left = eta_left(t0, pct)
                    self.q.put(("progress", (text, pct, left)))
                    self.q.put(("status", f"{text}… {pct:.0f}%" +
                                          (f"（約剩 {left}）" if left else "")))
            proc.wait()
            t_err.join(timeout=2)
            return proc.returncode, "".join(err_lines).strip()

        def work():
            start = time.time()
            try:
                if before:
                    before()
                code, err = run_once()
                if code != 0 and retry and not self.cancelled and explain_error(err)[1]:
                    for left in range(20, 0, -1):
                        if self.cancelled:
                            break
                        self.q.put(("progress", (f"{left} 秒後重試", None)))
                        self.q.put(("status", f"暫時被擋下了，{left} 秒後自動再試一次…"))
                        time.sleep(1)
                    if not self.cancelled:
                        code, err = run_once()
                if self.cancelled:
                    self.remove_partial(out)
                    self.q.put(("done", (None, f"{label}已取消", "")))
                elif code == 0:
                    extra = ""
                    if after:
                        self.q.put(("progress", ("整理檔案", None)))
                        extra = after()
                    size = os.path.getsize(out) / 1024 / 1024 if os.path.exists(out) else 0
                    self.q.put(("done", (True, f"{label}完成（{time.time() - start:.0f} 秒，"
                                               f"{size:.1f} MB）：\n{out}{extra}", "")))
                else:
                    self.remove_partial(out)
                    n = name_len(os.path.basename(out or ""))
                    if n > NAME_MAX:     # 在存檔視窗自己打了太長的檔名
                        err = f"{err}\n檔名太長：{n} 個字（最多 {NAME_MAX} 個字）"
                    self.q.put(("done", (False, f"{label}失敗", err)))
            except JobRetry as e:
                # 做好的檔案有問題，要重做：刪掉，交給 e.then 重新來過（不跳失敗視窗）
                self.remove_partial(out)
                self.q.put(("done", (None, e.msg, "")))
                if e.then:
                    self.q.put(("call", e.then))
            except Exception as e:
                self.q.put(("done", (False, f"{label}失敗", str(e))))
            finally:
                self.proc = None
                if cleanup:
                    cleanup()

        threading.Thread(target=work, daemon=True).start()

    def cancel_job(self):
        self.cancelled = True
        kill_tree(self.proc)

    @staticmethod
    def remove_partial(path):
        """刪掉沒做完的檔案（包含做到一半的暫存檔）"""
        if not path:
            return
        base = os.path.splitext(path)[0]
        files = [path] + glob.glob(glob.escape(path) + ".*") + \
            glob.glob(glob.escape(base) + ".f*.*") + glob.glob(glob.escape(base) + ".*.part")
        for f in files:
            try:
                if os.path.isfile(f):
                    os.remove(f)
            except OSError:
                pass


class PlaylistPart:
    """主畫面：播放清單、收藏"""

    # ================= 播放清單 =================
    def pl_init(self):
        data = read_json(PLAYLIST_FILE, {})
        items = []
        for p in data.get("items") or []:
            if isinstance(p, str) and p and p not in items:
                items.append(p)
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        loop = data.get("loop") if data.get("loop") in dict((v, n) for n, v in LOOP_MODES) \
            else "none"
        self.pl = {"items": items, "meta": meta, "lock": bool(data.get("lock", False)),
                   "auto": bool(data.get("auto", True)), "loop": loop,
                   "shuffle": bool(data.get("shuffle", False))}
        self.shuffle_order = []        # 隨機播放的順序（目前這一輪）
        self.pl_undo_stack, self.pl_redo_stack = [], []
        self.pl_sel = set()
        self.pl_panel = None
        self.thumb_wh = (int(112 * self.S), int(63 * self.S))
        self.info_q = queue.Queue()
        self.info_pending = set()
        threading.Thread(target=self.info_worker, daemon=True).start()
        for p in items:
            self.pl_need_info(p)
        self._was_eof = self._was_playing = False
        fav = read_json(FAVORITES_FILE, {})
        groups = [g for g in fav.get("groups") or []
                  if isinstance(g, dict) and isinstance(g.get("items"), list)]
        if not any(g.get("name") == FAV_DEFAULT for g in groups):
            groups.insert(0, {"name": FAV_DEFAULT, "items": []})
        self.fav = {"groups": groups}
        self.fav_undo_stack, self.fav_redo_stack = [], []
        self.fav_win = None

    def pl_save(self):
        items = self.pl["items"]
        data = dict(self.pl)
        keep = set(items) | self.fav_paths()
        data["meta"] = {p: m for p, m in self.pl["meta"].items() if p in keep}
        try:
            save_json(PLAYLIST_FILE, data)
        except OSError:
            pass

    def pl_meta(self, p):
        """清單裡一部影片要顯示的資料：名稱、長度、預覽圖、找不到檔案…"""
        m = dict(self.pl["meta"].get(p) or {})
        other = is_stream(p)          # 不是電腦裡的檔案（外掛處理的）
        m.setdefault("title", p if other else os.path.basename(p))
        m["missing"] = not other and not os.path.isfile(p)
        return m

    def pl_need_info(self, p, thumb_url=None):
        """缺長度或預覽圖的話，排到背景去讀"""
        m = self.pl["meta"].get(p) or {}
        if p in self.info_pending:
            return
        local = not is_stream(p)
        if local:
            if m.get("tried") and m.get("dur") and m.get("thumb") and os.path.isfile(m["thumb"]):
                return
            if m.get("tried") and not os.path.isfile(p):
                return
            job = ("local", p, None)
        self.info_pending.add(p)
        self.info_q.put(job)

    def info_worker(self):
        while True:
            kind, p, url = self.info_q.get()
            try:
                res = media_info_job(kind, p, url, *self.thumb_wh)
            except Exception:
                res = {"tried": True}
            self.q.put(("call", lambda p=p, res=res: self.pl_info_done(p, res)))

    def pl_info_done(self, p, res):
        self.info_pending.discard(p)
        m = self.pl["meta"].setdefault(p, {})
        for k, v in res.items():
            if v and not (k == "dur" and m.get("dur")):
                m[k] = v
        if not res.get("thumb") and res.get("dur") and not is_stream(p):
            m["audio"] = os.path.splitext(p)[1].lower() in AUDIO_EXTS
        self.pl_save()
        self.pl_redraw()
        self.fav_redraw()

    def pl_on_loaded(self):
        """影片開始播放：記下名稱、長度"""
        p = self.path
        if not p:
            return
        m = self.pl["meta"].setdefault(p, {})
        dur = self.prop("duration")
        if dur:
            m["dur"] = dur
        if not self.get_media()["video"]:
            m["audio"] = True
        self.pl_need_info(p)
        self.pl_save()
        self.pl_redraw()
        self.update_fav_button()

    def pl_redraw(self):
        if self.pl_panel is not None and self.pl_panel.shown:
            self.pl_panel.draw()

    def pl_change(self, new_items, status=None):
        """改清單（會記下來，可以按「上一步」復原）"""
        items = self.pl["items"]
        if new_items == items:
            return
        self.pl_undo_stack.append(list(items))
        del self.pl_undo_stack[:-UNDO_MAX]
        self.pl_redo_stack.clear()
        self.pl["items"] = list(new_items)
        self.pl_sel &= set(new_items)
        self.pl_save()
        self.pl_redraw()
        if status:
            self.status.config(text=status)

    def pl_add(self, paths):
        if not self.mod("playlist"):
            return
        items = self.pl["items"]
        new = [p for i, p in enumerate(paths) if p not in items and p not in paths[:i]]
        if new:
            self.pl_change(items + new)
            for p in new:
                self.pl_need_info(p)

    def pl_undo(self):
        if not self.pl_undo_stack:
            self.status.config(text="沒有可以復原的步驟")
            return
        self.pl_redo_stack.append(list(self.pl["items"]))
        self.pl["items"] = self.pl_undo_stack.pop()
        self.pl_sel &= set(self.pl["items"])
        self.pl_save()
        self.pl_redraw()
        self.status.config(text="播放清單：回到上一步")

    def pl_redo(self):
        if not self.pl_redo_stack:
            self.status.config(text="沒有可以重做的步驟")
            return
        self.pl_undo_stack.append(list(self.pl["items"]))
        self.pl["items"] = self.pl_redo_stack.pop()
        self.pl_sel &= set(self.pl["items"])
        self.pl_save()
        self.pl_redraw()
        self.status.config(text="播放清單：重做下一步")

    def pl_remove(self, paths):
        gone = set(paths)
        self.pl_change([p for p in self.pl["items"] if p not in gone],
                       f"已從播放清單移除 {len(gone)} 部（按「上一步」可以復原）")

    def pl_remove_selected(self):
        if not self.pl_sel:
            self.status.config(text="先長按選取要移除的影片")
            return
        self.pl_remove(list(self.pl_sel))

    def pl_clear(self):
        if self.pl["items"]:
            self.pl_change([], "已清空播放清單（按「上一步」可以復原）")

    def pl_select_all(self):
        self.pl_sel = set(self.pl["items"])
        self.pl_redraw()

    def pl_select_none(self):
        self.pl_sel.clear()
        self.pl_redraw()

    def pl_toggle_sel(self, p, on=None):
        if on is None:
            on = p not in self.pl_sel
        (self.pl_sel.add if on else self.pl_sel.discard)(p)
        self.pl_redraw()

    def pl_move(self, moving, ins):
        """把 moving 這幾部（照原本順序）搬到第 ins 個位置"""
        items = self.pl["items"]
        moving = [p for p in items if p in moving]
        before = len([p for p in items[:ins] if p not in moving])
        rest = [p for p in items if p not in moving]
        self.pl_change(rest[:before] + moving + rest[before:], "已調整播放清單順序")

    def pl_keep(self):
        """保留：把整個播放清單存到收藏（未分類）"""
        items = self.pl["items"]
        if not items:
            self.status.config(text="播放清單是空的")
            return
        entries = []
        for p in items:
            m = self.pl_meta(p)
            entries.append({"path": p, "title": m["title"], "dur": m.get("dur")})
        name = "播放清單 " + time.strftime("%Y-%m-%d %H:%M")
        self.fav_change(lambda: self.fav_group().append(
            {"type": "playlist", "name": name, "items": entries}))
        self.status.config(text=f"已把播放清單（{len(items)} 部）存到收藏的「{FAV_DEFAULT}」：{name}")

    def pl_play(self, p):
        if not is_stream(p) and not os.path.isfile(p):
            messagebox.showinfo("找不到檔案", f"這部影片可能被搬走或刪掉了：\n{p}")
            return
        if p == self.path:
            return
        self.open_file(p)

    def pl_reshuffle(self):
        """重新洗牌：目前這部排第一個，其他隨機排"""
        rest = [p for p in self.pl["items"] if p != self.path]
        random.shuffle(rest)
        self.shuffle_order = ([self.path] if self.path in self.pl["items"] else []) + rest

    def pl_order(self):
        """播放順序：平常照清單；打開隨機時照洗好的順序
        （清單改過的話：拿掉的刪掉，新加的隨機插在目前這部後面）"""
        items = self.pl["items"]
        if not self.pl.get("shuffle"):
            return items
        have = set(items)
        order = [p for p in self.shuffle_order if p in have]
        seen = set(order)
        new = [p for p in items if p not in seen]
        if new:
            random.shuffle(new)
            start = order.index(self.path) + 1 if self.path in order else 0
            for p in new:
                order.insert(random.randint(start, len(order)), p)
        self.shuffle_order = order
        return order

    def pl_next(self, cur, wrap):
        items = self.pl_order()
        if cur not in items:
            return None
        i = items.index(cur)
        if i + 1 < len(items):
            return items[i + 1]
        return items[0] if wrap else None

    def pl_neighbor(self, d):
        """播放清單裡的上一部（d=-1）/ 下一部（d=1）；清單循環時頭尾相接，找不到的檔案跳過
        （打開隨機時照隨機順序）"""
        items = self.pl_order()
        cur = self.path
        if cur not in items or len(items) < 2:
            return None
        wrap = self.pl["loop"] == "all"
        i = items.index(cur)
        for _ in range(len(items) - 1):
            i += d
            if not 0 <= i < len(items):
                if not wrap:
                    return None
                i %= len(items)
            p = items[i]
            if is_stream(p) or os.path.isfile(p):
                return p
        return None

    def pl_step(self, d):
        """上一部 / 下一部按鈕"""
        if not self.path:
            self.need_file()
            return
        p = self.pl_neighbor(d)
        if not p:
            self.status.config(text="已經是第一部了" if d < 0 else "已經是最後一部了")
            return
        self.pl_play(p)

    def update_track_buttons(self):
        """沒有上一部 / 下一部時，按鈕變灰"""
        for btn, d in ((self.prev_btn, -1), (self.next_btn, 1)):
            st = "normal" if self.path and self.pl_neighbor(d) else "disabled"
            if getattr(btn, "_st", None) != st:
                btn._st = st
                btn.configure(state=st)

    def pl_shown(self):
        return self.pl_panel is not None and self.pl_panel.shown

    def pl_toggle_panel(self):
        if self.pl_shown() and self.pl_panel.pinned:
            self.pl_panel.hide()
            return
        if self.pl_panel is None:
            self.pl_panel = PlaylistPanel(self)
        self.pl_panel.show(pinned=True)

    def pl_tick(self):
        """滑鼠靠近影片畫面右側：滑出播放清單"""
        fg = self.is_foreground()
        if self.pl_shown():
            self.pl_panel.tick(fg)
            return
        if not self.settings["pl_edge"] or not fg or self.root.state() == "iconic":
            return
        v, S = self.video, self.S
        px, py = self.root.winfo_pointerxy()
        x1 = v.winfo_rootx() + v.winfo_width()
        y0 = v.winfo_rooty()
        if x1 - 18 * S <= px < x1 and y0 <= py < y0 + v.winfo_height():
            if self.pl_panel is None:
                self.pl_panel = PlaylistPanel(self)
            self.pl_panel.show(pinned=False)

    def alt_w(self):
        """Alt+W：有下一部就關掉目前這部、改播下一部；鎖定時只跳下一部，不從清單移除"""
        cur = self.path
        if not cur:
            return
        if not self.mod("playlist"):
            self.close_media()
            return
        nxt = self.pl_next(cur, self.pl["loop"] == "all")
        if nxt == cur:
            nxt = None
        if self.pl["lock"]:
            if nxt:
                self.pl_play(nxt)
            else:
                self.status.config(text="鎖定中：已經是播放清單最後一部，停在這裡")
            return
        if nxt:
            self.pl_play(nxt)
        else:
            self.close_media()
        if self.path == cur:
            return            # 被取消了（例如還在匯出時按了「否」）
        if cur in self.pl["items"]:
            self.pl_change([p for p in self.pl["items"] if p != cur],
                           "已關閉並從播放清單移除" + ("，改播下一部" if nxt else ""))

    def on_media_end(self):
        """播到最後：單部循環就重播；開了自動播放就播下一部"""
        self.remember_pos()          # 看完了：拿掉續播紀錄
        if not self.mod("playlist"):
            return
        loop = self.pl["loop"]
        if loop == "one":
            self.seek_to(0)
            self.mpv.pause = False
            return
        if not self.pl["auto"]:
            return
        nxt = self.pl_next(self.path, loop == "all")
        if nxt == self.path and nxt:
            self.seek_to(0)
            self.mpv.pause = False
        elif nxt:
            self.status.config(text="播完了，自動播下一部")
            self.pl_play(nxt)

    def open_folder(self):
        """開啟資料夾：裡面的影片全部加進播放清單（沒在播就從第一部開始播）"""
        start = self.settings.get("last_open_dir") or None
        folder = filedialog.askdirectory(
            title="選擇資料夾（裡面的影片會全部加進播放清單）",
            initialdir=start if start and os.path.isdir(start) else None, mustexist=True)
        self.root.focus_set()
        if not folder:
            return
        self.settings["last_open_dir"] = os.path.abspath(folder)
        self.save_settings()
        self.open_many([folder], play=not self.path)

    def open_many(self, paths, play=True):
        """一次開啟好幾個：全部排進播放清單，播第一個（play=False：只加進清單）"""
        out = []
        for p in paths:
            p = p.strip().strip('"')
            if not p:
                continue
            if is_stream(p):
                out.append(p)
            elif os.path.isdir(p):
                exts = {e.lstrip("*") for e in VIDEO_TYPES[0][1].split() + VIDEO_TYPES[1][1].split()}
                try:
                    names = sorted(os.listdir(p), key=natural_key)
                except OSError:
                    names = []
                for name in names:
                    f = os.path.join(p, name)
                    if os.path.isfile(f) and os.path.splitext(name)[1].lower() in exts:
                        out.append(os.path.abspath(f))
            elif os.path.isfile(p):
                out.append(os.path.abspath(p))
        if not out:
            if any(os.path.isdir(p.strip().strip('"')) for p in paths):
                self.status.config(text="這個資料夾裡沒有影片或音樂檔")
            return
        if not play and not self.mod("playlist"):
            play = True      # 清單功能關掉時，拖進來就直接播
        self.pl_add(out)
        if not play:
            self.status.config(text=f"已加入播放清單 {len(out)} 部（目前這部繼續播）")
            return
        if len(out) > 1:
            self.status.config(text=f"已把 {len(out)} 部影片加進播放清單")
        if out[0] != self.path:
            self.open_file(out[0])

    def setup_drop(self):
        """可以從檔案總管把影片拖進視窗"""
        try:
            from tkinterdnd2 import TkinterDnD, DND_FILES, DND_TEXT
            TkinterDnD._require(self.root)
        except Exception:
            return
        for w in (self.video_wrap, self.video, self.controls, self.topbar):
            try:
                w.drop_target_register(DND_FILES, DND_TEXT)
                w.dnd_bind("<<Drop>>", self.on_drop)
            except Exception:
                pass

    def on_drop(self, e):
        data = str(e.data or "")
        try:
            parts = list(self.root.tk.splitlist(data))
        except tk.TclError:
            parts = []
        paths = []
        for part in parts:
            paths += [s for s in str(part).splitlines() if s.strip()]
        # 備用拆法：{有空白的路徑} 一般路徑 …（看哪一種拆出來的檔案比較多）
        alt = [a or b for a, b in re.findall(r"\{([^}]*)\}|(\S+)", data)]
        ok = lambda lst: sum(1 for x in lst if os.path.exists(x) or is_stream(x))  # noqa: E731
        if ok(alt) > ok(paths):
            paths = alt
        self.root.after(10, lambda: self.drop_paths(paths))
        return e.action

    def drop_paths(self, paths):
        """拖進來的東西：字幕檔載入到影片，其他的當影片開"""
        exts = {x.lstrip("*") for x in SUB_TYPES[0][1].split()}
        paths = [p.strip().strip('"') for p in paths]
        subs = [p for p in paths if os.path.splitext(p)[1].lower() in exts and os.path.isfile(p)]
        rest = [p for p in paths if p and p not in subs]
        old = self.path
        if rest:
            # 正在播影片：只排進播放清單；沒在播：直接播第一部
            self.open_many(rest, play=not self.path)
        if subs:
            self.drop_subs(subs, "；影片已加入播放清單" if rest and old and self.path == old else "")

    # ================= 收藏 =================
    def fav_group(self, name=FAV_DEFAULT):
        for g in self.fav["groups"]:
            if g.get("name") == name:
                return g["items"]
        self.fav["groups"].insert(0, {"name": name, "items": []})
        return self.fav["groups"][0]["items"]

    def fav_find(self, p):
        return [(g, it) for g in self.fav["groups"] for it in g["items"]
                if it.get("type") == "video" and it.get("path") == p]

    def fav_save(self):
        try:
            save_json(FAVORITES_FILE, self.fav)
        except OSError as e:
            messagebox.showerror("收藏存檔失敗", str(e))

    def fav_toggle(self, p=None):
        p = p or self.path
        if not p:
            self.need_file()
            return
        if self.fav_find(p):
            def remove():
                for g, it in self.fav_find(p):
                    g["items"].remove(it)
            self.fav_change(remove, "已從收藏移除")
        else:
            self.fav_change(lambda: self.fav_group().append(self.fav_entry(p)),
                            f"已加入收藏（{FAV_DEFAULT}）")

    def fav_entry(self, p):
        m = self.pl_meta(p)
        return {"type": "video", "path": p, "title": m["title"],
                "dur": m.get("dur") or (self.prop("duration") if p == self.path else None)}

    def fav_paths(self):
        out = set()
        for g in self.fav["groups"]:
            for it in g["items"]:
                if it.get("type") == "playlist":
                    out |= {k.get("path") for k in it.get("items") or []}
                else:
                    out.add(it.get("path"))
        return out

    def fav_change(self, fn, status=None):
        """改收藏（會記下來，可以按「上一步」復原）"""
        self.fav_undo_stack.append(copy.deepcopy(self.fav))
        del self.fav_undo_stack[:-UNDO_MAX]
        self.fav_redo_stack.clear()
        fn()
        self.fav_after(status)

    def fav_after(self, status=None):
        self.fav_save()
        self.update_fav_button()
        self.fav_redraw()
        if status:
            self.status.config(text=status)

    def fav_undo(self):
        if not self.fav_undo_stack:
            self.status.config(text="收藏：沒有可以復原的步驟")
            return
        self.fav_redo_stack.append(copy.deepcopy(self.fav))
        self.fav = self.fav_undo_stack.pop()
        self.fav_after("收藏：回到上一步")

    def fav_redo(self):
        if not self.fav_redo_stack:
            self.status.config(text="收藏：沒有可以重做的步驟")
            return
        self.fav_undo_stack.append(copy.deepcopy(self.fav))
        self.fav = self.fav_redo_stack.pop()
        self.fav_after("收藏：重做下一步")

    def fav_redraw(self):
        if self.fav_win is not None and self.fav_win.shown():
            self.fav_win.refresh()

    def fav_open(self):
        """收藏清單鈕：按一下打開，再按一下關閉"""
        if self.fav_win is None:
            self.fav_win = FavWindow(self)
        elif self.fav_win.shown():
            self.fav_win.close()
        else:
            self.fav_win.show()
        self.root.after(50, self.update_list_buttons)

    def update_list_buttons(self):
        """收藏清單 / 播放清單打開時，按鈕變亮色；關掉就變回原色"""
        self.update_track_buttons()
        for btn, on in ((self.favlist_btn, self.fav_win is not None and self.fav_win.shown()),
                        (self.pl_btn, self.pl_shown())):
            kind = "btn_primary" if on else "btn"
            if getattr(btn, "_lit", None) != kind:
                btn._lit = kind
                btn.configure(**style(kind),
                              font=FONTS["b" if on else "ui"])

    def fav_add_paths(self, paths, group):
        """從播放清單面板拖進收藏（同一組已經有的就不重複加）"""
        have = {it.get("path") for it in self.fav_group(group) if it.get("type") == "video"}
        new = [p for p in paths if p not in have]
        if not new:
            self.status.config(text=f"「{group}」裡已經有了")
            return
        self.fav_change(lambda: self.fav_group(group).extend(self.fav_entry(p) for p in new),
                        f"已把 {len(new)} 部加進收藏「{group}」")

    def fav_play_single(self, p):
        """收藏裡的單一影片：播放清單換成只有這一部（按「上一步」可以換回原本的）"""
        if not is_stream(p) and not os.path.isfile(p):
            self.pl_play(p)       # 會跳「找不到檔案」
            return
        self.pl_change([p], "播放清單換成這一部（播放清單的「上一步」可以換回原本的）")
        self.pl_need_info(p)
        self.pl_play(p)

    def fav_play_many(self, paths):
        """收藏裡多選後按播放：加到目前播放清單的後面，播選到的第一部"""
        paths = [p for i, p in enumerate(paths) if p and p not in paths[:i]]
        if not paths:
            return
        self.pl_add(paths)
        self.status.config(text=f"已把 {len(paths)} 部加進播放清單")
        first = next((p for p in paths if is_stream(p) or os.path.isfile(p)), None)
        if first:
            self.pl_play(first)

    def fav_load_playlist(self, it, start=0):
        """收藏的播放清單 → 變成目前的播放清單，從第 start 部開始播（按「上一步」可以換回原本的）"""
        kids = it.get("items") or []
        paths = []
        for k in kids:
            p = k.get("path")
            if not p or p in paths:
                continue
            paths.append(p)
            m = self.pl["meta"].setdefault(p, {})
            if k.get("title") and not m.get("title"):
                m["title"] = k["title"]
            if k.get("dur") and not m.get("dur"):
                m["dur"] = k["dur"]
        if not paths:
            return
        self.pl_change(paths, f"已載入播放清單「{it.get('name')}」（{len(paths)} 部）")
        for p in paths:
            self.pl_need_info(p)
        if self.pl_panel is None or not self.pl_panel.shown:
            self.pl_toggle_panel()
        kids = [k.get("path") for k in kids]
        want = kids[start] if 0 <= start < len(kids) else paths[0]
        order = paths[paths.index(want):] + paths[:paths.index(want)] if want in paths else paths
        first = next((p for p in order if is_stream(p) or os.path.isfile(p)), None)
        if first:
            self.pl_play(first)

    def update_fav_button(self):
        if not hasattr(self, "fav_btn"):
            return
        on = bool(self.path and self.fav_find(self.path))
        self.fav_btn.configure(text="★" if on else "☆",
                               state="normal" if self.path else "disabled",
                               **style("btn_primary" if on else "btn"))


class ExtraPart:
    """主畫面：給外掛補上的功能（沒有外掛時是空的）"""


class XuanFrame(UpdatePart, KeysPart, OpenPart, PlayPart, ViewPart,
                CanvasPart, MarksPart, ExportPart, PlaylistPart, ExtraPart):
    """主畫面。功能分在幾個分部類別裡（*Part），這裡放啟動、版面、定時更新、關閉"""

    def __init__(self, root):
        self.root = root
        self.S = max(1.0, root.winfo_fpixels("1i") / 96)  # 螢幕縮放比例（125% = 1.25）
        self.q = queue.Queue()          # 背景執行緒 → 主畫面 的訊息
        self.settings = load_settings()
        apply_fonts(self.settings["ui_font"], self.settings["ui_size"])
        set_theme(self.settings["theme"], self.settings["custom_theme"])
        self.path = None                # 目前影片的路徑
        self.key = None                 # 書籤用的影片身分證
        self.loading_since = None       # 影片開始讀取的時間
        self.loaded = False             # 影片資訊（章節、字幕）載入了沒
        self.media = None               # 目前影片的畫面資訊（第一次用到才去問 mpv）
        self.site_marks = []            # 影片本身的章節
        self.sub_choice = None          # 使用者選的字幕：None = 自動、"off" = 關掉、或 (lang, url)
        self.last_sub_id = None
        self.pending_subs = None        # 跟影片一起拖進來的字幕：(影片, [檔案])，影片開好再載入
        self.pan_drag = None            # 放大時拖曳移動畫面：(起點 x, y, 原本的 pan x, y)
        self.clip_a = None
        self.clip_b = None
        self.seek_step = dict(SEEK_STEPS).get(self.settings["seek_step"], 5.0)
        self.busy = False
        self.proc = None                # 正在跑的 FFmpeg
        self.job_out = None             # 正在產生的輸出檔
        self.cancelled = False
        self.fullscreen = False
        self.fs_bar = None              # 全螢幕工具列
        self.bm_win = None              # 書籤清單視窗（只會開一個）
        self.sub_win = None             # 字幕列表視窗
        self.sub_cue_cache = {}         # (影片, 字幕來源) → 讀好的字幕
        self.bm_refresh = None
        self.env = {}                   # 環境檢查結果
        self.updates = []               # 有新版的項目（線上更新）
        self.update_errors = []
        self._last_preview = 0.0
        self._tick_n = 0
        self._awake_until = 0           # 這個 tick 之前都算「有在動」，畫面照常每 50ms 更新
        self._tick_pos = None
        self._gc_full_at = 100          # 開好 5 秒後先完整清一次
        for ev in ("<KeyPress>", "<ButtonPress>", "<MouseWheel>"):
            self.root.bind_all(ev, self.poke, add="+")
        self._bar_mode = "determinate"
        self.mpv_errors = deque(maxlen=30)
        self.bookmarks = self.load_bookmarks()
        self.sub_memory = self.load_sub_memory()   # 每部影片載入過的字幕檔：{影片身分證: {files, pick, t}}
        self.resume = self.load_resume()   # 續播：{影片身分證: {pos, dur, t}}
        self.resume_done = False           # 這部影片檢查過續播了沒
        self.view = dict(VIEW_DEFAULT)     # 畫面調整（見 VIEW_DEFAULT）
        self.view_dlg = None               # 畫面調整的小視窗
        self.canvas_dlg = None             # 擴展畫布的小視窗
        self.canvas_preview = False        # 播放畫面上預覽擴展畫布
        self.info_dlg = None               # 影音資訊的小視窗（按鈕是開關）
        self._vf_now = ""                  # 目前套用的濾鏡（翻轉、擴展畫布的預覽）
        self.pv_cache = {}                 # 時間軸預覽圖：時間 → 圖片（只有目前這部）
        self.pv_want = None                # 背景要做的預覽圖：(影片, 路徑, 時間, 濾鏡)
        self.pv_event = threading.Event()
        self.pv_tip = None
        threading.Thread(target=self.preview_worker, daemon=True).start()
        self.crop = None                   # 框選範圍：(x, y, 寬, 高)，影片的像素
        self.crop_mode = False             # 框選中（畫面上有遮罩）
        self.crop_drag = None
        self.crop_mouse = None
        self.crop_last = None
        self.crop_bar = None
        self.crop_catch = None
        self.crop_ratio, self.crop_ratio_name = None, "自由"
        self.crop_rot = 0
        self._layout_w = 0
        os.makedirs(CACHE_DIR, exist_ok=True)
        clean_cache_dir()

        root.title(f"XuanFrame {APP_VERSION}")
        root.geometry("1180x800")
        root.minsize(640, 480)

        self.pl_init()
        self.build_ui()
        self.bind_keys()
        install_ime_fix(root)
        self.setup_drop()
        root.update()  # 先讓視窗出現，才拿得到影片區的視窗編號
        titlebar_theme(root)

        cache = "1024MiB"
        self.mpv = mpv.MPV(
            wid=str(self.video.winfo_id()),
            hwdec="auto-safe",             # 能用顯示卡解碼就用，省 CPU
            keep_open="yes",
            input_default_bindings=False,
            input_vo_keyboard=True,
            osd_level=1,
            ytdl=False,
            # Windows 開了 HDR 時，mpv 預設會自己把畫面轉成 HDR 輸出，亮度跟其他播放器
            # 不一樣（偏亮、偏濃）。關掉後照一般亮度送給 Windows，由 Windows 配合螢幕
            target_colorspace_hint="no",
            # 新式的 flip 送畫面方式，在開了 HDR 的螢幕上會被 Windows 調錯顏色
            # （黑色變灰、整體偏亮偏暖）。改用傳統方式，沒開 HDR 的電腦看不出差別
            d3d11_flip="no",
            drag_and_drop="no",            # 拖檔案進來由程式處理（排進播放清單）
            window_dragging="no",          # 按住左鍵拖曳是拿來移動放大的畫面，不要讓 mpv 當成拖視窗
            cache="no",
            cache_on_disk=True,            # 快取放硬碟，不吃記憶體
            demuxer_cache_dir=CACHE_DIR,
            demuxer_max_bytes=cache,
            demuxer_max_back_bytes=cache,
            cache_secs=NORMAL_CACHE_SECS,
            volume_max=VOLUME_MAX,
            secondary_sub_ass_override="no",   # 第二字幕保留移動、顏色效果
            log_handler=self.on_mpv_log,
            loglevel="error",
        )
        self.apply_mpv_settings()
        self.set_volume(self.settings["volume"])
        self.bind_mpv_keys()
        self.relayout(force=True)
        self.set_job(None)
        self.update_media_controls()      # 還沒開影片：「匯出」先不能按
        self.update_chips()
        self.update_fav_button()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(1200, self.startup_check)
        if self.settings.get("always_on_top"):
            self.apply_topmost()
        self.tick()

    def on_mpv_log(self, level, component, message):
        self.mpv_errors.append(f"[{component}] {message.strip()}")

    # ================= 設定 =================
    def mod(self, name):
        """這個功能模組有沒有開"""
        return self.settings["modules"].get(name, True)

    def save_settings(self):
        try:
            save_json(SETTINGS_FILE, self.settings)
        except OSError:
            pass

    def open_settings(self):
        SettingsDialog(self)

    def apply_settings(self, s):
        old = self.settings
        # 擴展畫布的數值在它自己的小視窗改（設定視窗開著時也可能改了）：用最新的
        s["canvas"], s["canvas_files"] = old["canvas"], old["canvas_files"]
        self.settings = s
        self.save_settings()
        if (old.get("ui_font"), old.get("ui_size")) != (s["ui_font"], s["ui_size"]):
            apply_fonts(s["ui_font"], s["ui_size"])
        if old.get("theme") != s.get("theme") or \
                s["theme"] == CUSTOM_THEME and old.get("custom_theme") != s["custom_theme"]:
            self.apply_theme()
        if not self.fullscreen:
            self.apply_topmost()
        self.apply_mpv_settings()
        if old.get("hotkeys") != s.get("hotkeys"):
            self.apply_hotkeys()
        self.relayout(force=True)
        self.timeline.redraw()
        if not self.mod("bookmark") and self.bm_win is not None and self.bm_win.winfo_exists():
            self.bm_win.destroy()
        if not self.mod("playlist") and self.pl_shown():
            self.pl_panel.hide()
        if not self.mod("subtitle"):
            self.set_sub_off(remember=False)
        elif old["modules"].get("subtitle") is False or old["sub_langs"] != s["sub_langs"] \
                or old.get("sub_auto") != s.get("sub_auto"):
            if self.loaded and self.sub_choice is None:
                self.auto_select_sub()
        self.update_sub_dm_parts()
        self.update_video_parts()
        self.update_clip_parts()
        if not self.mod("canvas"):
            if self.canvas_preview:
                self.set_canvas_preview(False)
            if self.canvas_dlg is not None and self.canvas_dlg.winfo_exists():
                self.canvas_dlg.destroy()
        self.update_chips()
        self.update_update_hint()
        self.shot_chip.configure(text=s["screenshot_format"].upper())
        self.status.config(text="設定已儲存")

    def apply_mpv_settings(self):
        s = self.settings
        for name, value in (("screenshot_jpeg_quality", int(s["jpg_quality"])),
                            ("sub_scale", s["sub_scale"] / 100),
                            ("sub_pos", int(s["sub_pos"])),
                            ("sub_margin_y", SUB_MARGIN_Y),
                            # 字幕外觀（純文字字幕；開了「也套用到 ASS」才蓋過 ASS 自己的樣式）
                            ("sub_font", s["sub_font"] or "sans-serif"),
                            ("sub_bold", bool(s["sub_bold"])),
                            ("sub_color", dict(SUB_COLORS)[s["sub_color"]]),
                            ("sub_border_size", float(s["sub_border"])),
                            ("sub_border_style", "background-box" if s["sub_bg"]
                             else "outline-and-shadow"),
                            ("sub_back_color", f"#{round(int(s['sub_bg_alpha']) * 2.55):02X}000000"),
                            ("sub_ass_override", "force" if s["sub_ass_force"] else "scale"),
                            # 影片下方留空：影片往上縮，字幕可以放進空出來的黑邊
                            ("video_margin_ratio_bottom", int(s["video_margin"]) / 100),
                            ("sub_ass_use_margins", int(s["video_margin"]) > 0)):
            try:
                setattr(self.mpv, name, value)
            except Exception:
                pass

    # ================= 介面 =================
    def w(self, widget, kind, on="card"):
        """套用主題色，並記下來（換主題時重新上色）"""
        styled(widget, kind, on)
        self.reg.append((widget, kind, on))
        return widget

    def apply_theme(self):
        set_theme(self.settings["theme"], self.settings["custom_theme"])
        self.root.configure(fg_color=T["bg"])
        titlebar_theme(self.root)
        for widget, kind, on in self.reg:
            try:
                if widget.winfo_exists():
                    styled(widget, kind, on)
            except tk.TclError:
                pass
        self.timeline.configure(bg=T["card"])
        self.timeline.redraw()
        self.update_volume_label()
        self.idle_job()
        self.update_fav_button()
        for b in (self.favlist_btn, self.pl_btn):
            b._lit = None             # 換主題後重新上「打開 / 關閉」的顏色
        if getattr(self, "info_btn", None) is not None:
            self.info_btn._lit = None
            self.info_btn_color()
        if getattr(self, "view_btn", None) is not None:
            self.view_btn._lit = self.view_active()
            styled(self.view_btn, "btn_primary" if self.view_btn._lit else "btn")
        if self.fav_win is not None:
            was = self.fav_win.shown()
            self.fav_win.destroy()
            self.fav_win = None
            if was:
                self.fav_open()
        if self.sub_win is not None and self.sub_win.alive():
            self.sub_win.close()          # 換主題：用新顏色重開
            self.sub_win = SubListWindow(self)
        if self.pl_panel is not None:
            pinned = self.pl_panel.shown and self.pl_panel.pinned
            self.pl_panel.destroy()
            self.pl_panel = None
            if pinned:
                self.pl_toggle_panel()
        dlg = self.canvas_dlg
        if dlg is not None and dlg.winfo_exists():    # 擴展畫布：用新顏色重開，選的資料夾等照舊
            keep = dlg.keep_state()
            dlg.destroy()
            self.canvas_dlg = CanvasDialog(self)
            self.canvas_dlg.restore_state(keep)
        if self.crop_bar is not None:         # 框選的工具列也換新顏色
            self.crop_bar.destroy()
            self.crop_bar = CropBar(self)
        if self.pv_tip is not None:
            self.pv_tip.hide()

    def button(self, parent, text, cmd, kind="btn", width=0, on="card", height=32, font=None):
        def run():
            cmd()
            self.root.focus_set()  # 按完把焦點還給主視窗，快捷鍵才不會失效
        b = ctk.CTkButton(parent, text=text, command=run, width=width or 28, height=height,
                          corner_radius=10,
                          font=font or FONTS["b" if kind == "btn_primary" else "ui"])
        return self.w(b, kind, on)

    def label(self, parent, text, kind="label", font=None, on="card", **kw):
        return self.w(ctk.CTkLabel(parent, text=text, font=font or FONTS["ui"], **kw), kind, on)

    def frame(self, parent, on="card"):
        f = ctk.CTkFrame(parent, corner_radius=0, border_width=0)
        return self.w(f, "in_card" if on == "card" else "in_bg", on)

    def option(self, parent, values, value, command, width):
        o = ctk.CTkOptionMenu(parent, values=values, command=command, width=width, height=32,
                              corner_radius=10, font=FONTS["ui"], dropdown_font=FONTS["ui"],
                              dynamic_resizing=False)
        self.w(o, "option")
        o.set(value)
        fit_option(o, width)
        return o

    def module_card(self, title, icon, module=None, pinned=False):
        """一個功能模組 = 一張圓角卡片（視窗變窄時整張換到下一排）
        pinned=True：固定放在最前面（清單卡），其他卡片照順序排在後面"""
        holder = self.w(tk.Frame(self.btn_area, bd=0, highlightthickness=0), "tkbg")
        card = self.w(ctk.CTkFrame(holder, corner_radius=12, border_width=1), "card", on="bg")
        card.pack(fill="both", expand=True)
        # 小標題放在卡片左邊（跟按鈕同一行），比較不佔高度，影片畫面才夠大
        self.card_title = self.label(card, f"{icon} {title}", kind="muted", font=FONTS["head"])
        self.card_title.pack(side="left", padx=(12, 8), pady=8)
        body = self.frame(card)
        body.pack(side="left", fill="both", expand=True, padx=(0, 10), pady=8)
        self.groups.append((holder, module, pinned))
        return body

    def build_ui(self):
        S = self.S
        root = self.root
        root.configure(fg_color=T["bg"])
        self.reg = []
        P = 14   # 視窗邊緣留白

        # ---- 頂部：程式名稱、目前影片、小標籤 ----
        self.topbar = self.frame(root, on="bg")
        self.topbar.pack(side="top", fill="x", padx=P + 2, pady=(10, 6))
        self.label(self.topbar, "●", kind="accent", font=FONTS["title"], on="bg").pack(
            side="left")
        self.label(self.topbar, " XuanFrame", font=FONTS["title"], on="bg").pack(side="left")
        self.title_label = self.label(self.topbar, "", kind="muted", on="bg", anchor="w")
        self.title_label.pack(side="left", padx=(14, 0), fill="x", expand=True)
        self.chips = {}
        chips = []
        for key, kind in chips:
            c = self.w(ctk.CTkLabel(self.topbar, text="", font=FONTS["head"], corner_radius=10,
                                    height=24, padx=10), kind, on="bg")
            self.chips[key] = c

        # ---- 下方控制區（先放，影片區才會填滿剩下的空間）----
        self.controls = self.frame(root, on="bg")
        self.controls.pack(side="bottom", fill="x", padx=P, pady=(0, 6))

        # ---- 影片畫面 ----
        self.video_wrap = self.w(tk.Frame(root, bd=0, highlightthickness=0), "tkbg")
        self.video_wrap.pack(side="top", fill="both", expand=True, padx=int(P * S))
        self.video = tk.Frame(self.video_wrap, bg="black")
        self.video.pack(fill="both", expand=True)
        # 滑鼠在影片上滾動：Windows 把滾輪送到這個框（不是播放核心），在這裡接
        # 一般滾輪調音量；按住 Ctrl 對著滑鼠放大 / 縮小影片
        self.video.bind("<MouseWheel>", self.video_wheel)
        self.video.bind("<Control-MouseWheel>", self.video_wheel)
        # 點擊也是送到這個框：放大後按住左鍵拖曳移動畫面、雙擊全螢幕
        self.video.bind("<ButtonPress-1>", lambda e: self.pan_start({"x": e.x, "y": e.y}, poll=False))
        self.video.bind("<B1-Motion>", lambda e: self.pan_move(e.x, e.y))
        self.video.bind("<ButtonRelease-1>", lambda e: self.pan_end())
        self.video.bind("<Double-Button-1>", lambda e: self.path and self.toggle_fullscreen())

        # ---- 時間軸卡片 + 右邊的狀態卡片 ----
        mid = self.frame(self.controls, on="bg")
        mid.pack(fill="x", pady=(10, 0))
        tl_card = self.w(ctk.CTkFrame(mid, corner_radius=14, border_width=1), "card", on="bg")
        tl_card.pack(side="left", fill="both", expand=True)
        self.timeline = Timeline(tl_card, self, T["card"], S)
        self.timeline.pack(fill="x", expand=True, padx=int(10 * S), pady=int(6 * S))

        side = self.w(ctk.CTkFrame(mid, corner_radius=14, border_width=1, width=290), "card",
                      on="bg")
        side.pack(side="left", fill="y", padx=(10, 0))
        self.mid, self.tl_card, self.side_card = mid, tl_card, side
        self._side_below = False
        tr = self.frame(side)
        tr.pack(fill="x", padx=14, pady=(8, 0))
        self.clock = self.label(tr, "00:00:00.000", font=FONTS["clock"], anchor="w")
        self.clock.pack(side="left")
        self.dur_label = self.label(tr, "/ 00:00:00.000", kind="muted", font=FONTS["mono_s"],
                                    anchor="sw")
        self.dur_label.pack(side="left", padx=(8, 0), pady=(8, 0))
        self.zoom_label = self.label(tr, "×1.0", kind="accent", font=FONTS["mono_s"],
                                     anchor="sw")
        self.zoom_label.pack(side="left", padx=(10, 0), pady=(8, 0))
        fs = self.button(tr, "⛶", lambda: self.toggle_fullscreen(True), "btn_primary",
                         width=40, height=32, font=FONTS["seek"])
        fs.pack(side="left", padx=(10, 0), pady=(4, 0))
        self.tip(fs, lambda: f"全螢幕（{self.kname('fullscreen')} 或雙擊畫面，Esc 離開）")
        # 第二行：跳到某個時間、時間軸縮放
        zr = self.frame(side)
        zr.pack(fill="x", padx=12, pady=(6, 10))
        self.label(zr, "⇥ 跳到", kind="muted", font=FONTS["head"]).pack(side="left",
                                                                     padx=(2, 6))
        self.jump_entry = self.w(ctk.CTkEntry(zr, width=128, height=32, corner_radius=10,
                                              font=FONTS["ui"],
                                              placeholder_text="時.分.秒.毫秒"), "entry")
        self.jump_entry.pack(side="left", padx=(0, 5))
        self.jump_entry.bind("<Return>", lambda e: self.jump())
        self.jump_entry.bind("<Escape>", lambda e: self.root.focus_set())
        self.button(zr, "Go", self.jump, width=40).pack(side="left", padx=(0, 12))
        self.button(zr, "－", lambda: self.timeline.zoom(2), width=34).pack(side="left",
                                                                          padx=(0, 4))
        self.button(zr, "＋", lambda: self.timeline.zoom(0.5), width=34).pack(side="left",
                                                                            padx=(0, 4))
        self.button(zr, "全部", self.timeline.zoom_all, width=46).pack(side="left")

        # ---- 最下面一排（位置固定，不會被功能卡片擋到）：狀態文字｜工作進度｜設定 ----
        bottom = self.frame(self.controls, on="bg")
        bottom.pack(side="bottom", fill="x", pady=(8, 0))
        self.settings_btn = self.button(bottom, "⚙ 設定", self.open_settings, width=80,
                                        on="bg")
        self.settings_btn.pack(side="right")
        self.help_btn = self.button(bottom, "？ 說明", self.open_help, width=70, on="bg")
        self.help_btn.pack(side="right", padx=(0, 6))
        self.tip(self.help_btn, lambda: f"使用說明（{self.kname('help')}）")
        # 設定按鈕右上角的小紅點：有東西可以更新時出現
        d = int(9 * S)
        self.update_dot = tk.Canvas(bottom, width=d, height=d, highlightthickness=0, bd=0,
                                    bg=T["so"])
        self.update_dot.create_oval(0, 0, d - 1, d - 1, fill="#e5484d", outline="")
        self.job_cancel = self.w(ctk.CTkButton(bottom, text="✕", width=26, height=26,
                                               corner_radius=13, font=FONTS["small"],
                                               command=self.cancel_click), "btn_ghost", on="bg")
        self.job_cancel.pack(side="right", padx=(4, 14))
        self.job_bar = self.w(ctk.CTkProgressBar(bottom, height=8, corner_radius=4, width=140),
                              "progress", on="bg")
        self.job_bar.pack(side="right", padx=(6, 0))
        self.job_label = self.label(bottom, "就緒", kind="muted", font=FONTS["small"],
                                    width=110, anchor="e", on="bg")
        self.job_label.pack(side="right")
        self.status = self.w(tk.Label(bottom, text="按「開啟」選影片，或把影片拖到程式圖示上",
                                      anchor="w", font=FONTS["tk9"], bd=0), "tkstatus")
        self.status.pack(side="left", fill="x", expand=True)

        # ---- 功能卡片（依照視窗寬度自動排成一排或好幾排）----
        self.btn_area = self.w(tk.Frame(self.controls, height=60, bd=0, highlightthickness=0),
                               "tkbg")
        self.btn_area.pack(fill="x", pady=(10, 0))
        self.btn_area.bind("<Configure>", self.relayout)
        self.groups = []

        # ---- 播放列（固定在時間軸下面）：左邊「開啟檔案 ▾」、速度、音量，正中間播放鍵，
        #      右邊清單（收藏、播放清單） ----
        pbar = self.w(ctk.CTkFrame(self.controls, corner_radius=14, border_width=1), "card",
                      on="bg")
        pbar.pack(fill="x", pady=(10, 0), before=self.btn_area)
        self.play_row = prow = CenterRow(pbar, paint=self.w, spread=True)
        prow.frame.pack(fill="x", padx=12, pady=8)
        # 左邊分兩小組（用 tk 的框：CTk 的框用 place 時會把位置再乘一次螢幕縮放）
        self.vid_box = g = self.w(tk.Frame(prow.left, bd=0, highlightthickness=0), "tkcard")
        self.open_btn = self.button(g, "開啟檔案", self.open_file)
        self.tip(self.open_btn, lambda: f"選影片（{self.kname('open')}），也可以把影片拖進來")
        self.recent_btn = self.button(g, "▾", self.popup_recent, width=28)
        self.tip(self.recent_btn, "開啟資料夾、最近開啟")
        self.recent_menu = ui_menu(self.root)
        self.video_parts = [(self.open_btn, None), (self.recent_btn, "menu")]
        self.update_video_parts()

        # 大小分三級：播放最大、快轉第二、上一部 / 下一部最小，各組之間留空隙
        g = prow.center
        self.prev_btn = self.button(g, "⏮", lambda: self.pl_step(-1), width=32, height=28,
                                    font=FONTS["track"])
        self.prev_btn.pack(side="left", padx=(0, 14))
        self.tip(self.prev_btn, lambda: f"上一部（{self.kname('prev')}）")
        self.back_btn = self.button(g, "⏪", lambda: self.seek(-self.seek_step), width=42,
                                    height=34, font=FONTS["seek"])
        self.back_btn.pack(side="left", padx=(0, 10))
        self.play_btn = self.button(g, "", self.toggle_pause, "btn_primary", width=60,
                                    height=42, font=FONTS["play"])
        set_play_icon(self.play_btn, True)
        self.play_btn.pack(side="left", padx=(0, 10))
        self.tip(self.play_btn, lambda: f"播放／暫停（{self.kname('pause')}）")
        prow.anchor = self.play_btn
        self.fwd_btn = self.button(g, "⏩", lambda: self.seek(self.seek_step), width=42,
                                   height=34, font=FONTS["seek"])
        self.fwd_btn.pack(side="left", padx=(0, 14))
        self.next_btn = self.button(g, "⏭", lambda: self.pl_step(1), width=32, height=28,
                                    font=FONTS["track"])
        self.next_btn.pack(side="left", padx=(0, 24))
        self.tip(self.next_btn, lambda: f"下一部（{self.kname('next')}）")
        step = self.settings["seek_step"] if self.settings["seek_step"] in dict(SEEK_STEPS) \
            else "5秒"
        self.label(g, "快轉秒數", kind="muted", font=FONTS["head"]).pack(side="left", padx=(0, 6))
        self.step_box = self.option(g, [n for n, _ in SEEK_STEPS], step, self.on_seek_step, 74)
        self.step_box.pack(side="left")
        self.tip(self.step_box, "⏪ ⏩ 一次跳多少")
        self.tip(self.back_btn, lambda: f"往回 {self.step_box.get()}（{self.kname('back')}，"
                 f"{self.kname('back_big')} 跳 10 倍）")
        self.tip(self.fwd_btn, lambda: f"往前 {self.step_box.get()}（{self.kname('fwd')}，"
                 f"{self.kname('fwd_big')} 跳 10 倍）")
        self.update_step_buttons()

        # 速度、音量自己一組：跟開啟檔案、播放鍵之間的空白一樣長
        self.sv_box = g = self.w(tk.Frame(prow.left, bd=0, highlightthickness=0), "tkcard")
        prow.set_left_split([self.vid_box, self.sv_box])
        prow.split_weights = [1, 0.85, 1.15]     # 速度、音量稍微靠左一點
        self.speed_box = self.option(g, [f"{v}x" for v in ("0.25", "0.5", "0.75", "1.0", "1.25",
                                                         "1.5", "2.0", "3.0")],
                                     "1.0x", self.on_speed, 74)
        self.speed_box.pack(side="left")
        self.tip(self.speed_box, "播放速度")
        self.divider(g)
        self.vol = self.w(ctk.CTkSlider(g, from_=0, to=VOLUME_MAX, number_of_steps=VOLUME_MAX,
                                        width=90, height=16,
                                        command=lambda v: self.set_volume(float(v), True)),
                          "slider")
        self.vol.pack(side="left")
        # 點音量數字就是靜音（再點一次取消）
        self.vol_label = self.label(g, "80%", font=FONTS["mono_b"], width=44, anchor="w",
                                    cursor="hand2")
        self.vol_label.pack(side="left", padx=(6, 0))
        self.vol_label.bind("<Button-1>", lambda e: self.toggle_mute())
        self.tip(self.vol_label, lambda: f"點一下靜音，再點一下恢復（{self.kname('mute')} 也可以）")

        # 播放列右邊：清單（設定裡關掉「清單」功能時整組藏起來）
        self.pl_box = g = self.frame(prow.right)
        self.pl_compact = False      # 視窗太窄：按鈕字縮短
        self.pl_full_w = 0
        prow.squeeze = self.squeeze_play_row
        self.fav_btn = self.button(g, "☆", self.fav_toggle, width=34)
        self.fav_btn.pack(side="left", padx=(0, 6))
        self.tip(self.fav_btn, lambda: "從收藏移除" if self.path and self.fav_find(self.path)
                 else "加入收藏")
        self.favlist_btn = self.button(g, "收藏清單", self.fav_open)
        self.favlist_btn.pack(side="left", padx=(0, 6))
        self.pl_btn = self.button(g, "播放清單", self.pl_toggle_panel)
        self.pl_btn.pack(side="left")
        self.update_video_parts()

        # 第二排以後：其他功能

        # 剪輯與截圖：一直都在。剪輯、截圖在設定裡關掉時藏起各自那組，都關掉就只剩「匯出」
        g = self.module_card("剪輯與截圖", "✂")
        self.clip_title = self.card_title
        self.clip_parts = [self.button(g, "[ 起點", self.set_clip_a),
                           self.button(g, "終點 ]", self.set_clip_b),
                           self.button(g, "清除", self.clear_clip)]
        self.tip(self.clip_parts[0], lambda: f"起點設在現在的位置（{self.kname('clip_a')}）")
        self.tip(self.clip_parts[1], lambda: f"終點設在現在的位置（{self.kname('clip_b')}）")
        self.export_btn = self.button(g, "匯出", self.export)
        self.tip(self.export_btn, "匯出片段或整部：轉檔、只取聲音、GIF…（在下一個視窗選範圍）")
        self.shot_div = self.divider(g)
        self.shot_btn = self.button(g, "截圖", self.screenshot)
        self.tip(self.shot_btn, lambda: f"存下現在的畫面（{self.kname('shot')}）")
        self.crop_btn = self.button(g, "框選", self.crop_toggle)
        self.tip(self.crop_btn, lambda: f"框出畫面的一部分：截圖和匯出只輸出框裡的範圍"
                                        f"（{self.kname('crop')}）")
        # 格式小標籤：點一下就在 PNG / JPG 之間切換
        self.shot_chip = self.w(ctk.CTkButton(g, text=self.settings["screenshot_format"].upper(),
                                              font=FONTS["head"], corner_radius=12, height=26,
                                              width=52, command=self.toggle_shot_format),
                                "btn_chip")
        self.shot_parts = [self.shot_div, self.shot_btn, self.crop_btn, self.shot_chip]
        self.update_clip_parts()

        g = self.module_card("書籤", "▼", "bookmark")
        self.button(g, "＋ 加書籤", self.add_bookmark).pack(side="left", padx=(0, 6))
        self.button(g, "書籤清單", self.show_bookmarks).pack(side="left")

        title, mods = "字幕", ("subtitle",)
        g = self.module_card(title, "Aa", mods)
        self.sub_switch = self.w(ctk.CTkSwitch(g, text="字幕", command=self.on_sub_switch,
                                               font=FONTS["ui"], switch_width=40,
                                               switch_height=22, width=40), "switch")
        self.sub_btn = self.button(g, "選擇字幕 ▾", self.popup_sub_menu)
        self.sub_export_btn = self.button(g, "匯出字幕", self.export_subtitles)
        self.sub_list_btn = self.button(g, "列表", self.open_sub_list)
        self.tip(self.sub_list_btn, "字幕列表：看全部內容，點一下跳到那個時間")
        self.sub_menu = None            # 「選擇字幕」打開的選單
        self.sub_dm_parts = [(self.sub_switch, "subtitle", (0, 8)),
                             (self.sub_btn, "subtitle", (0, 6)),
                             (self.sub_export_btn, None, (0, 6)),
                             (self.sub_list_btn, None, (0, 0))]
        self.update_sub_dm_parts()

        g = self.module_card("聲音與畫面", "♪", "av")
        self.audio_btn = self.button(g, "音軌 ▾", self.popup_audio_menu)
        self.audio_btn.pack(side="left")
        self.tip(self.audio_btn, lambda: f"選要聽哪一條聲音（{self.kname('audio_next')} 換下一條）")
        self.audio_menu = ui_menu(self.root)
        self.divider(g)
        self.label(g, "聲音延遲", kind="muted").pack(side="left", padx=(0, 6))
        b = self.button(g, "－", lambda: self.shift_audio_delay(-0.1), width=30)
        b.pack(side="left")
        self.tip(b, lambda: f"聲音提早 0.1 秒（{self.kname('audio_earlier')}）")
        self.delay_label = self.label(g, "0.0 秒", font=FONTS["mono_b"], width=64,
                                      cursor="hand2")
        self.delay_label.pack(side="left")
        self.delay_label.bind("<Button-1>", lambda e: self.set_audio_delay(0))
        self.tip(self.delay_label, "聲音比畫面早就按 ＋、晚就按 －；點這裡歸零")
        b = self.button(g, "＋", lambda: self.shift_audio_delay(0.1), width=30)
        b.pack(side="left")
        self.tip(b, lambda: f"聲音延後 0.1 秒（{self.kname('audio_later')}）")
        self.divider(g)
        self.view_btn = self.button(g, "畫面調整", self.open_view_dialog)
        self.view_btn.pack(side="left", padx=(0, 6))
        self.tip(self.view_btn, lambda: f"亮度、對比、飽和度、旋轉、翻轉（{self.kname('rotate')} 右轉 90°）")
        self.info_btn = self.button(g, "影音資訊", self.show_info)
        self.info_btn.pack(side="left")
        self.tip(self.info_btn,
                 lambda: f"解析度、編碼、檔案大小…再按一次關掉（{self.kname('info')}）")

        # 擴展畫布（預設關掉，在 設定 → 功能與卡片 打開）
        g = self.module_card("擴展畫布", "▣", "canvas")
        self.canvas_switch = self.w(ctk.CTkSwitch(g, text="預覽", font=FONTS["ui"],
                                                  switch_width=40, switch_height=22, width=40,
                                                  command=lambda: self.set_canvas_preview(
                                                      bool(self.canvas_switch.get()))), "switch")
        self.canvas_switch.pack(side="left", padx=(0, 10))
        self.tip(self.canvas_switch, "在播放畫面上看加了灰色區域的樣子")
        b = self.button(g, "設定與匯出", self.open_canvas)
        b.pack(side="left", padx=(0, 8))
        self.tip(b, "四邊各加多少、灰色值、遮罩、補到倍數、整個資料夾批量處理")
        self.canvas_info = self.label(g, "", kind="muted", font=FONTS["small"])
        self.canvas_info.pack(side="left")
        self.canvas_update_card()

    def update_video_parts(self):
        """播放列左邊：開啟檔案 ▾（▾ 裡沒東西可選時藏起來）"""
        for w, _ in self.video_parts:
            w.pack_forget()
        shown = []
        for w, module in self.video_parts:
            if module == "menu":
                ok = bool(self.open_menu_items()) or self.mod("recent")
            else:
                ok = module is None or self.mod(module)
            if ok:
                shown.append(w)
        for i, w in enumerate(shown):
            gap = 0 if i == len(shown) - 1 else 2 if w is self.open_btn else 8
            w.pack(side="left", padx=(0, gap))
        if not hasattr(self, "pl_box"):
            return       # 剛建立播放列，清單那組還沒做好
        if self.mod("playlist"):
            self.pl_box.pack(side="left")
        else:
            self.pl_box.pack_forget()

    def squeeze_play_row(self, W, lw, rw):
        """播放列太窄、左右兩組快碰在一起：清單按鈕的字縮短（收藏、清單）；
        寬度夠了再變回來。有改字就回傳 True（會再排一次）"""
        gap = int(24 * self.S)
        if not self.pl_compact and rw > 1 and lw + rw + gap > W:
            self.pl_full_w = rw
            self.pl_compact = True
        elif self.pl_compact and lw + self.pl_full_w + gap <= W:
            self.pl_compact = False
        else:
            return False
        short = self.pl_compact
        self.favlist_btn.configure(text="收藏" if short else "收藏清單")
        self.pl_btn.configure(text="清單" if short else "播放清單")
        return True

    def update_clip_parts(self):
        """剪輯與截圖卡：剪輯關掉就藏起點、終點；截圖關掉就藏截圖那組；
        兩個都關掉只留「匯出」（按了就是匯出整部），卡片改叫「匯出」"""
        on, shot = self.mod("clip"), self.mod("screenshot")
        for w in self.clip_parts + [self.export_btn] + self.shot_parts:
            w.pack_forget()
        if on:
            for w in self.clip_parts:
                w.pack(side="left", padx=(0, 6))
        self.export_btn.pack(side="left")
        if shot:
            self.shot_div.pack(side="left", padx=int(10 * self.S))
            self.shot_btn.pack(side="left", padx=(0, 6))
            self.crop_btn.pack(side="left", padx=(0, 8))
            self.shot_chip.pack(side="left")
        text = ("✂ 剪輯與截圖" if shot else "✂ 剪輯與匯出") if on else \
            ("◎ 截圖與匯出" if shot else "⇩ 匯出")
        if self.clip_title.cget("text") != text:
            self.clip_title.configure(text=text)
            self.root.after_idle(lambda: self.relayout(force=True))

    def tip(self, widget, text):
        """滑鼠停在元件上時顯示說明（text 可以是函式，每次顯示時再決定文字）"""
        def show(e):
            self.timeline.tip.show(e.x_root, e.y_root, text() if callable(text) else text)
        widget.bind("<Enter>", show, add="+")
        widget.bind("<Leave>", lambda e: self.timeline.tip.hide(), add="+")
        widget.bind("<ButtonPress>", lambda e: self.timeline.tip.hide(), add="+")

    def divider(self, parent):
        """卡片裡的細分隔線"""
        line = self.w(tk.Frame(parent, width=max(1, int(self.S)), height=int(22 * self.S),
                               bd=0, highlightthickness=0), "tkdivider")
        line.pack(side="left", padx=int(8 * self.S))
        return line

    def update_sub_dm_parts(self):
        """字幕卡片：設定裡關掉的功能藏起來"""
        for w, _, _ in self.sub_dm_parts:
            w.pack_forget()
        for w, module, pad in self.sub_dm_parts:
            if module is None or self.mod(module):
                w.pack(side="left", padx=pad)

    def layout_mid(self, event=None):
        """時間軸旁邊的時間卡：放不下時（視窗太窄）換到時間軸下面"""
        width = self.btn_area.winfo_width()   # 跟時間軸那一排一樣寬
        need = self.side_card.winfo_reqwidth() + int(460 * self.S)
        below = width < need
        if below == self._side_below or width <= 1:
            return
        self._side_below = below
        self.side_card.pack_forget()
        if below:
            self.side_card.pack(side="top", fill="x", pady=(10, 0), after=self.tl_card)
            self.tl_card.pack_configure(side="top", fill="x")
        else:
            self.tl_card.pack_configure(side="left", fill="both")
            self.side_card.pack(side="left", fill="y", padx=(10, 0))

    def relayout(self, event=None, force=False):
        """依照目前視窗寬度排列功能卡片：放不下就整張換行；同一排的卡片一樣高，
        最後一張拉長到右邊對齊；關掉的功能整張藏起來"""
        self.layout_mid()
        width = self.btn_area.winfo_width()
        # 視窗寬度沒變、卡片需要的寬度也沒變，就不用重排
        # （只看視窗寬度的話，卡片剛好在量的時候變窄，按鈕會一直被擠扁）
        sig = (width, tuple(g.winfo_reqwidth() for g, _, _ in self.groups))
        if width <= 1 or (sig == self._layout_w and not force):
            return
        self._layout_w = sig
        gap = int(10 * self.S)
        left, pinned = [], []
        for g, module, pin in self.groups:
            mods = module if isinstance(module, tuple) else (module,) if module else ()
            if mods and not any(self.mod(m) for m in mods):
                g.place_forget()
                continue
            (pinned if pin else left).append((g, g.winfo_reqwidth(), g.winfo_reqheight()))
        # 固定的卡片（影片、播放、清單）排最前面，後面的卡片照順序補進剩下的空位：
        # 每一排照順序放，放不下的先跳過，看後面比較窄的卡片能不能補進去（排數最少）
        rows = []
        items = pinned + left
        pinned_set = {id(it) for it in pinned}
        while items:
            row, x, rest = [], 0, []
            for i, item in enumerate(items):
                if not row or x + item[1] <= width:
                    row.append(item)
                    x += item[1] + gap
                elif id(item) in pinned_set:
                    # 固定的卡片（影片、播放、清單）要照順序：放不下就整排換行，
                    # 後面的卡片不能插到它前面
                    rest += items[i:]
                    break
                else:
                    rest.append(item)
            rows.append(row)
            items = rest
        y = 0
        for row in rows:
            h = max(r[2] for r in row)
            x = 0
            for i, (g, w, _) in enumerate(row):
                if i == len(row) - 1:
                    w = max(w, width - x)
                g.place(x=x, y=y, width=w, height=h)
                x += w + gap
            y += h + gap
        self.btn_area.config(height=max(1, y - gap))

    def check_layout(self):
        """卡片需要的寬度比排給它的還寬（按鈕的字比較晚才量好時會這樣）就馬上重排。
        要趁早：CustomTkinter 的按鈕被擠扁之後，會把擠扁的大小當成自己要的大小，就回不來了"""
        for g, _, _ in self.groups:
            if g.winfo_manager() == "place" and g.winfo_reqwidth() > g.winfo_width() + 2:
                self.relayout(force=True)
                return

    def update_media_controls(self):
        """匯出：影片讀好才能按"""
        ready = bool(self.path)
        self.export_btn.configure(state="normal" if ready else "disabled")

    def update_chips(self):
        """頂部的小標籤"""
        texts = {}
        for key in self.chips:
            self.chips[key].pack_forget()
        for key in self.chips:   # 由右往左排
            if texts.get(key):
                self.chips[key].configure(text=texts[key])
                self.chips[key].pack(side="right", padx=(6, 0))

    def set_titles(self, text):
        """視窗標題和頂部的影片名稱"""
        self.root.title(f"{text} - XuanFrame {APP_VERSION}" if text else
                        f"XuanFrame {APP_VERSION}")
        short = text if len(text) <= 70 else text[:68] + "…"
        self.title_label.configure(text=short)

    # ================= 工作狀態與進度條 =================
    def set_job(self, text, pct=None, left=None):
        """text=None：閒置；pct=None：不知道進度（進度條來回跑）；left：估計還要多久（文字）"""
        self.job_state = (text, pct, left)
        dlg = getattr(self, "canvas_dlg", None)
        if dlg is not None:   # 擴展畫布視窗開著：裡面也顯示一份，免得視窗擋住右下角
            try:
                dlg.show_job(text, pct, left)
            except tk.TclError:
                pass
        bar = self.job_bar
        if text is None:
            if self._bar_mode != "determinate":
                bar.stop()
                bar.configure(mode="determinate")
                self._bar_mode = "determinate"
            bar.set(0)
            self.job_label.configure(text="就緒", text_color=T["mu"])
            self.job_cancel.configure(state="disabled")
            return
        self.job_label.configure(text=text if pct is None else
                                 f"{text} {pct:.0f}%" + (f" · 剩 {left}" if left else ""),
                                 text_color=T["ac_h"])
        if pct is None:
            if self._bar_mode != "indeterminate":
                bar.configure(mode="indeterminate")
                bar.start()
                self._bar_mode = "indeterminate"
        else:
            if self._bar_mode != "determinate":
                bar.stop()
                bar.configure(mode="determinate")
                self._bar_mode = "determinate"
            bar.set(max(0, min(100, pct)) / 100)
        busy = self.busy
        self.job_cancel.configure(state="normal" if busy else "disabled")

    def idle_job(self):
        """沒有工作時，進度條回到「就緒」"""
        busy = self.busy
        if not busy and self.loading_since is None:
            self.set_job(None)

    def cancel_click(self):
        if self.busy:
            if messagebox.askyesno("取消", "要取消目前的工作嗎？\n沒做完的檔案會被刪掉。"):
                self.cancel_job()

    # ================= 定時更新（每 0.05 秒） =================
    def poke(self, e=None):
        """有按鍵、點滑鼠、背景工作回報：接下來 2 秒畫面照常快速更新"""
        self._awake_until = self._tick_n + 40

    def tick_idle(self):
        """沒在播放（沒開影片、暫停、視窗縮小）而且最近沒人操作：畫面不用每 50ms 更新"""
        if self.root.state() == "iconic":
            return True
        if self._tick_n < self._awake_until or self.busy or self.fs_bar is not None:
            return False   # 全螢幕要一直看滑鼠位置，決定工具列要不要出來
        if self.path and not self.loaded:
            return False   # 影片還在載入
        return not self.path or not self._was_playing

    def tick(self):
        # 閒置時只檢查訊息佇列（很輕），其他的每 5 次（250ms）才做一次
        if not self.q.empty():
            self.poke()
        elif self.tick_idle() and (self._tick_n + 1) % 5:   # 下面會 +1，讓 %10、%100 那些照樣對得上
            self._tick_n += 1
            self.root.after(50, self.tick)
            return
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "action":
                    self.do_action(data)
                elif kind == "call":
                    data()
                elif kind == "status":
                    self.status.config(text=data)
                elif kind == "progress":
                    self.set_job(*data)
                elif kind == "done":
                    self.busy = False
                    self.idle_job()
                    ok, msg, detail = data
                    self.status.config(text=msg.replace("\n", " "))
                    if ok == "info":
                        messagebox.showinfo("提醒", msg)
                    elif ok:
                        messagebox.showinfo("完成", msg)
                    elif ok is False:   # None = 使用者自己取消的，不用跳視窗
                        self.show_error(msg, detail)
        except queue.Empty:
            pass

        self._tick_n += 1
        if self.path:
            dur = self.prop("duration")
            pos = self.cur_pos()
            if pos != self._tick_pos:   # 位置有變（例如在影片上按快捷鍵跳轉）：先別放慢
                self._tick_pos = pos
                self.poke()
            if dur:
                self.timeline.set_duration(dur)
                if not self.loaded:
                    self.loaded = True
                    self.on_loaded()
                if self.timeline.drag is None:
                    self.timeline.set_position(pos)
                    self.show_time(pos)
            set_play_icon(self.play_btn, bool(self.prop("pause")))
        if self.fs_bar is not None:
            self.fs_bar.tick()
        if self._tick_n % 4 == 0:
            self.update_list_buttons()
            self.sub_list_tick()
        if self.mod("playlist"):
            self.pl_tick()
        if self.path and self.loaded:
            eof = bool(self.prop("eof_reached"))
            if eof and not self._was_eof and self._was_playing:
                self.root.after(300, self.on_media_end)
            self._was_eof = eof
            self._was_playing = not self.prop("pause")
        else:
            self._was_eof = self._was_playing = False
        if self._tick_n % 10 == 0 and self.path:
            self.sync_sub_switch()
        if self._tick_n % 10 == 0:
            self.check_layout()
        if self._tick_n % 200 == 0:
            self.remember_pos()     # 每 10 秒記一次看到哪裡（當機也不會全部不見）
        # 自動清理記憶體關掉了（見 main），改成在主畫面清：這樣不會在背景執行緒清到畫面元件而出錯
        if self._tick_n >= self._gc_full_at:
            self.gc_full()
        elif self._tick_n % 100 == 0:
            gc.collect(1)   # 每 5 秒只清「最近新產生的」，很快，不管影片多長都一樣
        self.root.after(50, self.tick)

    def gc_soon(self, ticks=1):
        """幾個 tick 之後做一次完整清理"""
        self._gc_full_at = min(self._gc_full_at, self._tick_n + ticks)

    def gc_full(self):
        """完整清一次記憶體，然後把留下來的東西「凍結」：
        字幕這類不會再變的大量資料，之後每 5 秒清理時就直接跳過，不用再檢查"""
        gc.unfreeze()
        gc.collect()
        gc.freeze()
        self._gc_full_at = self._tick_n + 6000   # 最晚 5 分鐘再完整清一次

    def show_error(self, headline, detail):
        explain, _ = explain_error(detail)
        action = None
        dlg = ErrorDialog(self.root, "失敗", headline, explain, clean_error(detail), action)
        self.root.wait_window(dlg)
        del dlg
        gc.collect()


    def on_loaded(self):
        """影片開始播放後：讀章節、選字幕"""
        self.gc_soon(100)   # 5 秒後（字幕大多讀好了）完整清一次，再把它們凍結起來
        self.refresh_info()
        self.refresh_site_marks()
        if self.mod("subtitle"):
            self.load_bound_subs()       # 記住的字幕檔、影片旁邊的字幕檔
            self.auto_select_sub()
            self.pick_bound_sub()
            self.load_pending_subs()     # 跟影片一起拖進來的字幕
        else:
            self.set_sub_off(remember=False)
        self.update_media_controls()
        self.update_chips()
        self.pl_on_loaded()
        self.canvas_refresh()
        self.root.after(500, self.canvas_refresh)   # 畫面大小有時晚一點才讀到
        self.apply_resume()
        self.add_recent(self.path, self.pl_meta(self.path).get("title"))

    def show_time(self, pos):
        self.clock.configure(text=fmt_time(pos))
        f = self.timeline.zoom_factor()
        zoom = f"×{f:.1f}" if f < 100 else f"×{f:.0f}"
        if self.zoom_label.cget("text") != zoom:
            self.zoom_label.configure(text=zoom)
        dur = f"/ {fmt_time(self.prop('duration'))}"
        if self.dur_label.cget("text") != dur:
            self.dur_label.configure(text=dur)

    def prop(self, name):
        try:
            return getattr(self.mpv, name)
        except Exception:
            return None

    # ================= 關閉 =================
    def on_close(self):
        if self.busy:
            what = "匯出、轉檔"
            if not messagebox.askyesno(
                    "還在處理中", f"{what}還沒完成，關閉程式會中斷它，"
                               "沒做完的檔案會被刪掉。\n確定要關閉嗎？"):
                return
            self.cancel_job()
            p = self.proc
            if p is not None:
                try:
                    p.wait(timeout=3)
                except Exception:
                    pass
            self.remove_partial(self.job_out)
        self.remember_pos()
        self.save_settings()
        if self.settings.get("pl_clear_on_close", True) and self.pl["items"]:
            self.pl["items"] = []
            self.pl_save()
        try:
            self.mpv.terminate()
        except Exception:
            pass
        clean_cache_dir()
        self.root.destroy()


# ---------- 外掛 ----------
# 外掛放在 AppData\XuanFrame\addons\（名稱）\addon.py（程式旁邊的 addons 資料夾也可以）。
# 外掛第一行寫著它是配哪一版主程式做的，對不上就不載入（避免舊外掛把新主程式弄壞）。
ADDON_DIRS = [os.path.join(DATA_DIR, "addons"), os.path.join(APP_DIR, "addons")]
# 找到的外掛：{name, title, version, dir, state, note}
# state："on" 已載入、"off" 停用中、"old" 跟主程式不相符、"error" 載入失敗
ADDON_FOUND = []


def load_addons():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            off = set(json.load(f).get("addons_off") or [])
    except (OSError, ValueError, AttributeError):
        off = set()
    seen = set()
    for base in ADDON_DIRS:
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            folder = os.path.join(base, name)
            path = os.path.join(folder, "addon.py")
            if name in seen or not os.path.isfile(path):
                continue
            seen.add(name)
            rec = {"name": name, "title": name, "version": "", "dir": folder,
                   "state": "error", "note": ""}
            ADDON_FOUND.append(rec)
            try:
                with open(path, encoding="utf-8") as f:
                    code = f.read()
                m = re.search(r'ADDON_INFO = (\{.*?\})', code)
                info = json.loads(m.group(1)) if m else {}
                rec.update(title=info.get("title") or name, version=info.get("version", ""))
                if name in off:
                    rec["state"] = "off"
                    continue
                if info.get("core") != CORE_BUILD:
                    rec["state"] = "old"
                    continue
                TOOL_DIRS.insert(0, folder)
                g = globals()
                g["ADDON_HERE"] = folder
                exec(compile(code, path, "exec"), g)
                rec["state"] = "on"
            except Exception as e:
                rec["note"] = str(e)


load_addons()


# ---------- 只開一個視窗 ----------
# 在檔案總管點影片時，Windows 每次都會再啟動一個 XuanFrame。
# 第一個啟動的拿到「鎖」並開一個本機通道；後來的只把檔名交給它，自己馬上結束。
# 鎖的名字跟著資料夾走，所以測試用的（換了 APPDATA）不會跟平常用的搶。
INSTANCE_FILE = os.path.join(DATA_DIR, "instance.json")
_instance_lock = None     # 一直留著，程式結束時 Windows 會自動放開


def instance_lock(wait=0.0):
    """拿到鎖（自己是第一個）回傳 True；Windows 以外不做這件事，一律 True"""
    global _instance_lock
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.CreateMutexW.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        name = "XuanFrame-%08x" % zlib.crc32(os.path.normcase(DATA_DIR).encode("utf-8"))
        h = k.CreateMutexW(None, False, name)
        if not h:
            return True
        r = k.WaitForSingleObject(h, int(wait * 1000))
        if r in (0, 0x80):         # 拿到了（0x80：上一個沒放就結束了，也算拿到）
            _instance_lock = h
            return True
        return False
    except Exception:
        return True                # 出問題就當作自己是第一個，至少能正常開


def launch_args():
    """命令列給的影片或資料夾（--restart 跳過）"""
    out = []
    for a in sys.argv[1:]:
        if a == "--restart":
            continue
        if os.path.isfile(a) or os.path.isdir(a):
            out.append(os.path.abspath(a))
        elif is_stream(a):
            out.append(a)
    return out


def send_to_first(paths):
    """把檔名交給已經開著的 XuanFrame。成功回傳 True"""
    import socket
    if sys.platform == "win32":
        try:       # 讓第一個視窗可以跳到最前面（Windows 預設不准背景程式搶焦點）
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
    msg = json.dumps({"paths": paths}).encode("utf-8")
    end = time.time() + 15         # 第一個可能還在啟動，等它一下
    while time.time() < end:
        try:
            with open(INSTANCE_FILE, encoding="utf-8") as f:
                info = json.load(f)
            with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=3) as s:
                s.sendall(info["token"].encode("ascii") + b"\n" + msg)
                s.shutdown(socket.SHUT_WR)
                if s.recv(16).startswith(b"ok"):
                    return True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.2)
    return False


def instance_server(inbox):
    """第一個 XuanFrame 開的本機通道：收到的檔名放進 inbox"""
    import socket
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))      # 0：讓系統挑一個沒人用的埠
    srv.listen(8)
    token = "%016x" % random.getrandbits(64)
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(INSTANCE_FILE, "w", encoding="utf-8") as f:
            json.dump({"port": srv.getsockname()[1], "token": token, "pid": os.getpid()}, f)
    except OSError:
        srv.close()
        return

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                conn.settimeout(3)
                data = b""
                while len(data) < 1_000_000:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                head, _, body = data.partition(b"\n")
                if head.decode("ascii", "replace") == token:
                    paths = json.loads(body.decode("utf-8")).get("paths") or []
                    inbox.put([p for p in paths if isinstance(p, str)])
                    conn.sendall(b"ok")
            except (OSError, ValueError, AttributeError):
                pass
            finally:
                conn.close()
    threading.Thread(target=serve, daemon=True).start()


def watch_inbox(root, app, inbox, first):
    """把收到的檔名交給主畫面。一次選好幾個檔時 Windows 會同時開好幾個，
    短時間內收到的合在一起，一次排進播放清單。"""
    batch = list(first)
    quiet = [0]

    def show():
        try:
            if root.state() in ("iconic", "withdrawn"):
                root.deiconify()
            root.lift()
            root.attributes("-topmost", True)
            root.after(200, lambda: root.attributes("-topmost", False))
            root.focus_force()
        except tk.TclError:
            pass

    def poll():
        got = False
        while True:
            try:
                batch.extend(inbox.get_nowait())
                got = True
            except queue.Empty:
                break
        if got:
            quiet[0] = 0
            show()
        elif batch:
            quiet[0] += 1
            if quiet[0] >= 3:          # 約 0.3 秒沒有新的了，開始開
                paths = list(dict.fromkeys(batch))
                batch.clear()
                if len(paths) > 1:
                    paths.sort(key=lambda p: natural_key(os.path.basename(p)))
                    app.open_many(paths)
                elif os.path.isdir(paths[0]):
                    app.open_many(paths)
                else:
                    app.open_file(paths[0])
        root.after(100, poll)
    root.after(300, poll)


def main():
    paths = launch_args()
    # 「重新開啟」時舊的那個還沒完全關掉，多等它一下
    if not instance_lock(wait=15 if "--restart" in sys.argv else 0):
        if send_to_first(paths):
            return
        # 交不出去（第一個卡住了）：照樣自己開一個視窗
    inbox = queue.Queue()
    if _instance_lock:
        instance_server(inbox)
    enable_dpi_awareness()   # 一定要在建立視窗之前
    # 不讓 Python 在背景執行緒自動清理記憶體（清到畫面元件會出錯），改由主畫面定時清（見 tick）
    gc.disable()
    ctk.set_appearance_mode("light")
    root = ctk.CTk()
    make_fonts()
    app = XuanFrame(root)
    # 支援「用 XuanFrame 開啟」或把影片拖到程式圖示上；之後再點的檔案也從這裡進來
    watch_inbox(root, app, inbox, paths)
    root.mainloop()


if __name__ == "__main__":
    main()
