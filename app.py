# -*- coding: utf-8 -*-

import os
import sys
import subprocess
import urllib.parse as urlparse
from urllib.parse import urlencode
import re
import uuid
import sqlite3
import threading
import time
import shutil
import csv
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string, send_from_directory, session, redirect

app = Flask(__name__)
app.secret_key = "RIYANSHI_PRO_MAX_SUPER_SECRET_KEY_2026"

# =========================================================
# 🧹 SMART URL CLEANER
# =========================================================
def clean_youtube_url(url):
    if not url: return url
    try:
        url = url.strip()
        if url.startswith(('Https://', 'HTTP://', 'HTTPS://', 'Http://')):
            url = 'http' + url[url.lower().find('://'):]

        parsed = urlparse.urlparse(url)
        
        if 'instagram.com' in parsed.netloc or 'facebook.com' in parsed.netloc or 'fb.watch' in parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            
        if 'youtube.com' not in parsed.netloc and 'youtu.be' not in parsed.netloc:
            return url
            
        if '/shorts/' in parsed.path:
            short_id = parsed.path.split('/shorts/')[1].split('?')[0]
            return f"https://www.youtube.com/watch?v={short_id}"

        qs = urlparse.parse_qs(parsed.query)
        if 'list' in qs:
            return f"https://www.youtube.com/playlist?list={qs['list'][0]}"
            
        clean_qs = {}
        if 'v' in qs: clean_qs['v'] = qs['v']
        new_query = urlencode(clean_qs, doseq=True)
        return urlparse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
    except Exception:
        return url

# =========================================================
# 📂 FOLDERS & DATABASE (MODIFIED FOR RENDER/LINUX)
# =========================================================
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOADS_DIR = os.path.join(APP_DIR, "downloads")

BASE_VIDEO_DIR = os.path.join(DOWNLOADS_DIR, "Video")
MUSIC_DIR = os.path.join(DOWNLOADS_DIR, "Music")
SHORTS_DIR = os.path.join(DOWNLOADS_DIR, "Shorts")

COOKIES_PATH = os.path.join(APP_DIR, "cookies.txt")
DB_PATH = os.path.join(APP_DIR, "riyanshi_core.db")

def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn

def ensure_dirs_and_db():
    global BASE_VIDEO_DIR, MUSIC_DIR, SHORTS_DIR
    try:
        os.makedirs(BASE_VIDEO_DIR, exist_ok=True)
        os.makedirs(MUSIC_DIR, exist_ok=True)
        os.makedirs(SHORTS_DIR, exist_ok=True)
    except Exception as e:
        print(f"Error creating directories: {e}")

    with get_db_connection() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, mobile TEXT UNIQUE, username TEXT, password TEXT)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, title TEXT, type TEXT, size TEXT, date TEXT)''')

ensure_dirs_and_db()

def get_current_user(): 
    user_id = session.get("user_id")
    if not user_id:
        try:
            with get_db_connection() as conn:
                user = conn.execute("SELECT id, username FROM users LIMIT 1").fetchone()
                if user:
                    session['user_id'] = user['id']
                    session['username'] = user['username']
                    return user['id']
                else:
                    conn.execute("INSERT INTO users (mobile, username, password) VALUES (?, ?, ?)", ("9999999999", "Randhir Kumar", "123456"))
                    u = conn.execute("SELECT id FROM users WHERE mobile='9999999999'").fetchone()
                    session['user_id'] = u['id']
                    session['username'] = "Randhir Kumar"
                    return u['id']
        except Exception:
            return 1
    return user_id

def log_to_db(user_id, title, dl_type, size="Unknown"):
    date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with get_db_connection() as conn:
            conn.execute("INSERT INTO history (user_id, title, type, size, date) VALUES (?, ?, ?, ?, ?)", (user_id, title, dl_type, size, date_str))
    except Exception: pass

# =========================================================
# 📊 REAL-TIME TASK ENGINE
# =========================================================
active_tasks = {} 
cancel_flags = {}
pause_flags = {}

class CustomProgressHook:
    def __init__(self, task_id):
        self.task_id = task_id
        
    def hook(self, d):
        if cancel_flags.get(self.task_id): raise Exception("CANCELLED_BY_USER")
        while pause_flags.get(self.task_id): 
            if cancel_flags.get(self.task_id): raise Exception("CANCELLED_BY_USER")
            time.sleep(0.5)
        
        clean_str = lambda s: re.sub(r'\x1b\[[0-9;]*m', '', str(s)).strip() if s else ""
        
        if d["status"] == "downloading":
            percent_str = clean_str(d.get("_percent_str", "0%"))
            speed_str = clean_str(d.get("_speed_str", "0 KB/s"))
            eta_str = clean_str(d.get("_eta_str", "--:--"))
            dl_bytes = d.get("downloaded_bytes", 0)
            tot_bytes = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            dl_mb = dl_bytes / (1024 * 1024)
            tot_mb = tot_bytes / (1024 * 1024) if tot_bytes else 0
            rem_mb = tot_mb - dl_mb if tot_mb > dl_mb else 0
            try: percent = float(percent_str.replace('%', ''))
            except Exception: percent = 0.0

            if self.task_id in active_tasks:
                active_tasks[self.task_id].update({
                    "percent": percent, "speed": speed_str or "Calculating...", "eta": eta_str or "--:--",
                    "dl_size": f"{dl_mb:.2f} MB", "total_size": f"{tot_mb:.2f} MB" if tot_mb > 0 else "Unknown",
                    "rem_size": f"{rem_mb:.2f} MB" if rem_mb > 0 else "Unknown",
                    "status": f"Downloading ho raha hai... {percent_str}"
                })
            
        elif d["status"] == "finished":
            if self.task_id in active_tasks:
                active_tasks[self.task_id].update({
                    "percent": 100, "status": "Merging data & Finalizing...", "speed": "Completed", "eta": "00:00", "rem_size": "0 MB"
                })

# =========================================================
# ⚙️ BACKGROUND DOWNLOAD WORKER
# =========================================================
def bg_downloader(task_id, urls, format_id, dl_type, audio_fmt, is_playlist, title_hint, naming_style, user_id, playlist_items=None):
    import yt_dlp
    is_mp3 = (dl_type == 'audio')
    
    base_opts = {
        "merge_output_format": "mp4", "quiet": True, "noplaylist": True, "socket_timeout": 15,
        "concurrent_fragment_downloads": 8, "source_address": "0.0.0.0", "legacyserverconnect": True,
        "progress_hooks": [CustomProgressHook(task_id).hook]
    }
    if os.path.exists(COOKIES_PATH): base_opts["cookiefile"] = COOKIES_PATH

    if is_mp3:
        base_opts["format"] = "bestaudio/best"
        base_opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": audio_fmt, "preferredquality": "320"}]
    else:
        if format_id and format_id != "best": base_opts["format"] = format_id if ("[" in format_id or "+" in format_id) else f"{format_id}+bestaudio/best"
        else: base_opts["format"] = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"

    out_dir = BASE_VIDEO_DIR if not is_mp3 else MUSIC_DIR
    if is_playlist:
        safe_folder = re.sub(r'[^a-zA-Z0-9_\-\s]', '_', title_hint).strip() or "Playlist_Downloads"
        out_dir = os.path.join(out_dir, safe_folder)
        os.makedirs(out_dir, exist_ok=True)

    try:
        for i, url in enumerate(urls, 1):
            if cancel_flags.get(task_id): break
            active_tasks[task_id]["status"] = f"Initialize ho rahi hai {i}/{len(urls)}..."
            
            vid_title = f"Video {i}"
            if playlist_items and len(playlist_items) >= i: vid_title = playlist_items[i-1]
                
            ep_num = str(i) 
            match = re.search(r'(?:Episode|Ep|Part|Pt|Class|Lecture|Lec|S\d+E|#)\s*[-_:]?\s*0*(\d+)', vid_title, re.IGNORECASE)
            if match: ep_num = match.group(1)
            else:
                nums = re.findall(r'\d+', vid_title)
                if nums: ep_num = nums[-1]

            opts = base_opts.copy()
            if is_playlist:
                if naming_style == 'number_only': opts["outtmpl"] = os.path.join(out_dir, f"{ep_num}.%(ext)s")
                else: opts["outtmpl"] = os.path.join(out_dir, f"{ep_num} - %(title)s.%(ext)s")
            else:
                opts["outtmpl"] = os.path.join(out_dir, "%(title)s.%(ext)s")

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                real_title = info.get('title', vid_title) if info else vid_title
                log_to_db(user_id, real_title, dl_type, active_tasks[task_id].get("total_size", "Unknown"))
                if not is_playlist and len(urls) > 1: active_tasks[task_id]["title"] = f"Batch Download: {real_title[:35]}..."

        if not cancel_flags.get(task_id):
            active_tasks[task_id].update({"is_active": False, "status": "✅ Download Kamyab! Storage me save ho gaya.", "speed": "0 KB/s", "eta": "00:00", "percent": 100})
            
    except Exception as e:
        msg = "Download Cancel ho gaya!" if "CANCELLED" in str(e) else f"Error: {str(e)}"
        if task_id in active_tasks:
            active_tasks[task_id].update({"is_active": False, "status": f"❌ {msg}", "speed": "0 KB/s", "eta": "--:--"})

# =========================================================
# 🌐 ADVANCED YOUTUBE HTML TEMPLATE (SMART UI)
# =========================================================
HTML_UI = """
<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>Riyanshi Downloader</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
<style>
    :root { --primary: #3b82f6; --accent: #10b981; }
    * { margin: 0; padding: 0; box-sizing: border-box; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; color: white; -webkit-tap-highlight-color: transparent; }
    
    /* 🛠 PERFECT SCROLL SYSTEM (Flexbox) */
    body { 
        background: #0b0f19 url('https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?q=80&w=2000') center/cover fixed; 
        height: 100vh; height: 100dvh; 
        display: flex; flex-direction: column; overflow: hidden; 
    }
    
    .glass-panel { background: rgba(30, 35, 45, 0.45); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); border: 1px solid rgba(255, 255, 255, 0.2); box-shadow: 0 10px 30px rgba(0, 0, 0, 0.5), inset 0 1px 2px rgba(255, 255, 255, 0.1); border-radius: 20px; }
    .glass-inset { background: rgba(0, 0, 0, 0.4); border: 1px solid rgba(255, 255, 255, 0.1); box-shadow: inset 0 4px 10px rgba(0, 0, 0, 0.6); border-radius: 12px; }

    /* 🛠 SLIM HEADER */
    .header { flex-shrink: 0; padding: 8px 15px; display: flex; justify-content: space-between; align-items: center; border-radius: 0 0 20px 20px; border-top: none; z-index: 10;}
    .header-title { font-weight: 900; font-size: 18px; background: linear-gradient(90deg, #60a5fa, #f87171, #facc15); -webkit-background-clip: text; -webkit-text-fill-color: transparent; filter: drop-shadow(2px 2px 4px rgba(0,0,0,0.8)); display: flex; align-items: center; gap:8px;}
    .header-sub { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; font-size: 11px; font-weight: 700; color: #cbd5e1; text-shadow: 1px 1px 2px black;}
    
    /* 🛠 PERFECT MIDDLE SCROLL AREA */
    .main { flex-grow: 1; overflow-y: auto; padding: 15px; scrollbar-width: none; }
    .main::-webkit-scrollbar { display: none; }
    
    .card { padding: 18px; margin-bottom: 20px; }
    
    .input { width: 100%; padding: 12px 15px; outline: none; transition: 0.3s; font-size: 14px; font-weight: 600; color: white; background: transparent; border:none;}
    .input-wrapper { display:flex; align-items:center; background: rgba(0, 0, 0, 0.4); border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 12px; margin-bottom:15px; overflow:hidden;}
    .input-wrapper:focus-within { border-color: var(--primary); box-shadow: inset 0 4px 10px rgba(0,0,0,0.6), 0 0 10px rgba(59, 130, 246, 0.4); }
    .input::placeholder { color: #94a3b8; }
    
    .btn { width: 100%; padding: 14px; border: 1px solid rgba(255,255,255,0.3); border-radius: 12px; font-weight: 800; font-size: 14px; cursor: pointer; display: flex; gap: 8px; justify-content: center; align-items: center; margin-top: 10px; transition: 0.2s; color: white; text-shadow: 1px 1px 2px rgba(0,0,0,0.8); background: linear-gradient(135deg, var(--primary), #1e3a8a); box-shadow: 0 6px 15px rgba(0,0,0,0.4), inset 0 2px 5px rgba(255,255,255,0.4);}
    .btn:active { transform: scale(0.96); box-shadow: 0 2px 5px rgba(0,0,0,0.4); }
    .btn-green { background: linear-gradient(135deg, var(--accent), #064e3b); } 
    .btn-warn { background: linear-gradient(135deg, #ef4444, #7f1d1d); } 
    .btn-orange { background: linear-gradient(135deg, #f59e0b, #78350f); }
    
    .tabs { display: flex; overflow-x: auto; gap: 10px; padding-bottom: 5px; margin-bottom: 15px; scrollbar-width: none; }
    .tab { padding: 10px 18px; border-radius: 30px; white-space: nowrap; font-size: 13px; cursor: pointer; font-weight: 700; transition: 0.3s; text-shadow: 1px 1px 2px black; border: 1px solid rgba(255,255,255,0.1); background: rgba(0,0,0,0.4); }
    .tab.active { background: linear-gradient(135deg, var(--primary), #1e3a8a); border-color: rgba(255,255,255,0.4); box-shadow: 0 4px 15px rgba(59, 130, 246, 0.5); }
    
    .section { display: none; } .section.active { display: block; animation: fadeIn 0.4s ease-out; }
    @keyframes fadeIn { from{opacity:0; transform:translateY(15px);} to{opacity:1; transform:translateY(0);} }

    .progress-box { padding: 18px; margin-top: 15px; }
    .progress-bar { height: 12px; background: rgba(0,0,0,0.6); border-radius: 6px; margin: 15px 0; overflow: hidden; position: relative; border: 1px solid rgba(255,255,255,0.1); box-shadow: inset 0 2px 5px rgba(0,0,0,0.8);}
    .progress-fill { height: 100%; background: linear-gradient(90deg, #3b82f6, #10b981, #facc15); width: 0%; transition: width 0.3s ease; box-shadow: 0 0 10px rgba(16, 185, 129, 0.5);}
    .progress-text { position: absolute; top: -1px; left: 50%; transform: translateX(-50%); font-size: 10px; font-weight: 900; color: white; text-shadow: 1px 1px 2px black;}
    
    .media-item { display: flex; justify-content: space-between; align-items: center; padding: 12px; margin-bottom: 12px; font-size: 14px; transition: 0.2s;}
    
    #playlistItems { max-height: 200px; overflow-y: auto; padding: 15px; margin-bottom: 15px; display: none; }
    .p-item { word-break: break-word; color: #cbd5e1; font-size: 13px; margin-bottom: 10px; display: flex; align-items: flex-start; gap: 10px; padding-bottom: 8px; border-bottom: 1px dashed rgba(255,255,255,0.1); font-weight: 600; text-shadow: 1px 1px 2px black;}
    
    /* 🛠 SLIM FOOTER */
    .nav-bar { flex-shrink: 0; display: flex; padding: 8px 10px 12px 10px; justify-content: space-around; border-radius: 25px 25px 0 0; z-index: 100; background: rgba(15, 23, 42, 0.95); backdrop-filter: blur(25px); box-shadow: 0 -5px 20px rgba(0,0,0,0.5); border-top: 1px solid rgba(255, 255, 255, 0.15);}
    .nav-btn { text-align: center; font-size: 10px; color: #94a3b8; cursor: pointer; font-weight: 800; transition: 0.3s; text-shadow: 1px 1px 2px black;} 
    .nav-btn i { font-size: 18px; display: block; margin-bottom: 4px; transition: 0.3s;} 
    .nav-btn.active { color: white; transform: translateY(-4px); }
    .nav-btn.active i { color: #60a5fa; filter: drop-shadow(0 0 8px rgba(96, 165, 250, 0.8)); }
    
    select option { background: #0f172a; color: white; font-weight:bold; }
    .action-btn { background: rgba(255,255,255,0.1); border: 1px solid rgba(255,255,255,0.1); padding: 8px 15px; border-radius: 20px; font-size: 12px; font-weight: 700; display: flex; align-items: center; gap: 6px; cursor: pointer; transition: 0.2s; white-space: nowrap; }
    .action-btn:active { background: rgba(255,255,255,0.2); transform: scale(0.95); }
    .yt-home-card { margin-bottom: 20px; border-radius: 15px; overflow: hidden; background: rgba(0,0,0,0.4); cursor: pointer; box-shadow: 0 4px 15px rgba(0,0,0,0.5); border: 1px solid rgba(255,255,255,0.05); transition: 0.3s;}
    .yt-home-card:active { transform: scale(0.98); }
</style>
</head>
<body>

<div class="glass-panel header">
    <div style="width: 100%;">
        <div class="header-title">
            <i class="fa-solid fa-bolt" style="color:#facc15;"></i> RIYANSHI DOWNLOADER
            <a href="/logout" style="text-decoration:none; color:#ef4444; font-size:18px; margin-left:auto; text-shadow:none;"><i class="fa-solid fa-power-off"></i></a>
        </div>
        <div class="header-sub">
            <span><i class="fa-solid fa-user-shield" style="color:#60a5fa;"></i> {{ username }}</span>
            <span id="liveClock"><i class="fa-solid fa-clock" style="color:#34d399;"></i> Time...</span>
        </div>
    </div>
</div>

<div class="main" id="mainContainer">
    <div id="topTabs" class="tabs">
        <div class="tab active" onclick="switchTab('single', this)"><i class="fa-solid fa-link"></i> Link</div>
        <div class="tab" onclick="switchTab('search', this)"><i class="fa-brands fa-youtube" style="color:#ef4444;"></i> Search</div>
        <div class="tab" onclick="switchTab('batch', this)"><i class="fa-solid fa-layer-group"></i> Batch</div>
        <div class="tab" onclick="switchTab('settings', this)"><i class="fa-solid fa-gear"></i> Settings</div>
    </div>

    <!-- SINGLE URL DOWNLOADING SECTION -->
    <div id="single" class="section active">
        <div class="glass-panel card">
            <div class="input-wrapper">
                <input type="text" id="url" class="input" placeholder="🔗 Paste Link (YouTube, Insta, FB...)">
                <button style="background:rgba(239, 68, 68, 0.8); border:none; padding:12px 15px; color:white; font-weight:bold; cursor:pointer;" onclick="clearLinkInput()"><i class="fa-solid fa-xmark"></i></button>
            </div>
            <div class="input-wrapper">
                <input type="text" id="range" class="input" placeholder="Range (Jaise: 1-10, 25) [Optional]">
            </div>
            <button class="btn" style="margin-top:0;" onclick="fetchInfo()"><i class="fa-solid fa-search"></i> Fetch Data Engine</button>
        </div>
        
        <div class="glass-panel card" id="detailsCard" style="display:none;">
            <h3 id="vTitle" style="font-size:15px; margin-bottom:15px; color:#facc15; font-weight:900; line-height:1.4; word-break: break-word; text-shadow: 1px 1px 3px black;"></h3>
            <div id="playlistItems" class="glass-inset" style="max-height: 200px; overflow-y: auto; padding: 15px; margin-bottom: 15px; display: none;"></div>
            
            <div id="namingOptions" class="glass-inset" style="display:none; padding: 15px; margin-bottom: 15px;">
                <label style="font-size:12px; color:#60a5fa; font-weight:800; display:block; margin-bottom:10px;"><i class="fa-solid fa-signature"></i> Naming Format Chunein</label>
                <div style="display:flex; gap:15px; font-size:12px; font-weight:700;">
                    <label style="cursor:pointer; display:flex; align-items:center; gap:5px;"><input type="radio" name="name_style" value="full_title" checked> Full Title</label>
                    <label style="cursor:pointer; display:flex; align-items:center; gap:5px;"><input type="radio" name="name_style" value="number_only"> Only Number</label>
                </div>
            </div>

            <!-- SMART QUALITY SELECTORS -->
            <div style="background: rgba(0,0,0,0.3); padding: 12px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.05); margin-bottom: 15px;">
                <label style="font-size:12px; color:#cbd5e1; font-weight:800; margin-bottom:6px; display:block;"><i class="fa-solid fa-video" style="color:#60a5fa;"></i> Video Quality (MB Data):</label>
                <div class="input-wrapper" style="margin-bottom:12px; border:1px solid rgba(96,165,250,0.3);"><select id="quality" class="input" style="padding:10px;"></select></div>
                
                <label style="font-size:12px; color:#cbd5e1; font-weight:800; margin-bottom:6px; display:block;"><i class="fa-solid fa-music" style="color:#facc15;"></i> Audio Quality:</label>
                <div class="input-wrapper" style="margin-bottom:0; border:1px solid rgba(250,204,21,0.3);">
                    <select id="audioFmt" class="input" style="padding:10px;">
                        <option value="mp3">🎵 MP3 Format (320 kbps)</option><option value="m4a">🎵 M4A Format</option><option value="wav">🎵 WAV HQ Format</option>
                    </select>
                </div>
            </div>

            <div style="display:flex; gap:10px;">
                <button class="btn btn-green" style="font-size:13px; padding:12px; border-radius:10px;" onclick="startDownload('video')"><i class="fa-solid fa-video"></i> Save Video</button>
                <button class="btn btn-orange" style="font-size:13px; padding:12px; border-radius:10px;" onclick="startDownload('audio')"><i class="fa-solid fa-music"></i> Save Audio</button>
            </div>
        </div>
    </div>

    <!-- SEARCH SECTION -->
    <div id="search" class="section">
        <div id="searchMain">
            <div class="input-wrapper" style="background: rgba(0,0,0,0.6); border-radius: 20px;">
                <input type="text" id="searchInput" class="input" placeholder="🔍 Search YouTube..." onkeypress="if(event.key === 'Enter') doSearch(true)">
            </div>
            <div id="searchResults" style="margin-top: 15px;"></div>
            <div id="searchLoader" style="display:none; text-align:center; padding:15px; font-weight:bold; color:#facc15;"><i class="fa-solid fa-spinner fa-spin"></i> Loading Data...</div>
        </div>

        <div id="searchPlayerMode" style="display:none;">
            <div class="glass-panel" style="padding: 0; overflow: hidden; margin-bottom: 20px; border-radius: 15px;">
                <div style="background: rgba(15,23,42,0.9); padding: 10px 15px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid rgba(255,255,255,0.1);">
                    <button onclick="closeYtPlayer()" style="background:transparent; border:none; color:#60a5fa; font-weight:900; font-size:14px; cursor:pointer; display:flex; align-items:center; gap:5px;"><i class="fa-solid fa-chevron-down"></i> Minimise</button>
                    <span style="color:#facc15; font-size:12px; font-weight:900;"><i class="fa-brands fa-youtube" style="color:#ef4444; font-size:14px;"></i> Watch Video</span>
                </div>
                <div style="width: 100%; aspect-ratio: 16/9; background: #000;" id="ytPlayerWrapper"></div>
                <div style="padding: 15px;">
                    <h3 id="ytPlayerTitle" style="font-size:16px; font-weight:900; line-height:1.4; margin-bottom:8px; text-shadow:1px 1px 2px black;">Video Title</h3>
                    <p style="font-size:12px; color:#cbd5e1; font-weight:700; margin-bottom:15px;" id="ytPlayerViews">0 views</p>
                    <div style="display:flex; align-items:center; gap:12px; margin-bottom:15px;">
                        <div style="width: 38px; height: 38px; border-radius: 50%; background: linear-gradient(135deg, #facc15, #f87171); display:flex; align-items:center; justify-content:center; font-weight:900; font-size:16px; color:#0b0f19;" id="ytPlayerUploaderInitial">Y</div>
                        <div style="font-size:14px; font-weight:800; text-shadow:1px 1px 2px black;" id="ytPlayerUploader">Channel Name</div>
                    </div>
                    <div style="display:flex; gap:10px; overflow-x:auto; padding-bottom:5px; margin-bottom:10px; scrollbar-width: none;">
                        <div class="action-btn"><i class="fa-regular fa-thumbs-up"></i> Like</div>
                        <div class="action-btn"><i class="fa-solid fa-share"></i> Share</div>
                        <div class="action-btn" onclick="toggleYtDownloadBox()" style="background: rgba(59, 130, 246, 0.3); border-color: #60a5fa;"><i class="fa-solid fa-download"></i> Download</div>
                    </div>
                    <div id="ytDownloadBox" style="display:none; background:rgba(0,0,0,0.4); border-radius:12px; border:1px solid rgba(255,255,255,0.1); padding:15px; margin-top:10px; animation: fadeIn 0.3s ease-out;"></div>
                </div>
            </div>
            <div style="padding: 5px;">
                <h3 style="font-size:15px; font-weight:900; margin-bottom:15px; color:#34d399;"><i class="fa-solid fa-list-ul"></i> Up Next (Related)</h3>
                <div id="ytRelatedVideos"></div>
                <div id="ytRelatedLoader" style="display:none; text-align:center; padding:10px; color:#facc15; font-weight:bold;"><i class="fa-solid fa-spinner fa-spin"></i> Loading...</div>
            </div>
        </div>
    </div>

    <!-- BATCH SECTION -->
    <div id="batch" class="section">
        <div class="glass-panel card">
            <label style="font-size:13px; font-weight:800;">Ek se jyada links dalein (Har line me ek):</label>
            <div class="input-wrapper" style="margin-top:10px;">
                <textarea id="batchUrls" class="input" rows="8" style="resize:vertical;" placeholder="https://..."></textarea>
            </div>
            <button class="btn" onclick="fetchBatchInfo()"><i class="fa-solid fa-list-check"></i> Verify Links</button>
            <div id="batchResultsWrapper" style="display:none;">
                <div id="batchResults" class="glass-inset" style="margin-top:15px; padding:15px; max-height:200px; overflow-y:auto;"></div>
                <label style="font-size:12px; color:#cbd5e1; font-weight:800; display:block; margin-top:15px;">Batch Quality:</label>
                <div class="input-wrapper" style="margin-top:8px;">
                    <select id="batchQuality" class="input" style="padding:10px;">
                        <option value="best">🌟 Best Auto Quality</option>
                        <option value="bestvideo[height<=1080]+bestaudio/best">🎬 1080p Max</option>
                        <option value="bestvideo[height<=720]+bestaudio/best">🎬 720p HD</option>
                    </select>
                </div>
                <button class="btn btn-green" onclick="startBatchDownload()"><i class="fa-solid fa-download"></i> Start Batch Download</button>
            </div>
        </div>
    </div>

    <!-- SETTINGS SECTION -->
    <div id="settings" class="section">
        <div class="glass-panel card">
            <h3 style="color:#60a5fa; font-size:15px; font-weight:900;"><i class="fa-solid fa-chart-pie"></i> Server Status</h3>
            <div id="dashData" style="font-size:13px; margin-top:15px; line-height:2; font-weight:700;">Loading...</div>
        </div>
        <div class="glass-panel card">
            <h3 style="color:#34d399; font-size:15px; font-weight:900;"><i class="fa-solid fa-hard-drive"></i> Storage Status</h3>
            <div id="storageBox" style="font-size:13px; margin-top:15px; line-height:2; font-weight:700;">Loading...</div>
        </div>
    </div>

    <!-- DOWNLOADS PROGRESS -->
    <div id="downloads" class="section">
        <div class="glass-panel card" style="padding:15px;">
            <h3 style="font-size:15px; margin-bottom:15px; color:#60a5fa; font-weight:900;"><i class="fa-solid fa-server"></i> Active Downloads</h3>
            <div id="tasksList" style="font-size:13px; color:#94a3b8; font-weight:700; text-align:center;">Koi active download nahi hai.</div>
        </div>
    </div>

    <!-- PLAYER -->
    <div id="player" class="section">
        <div class="glass-panel card" style="padding:15px;">
            <h3 style="font-size:15px; margin-bottom:15px; font-weight:900;"><i class="fa-solid fa-play-circle"></i> Local Media Player</h3>
            
            <!-- Beautiful Smart Player UI -->
            <div id="mediaContainer" style="display:none; margin-bottom:20px; background: rgba(0,0,0,0.6); padding: 15px; border-radius: 15px; border: 1px solid rgba(255,255,255,0.1); text-align: center;">
                <h4 id="nowPlayingTitle" style="color: #60a5fa; font-size: 14px; margin-bottom: 10px; font-weight: 800; text-shadow: 1px 1px 2px black; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;">Playing...</h4>
                
                <video id="vidPlayer" controls style="width:100%; border-radius:10px; display:none; background:#000; box-shadow: 0 4px 15px rgba(0,0,0,0.6);"></video>
                
                <div id="audioVisualizer" style="display:none; width: 100%; aspect-ratio: 16/9; background: linear-gradient(135deg, #1e3a8a, #3b82f6); border-radius: 10px; align-items: center; justify-content: center; box-shadow: 0 4px 15px rgba(0,0,0,0.6); margin-bottom: 10px;">
                    <i class="fa-solid fa-music fa-beat" style="font-size: 40px; color: white; text-shadow: 0 0 15px rgba(255,255,255,0.5);"></i>
                </div>
                <audio id="audPlayer" controls style="width:100%; display:none; margin-top:10px; outline: none; border-radius: 20px;"></audio>
            </div>
            
            <button class="btn" style="background:rgba(0,0,0,0.5); font-size:13px; padding:12px;" onclick="loadFiles()"><i class="fa-solid fa-rotate"></i> Refresh Library</button>
            <div id="fileList" style="margin-top:15px;"></div>
        </div>
    </div>

    <!-- HISTORY -->
    <div id="history" class="section">
        <div class="glass-panel card" style="padding:15px;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px;">
                <h3 style="font-size:15px; font-weight:900;"><i class="fa-solid fa-clock-rotate-left"></i> History Log</h3>
                <div style="display:flex; gap:10px;">
                    <button class="btn" style="width:auto; padding:8px 12px; margin:0; border-radius:8px;" onclick="window.open('/export/history')"><i class="fa-solid fa-file-csv"></i></button>
                    <button class="btn btn-warn" style="width:auto; padding:8px 12px; margin:0; border-radius:8px;" onclick="clearHistory()"><i class="fa-solid fa-trash"></i></button>
                </div>
            </div>
            <div id="historyList"></div>
        </div>
    </div>
</div>

<!-- NAV BAR FLUSH BOTTOM -->
<div class="nav-bar">
    <div class="nav-btn active" onclick="switchNav('home', this)"><i class="fa-solid fa-house"></i>Home</div>
    <div class="nav-btn" onclick="switchNav('downloads', this)"><i class="fa-solid fa-circle-down"></i>Downloads</div>
    <div class="nav-btn" onclick="switchNav('player', this); loadFiles();"><i class="fa-solid fa-film"></i>Player</div>
    <div class="nav-btn" onclick="switchNav('history', this); loadHistory();"><i class="fa-solid fa-clock-rotate-left"></i>History</div>
</div>

<script>
    const api = {
        get: async (url) => {
            try {
                let r = await fetch(url);
                if (!r.ok) throw new Error("HTTP error " + r.status);
                return await r.json();
            } catch(e) { console.error(e); return null; }
        },
        post: async (url, data) => {
            try {
                let r = await fetch(url, { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data || {}) });
                let json = await r.json();
                if(!r.ok || json.error) throw new Error(json.error || "Error " + r.status);
                return json;
            } catch(e) { throw e; }
        }
    };

    function showToast(msg, isError = false) {
        let toast = document.getElementById('toastMsg');
        if(!toast) {
            toast = document.createElement('div');
            toast.id = 'toastMsg';
            toast.style.cssText = 'position:fixed; top:20px; left:50%; transform:translateX(-50%); background:rgba(15,23,42,0.95); color:white; padding:10px 20px; border-radius:25px; border:1px solid rgba(255,255,255,0.2); font-weight:bold; font-size:12px; z-index:9999; box-shadow:0 5px 15px rgba(0,0,0,0.5); text-align:center; transition:0.3s; white-space:nowrap;';
            document.body.appendChild(toast);
        }
        toast.style.borderColor = isError ? '#ef4444' : '#34d399';
        toast.innerHTML = (isError ? '⚠️ ' : '✅ ') + msg;
        toast.style.display = 'block';
        toast.style.opacity = '1';
        setTimeout(() => { toast.style.opacity = '0'; setTimeout(() => toast.style.display = 'none', 300); }, 2500);
    }

    /* Hindi Dates Formatting */
    function updateClock() {
        const now = new Date();
        const days = ['रविवार', 'सोमवार', 'मंगलवार', 'बुधवार', 'गुरुवार', 'शुक्रवार', 'शनिवार'];
        let h = now.getHours(), m = now.getMinutes(), s = now.getSeconds();
        const ampm = h >= 12 ? 'PM' : 'AM'; h = h % 12; h = h ? h : 12; 
        m = m < 10 ? '0'+m : m; s = s < 10 ? '0'+s : s;
        let clockEl = document.getElementById('liveClock');
        if(clockEl) clockEl.innerHTML = `<i class="fa-regular fa-clock" style="color:#34d399;"></i> ${days[now.getDay()]}, ${h}:${m}:${s} ${ampm}`;
    }
    setInterval(updateClock, 1000); updateClock();

    function formatViews(num) {
        if (!num || isNaN(num)) return "Trending";
        if (num >= 1000000) return (num / 1000000).toFixed(1) + 'M';
        if (num >= 1000) return (num / 1000).toFixed(1) + 'K';
        return num.toString();
    }

    let activeMeta = null;
    let searchMetaMap = {}; 
    
    function switchTab(id, el) { 
        document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active')); if(el) el.classList.add('active'); 
        document.querySelectorAll('.main > .section').forEach(s=>s.classList.remove('active')); document.getElementById(id).classList.add('active'); 
        if(id=='settings') { loadStorage(); loadDashboard(); }
        
        if(id === 'search' && document.getElementById('searchResults').innerHTML.trim() === '') {
            document.getElementById('searchInput').value = "Trending in India";
            doSearch(true);
        }
    }
    
    function switchNav(id, el) { 
        document.querySelectorAll('.nav-btn').forEach(t=>t.classList.remove('active')); if(el) el.classList.add('active'); 
        document.querySelectorAll('.main > .section').forEach(s=>s.classList.remove('active')); 
        if(id === 'home') {
            document.getElementById('topTabs').style.display = 'flex';
            let activeTab = document.querySelector('.tab.active');
            if(activeTab) activeTab.click(); else switchTab('single', document.querySelector('.tab'));
        } else {
            document.getElementById('topTabs').style.display = 'none'; document.getElementById(id).classList.add('active'); 
        }
    }

    function clearLinkInput() { 
        document.getElementById('url').value = ''; document.getElementById('range').value = ''; 
        document.getElementById('detailsCard').style.display = 'none'; activeMeta = null; 
        showToast("Link Clear Ho Gaya!");
    }

    async function fetchInfo() {
        const url = document.getElementById('url').value; const range = document.getElementById('range').value;
        if(!url) return showToast('Kripya URL paste karein!', true);
        
        document.getElementById('detailsCard').style.display = 'block'; document.getElementById('playlistItems').style.display = 'none';
        document.getElementById('namingOptions').style.display = 'none';
        document.getElementById('vTitle').innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Data fetch ho raha hai...';
        document.getElementById('quality').innerHTML = '<option>Qualities loading...</option>';
        showToast("Fetching Started...");

        try {
            let data = await api.post('/api/fetch', {url, range});
            activeMeta = data; 
            let isPlaylist = activeMeta.mode === 'playlist' || activeMeta.mode === 'channel';
            let statsHtml = isPlaylist ? `(Total Videos: ${activeMeta.total_count} | Selected: ${activeMeta.count})` : '';
            
            document.getElementById('vTitle').innerHTML = isPlaylist ? `📂 [${activeMeta.mode.toUpperCase()}] ${activeMeta.title} <br><span style="font-size:12px; color:#34d399; font-weight:800; display:block; margin-top:8px;">${statsHtml}</span>` : `🎬 ${activeMeta.title}`;
                
            if(isPlaylist) {
                document.getElementById('namingOptions').style.display = 'block';
                if(activeMeta.playlist_items && activeMeta.playlist_items.length > 0) {
                    let pHtml = '<div style="color:#60a5fa; font-weight:900; margin-bottom:10px; font-size:13px;"><i class="fa-solid fa-list-ol"></i> Selected Playlist:</div>';
                    activeMeta.playlist_items.forEach((item, idx) => { pHtml += `<div class="p-item"><span style="color:#facc15; font-weight:900;">${idx+1}.</span> <span>${item}</span></div>`; });
                    document.getElementById('playlistItems').innerHTML = pHtml; document.getElementById('playlistItems').style.display = 'block';
                }
            }
            
            const sel = document.getElementById('quality'); sel.innerHTML = '<option value="best" selected>🌟 Best Auto Quality Filtered</option>';
            if(activeMeta.formats) { activeMeta.formats.forEach((f) => { sel.innerHTML += `<option value="${f.format_id}">🎬 ${f.label} [Est: ${f.size_str}]</option>`; }); }
            showToast("Data Fetch Success!");
        } catch(e) {
            showToast(e.message || "Fetch Fail! Link check karein.", true); 
            document.getElementById('detailsCard').style.display = 'none'; 
        }
    }

    async function startDownload(type) {
        if(!activeMeta) return showToast("Pehle Link Fetch Karein!", true);
        let namingStyle = document.querySelector('input[name="name_style"]:checked') ? document.querySelector('input[name="name_style"]:checked').value : 'full_title';
        try {
            await api.post('/api/download', { meta: activeMeta, type: type, format_id: document.getElementById('quality').value, audio_fmt: document.getElementById('audioFmt').value, naming_style: namingStyle });
            showToast("Download Queue me add ho gaya!");
            switchNav('downloads', document.querySelectorAll('.nav-btn')[1]);
        } catch(e) { showToast('Download start nahi ho saka!', true); }
    }

    setInterval(async () => {
        let tasks = await api.get('/api/status'); 
        if(!tasks) return;
        let html = ''; let hasTasks = false;
        
        for(let id in tasks) {
            hasTasks = true; let t = tasks[id];
            html += `<div class="glass-inset progress-box">
                <div style="display:flex; justify-content:space-between; align-items:flex-start; margin-bottom:10px;">
                    <span style="font-weight:900; color:#facc15; font-size:13px; word-break: break-word; width:70%; line-height:1.3; text-shadow:1px 1px 2px black;">${t.title}</span>
                    <div style="display:flex; gap:6px;">
                        ${t.is_active ? `
                        <button style="background:rgba(245, 158, 11, 0.8); border:1px solid rgba(255,255,255,0.4); color:white; padding:6px 10px; border-radius:8px; cursor:pointer;" onclick="api.post('/api/pause', {task_id: '${id}'}); showToast('Paused!')"><i class="fa-solid fa-pause"></i></button>
                        <button style="background:rgba(16, 185, 129, 0.8); border:1px solid rgba(255,255,255,0.4); color:white; padding:6px 10px; border-radius:8px; cursor:pointer;" onclick="api.post('/api/resume', {task_id: '${id}'}); showToast('Resumed!')"><i class="fa-solid fa-play"></i></button>
                        <button style="background:rgba(239, 68, 68, 0.8); border:1px solid rgba(255,255,255,0.4); color:white; padding:6px 10px; border-radius:8px; cursor:pointer;" onclick="api.post('/api/cancel', {task_id: '${id}'}); showToast('Cancelled!')"><i class="fa-solid fa-xmark"></i></button>` : ''}
                    </div>
                </div>
                <div style="font-size:12px; font-weight:800; color:white; margin-bottom:5px; text-shadow:1px 1px 2px black;">${t.status}</div>
                <div class="progress-bar"><div class="progress-fill" style="width:${t.percent}%;"></div><div class="progress-text">${t.percent}%</div></div>
                <div style="display:flex; justify-content:space-between; margin-top:8px; font-size:10px; color:#facc15; font-weight:900; text-shadow:1px 1px 2px black;">
                    <span>⬇️ ${t.dl_size || '0 MB'} / ${t.total_size || 'Unknown'}</span>
                    <span>Baaki: ${t.rem_size || 'Unknown'}</span>
                </div>
                <div style="display:flex; justify-content:space-between; margin-top:6px;">
                    <div style="font-size:11px; color:#34d399; font-weight:900; text-shadow:1px 1px 2px black;">⚡ ${t.speed}</div>
                    <div style="font-size:11px; color:#60a5fa; font-weight:900; text-shadow:1px 1px 2px black;">⏳ Time: ${t.eta}</div>
                </div>
            </div>`;
        }
        document.getElementById('tasksList').innerHTML = hasTasks ? html : '<div style="padding:15px; text-align:center;">Koi active download nahi hai.</div>';
    }, 1000);

    /* 🚀 GLOBAL INFINITE SCROLL LOGIC */
    let currentSearchQuery = ""; let currentSearchPage = 1; let isSearching = false;
    let currentRelatedQuery = ""; let currentRelatedPage = 1; let isRelatedSearching = false; let currentVideoId = "";

    async function doSearch(isNew = false) {
        if(isNew) {
            currentSearchQuery = document.getElementById('searchInput').value || "Trending in India";
            currentSearchPage = 1; document.getElementById('searchResults').innerHTML = "";
            document.getElementById('mainContainer').scrollTo({ top: 0, behavior: 'smooth' });
        }
        if(!currentSearchQuery || isSearching) return;
        isSearching = true; document.getElementById('searchLoader').style.display = "block";
        
        try {
            let data = await api.post('/api/search', {query: currentSearchQuery, page: currentSearchPage});
            if(data.results.length === 0) {
                if(currentSearchPage === 1) document.getElementById('searchResults').innerHTML = '<div style="text-align:center; margin-top:20px; font-weight:bold;">Koi result nahi mila!</div>';
            } else {
                let html = "";
                data.results.forEach(v => {
                    let thumb = v.thumbnails && v.thumbnails.length > 0 ? v.thumbnails[v.thumbnails.length-1].url : 'https://via.placeholder.com/320x180?text=No+Image';
                    let mins = Math.floor((v.duration || 0) / 60); let secs = (v.duration || 0) % 60;
                    let durStr = v.duration ? `${mins}:${secs.toString().padStart(2, '0')}` : 'Live';
                    let viewsStr = formatViews(v.view_count);
                    
                    let safeTitle = v.title ? v.title.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "Video";
                    let safeUploader = v.uploader ? v.uploader.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "YouTube";

                    html += `
                    <div class="yt-home-card" onclick="openYouTubeStyle('${v.id}', '${safeTitle}', '${safeUploader}', '${v.view_count}')">
                        <div style="position:relative; width:100%; aspect-ratio:16/9;">
                            <img src="${thumb}" style="width:100%; height:100%; object-fit:cover;">
                            <div style="position:absolute; bottom:8px; right:8px; background:rgba(0,0,0,0.8); color:white; font-size:10px; font-weight:bold; padding:3px 6px; border-radius:4px;">${durStr}</div>
                        </div>
                        <div style="padding: 12px; display: flex; gap: 10px; align-items: flex-start;">
                            <div style="width: 36px; height: 36px; border-radius: 50%; background: linear-gradient(135deg, #facc15, #f87171); display:flex; align-items:center; justify-content:center; font-weight:900; font-size:16px; color:#0b0f19; flex-shrink:0;">${safeUploader.charAt(0).toUpperCase()}</div>
                            <div style="flex:1;">
                                <div style="font-size:14px; font-weight:800; text-shadow:1px 1px 2px black; line-height:1.3; margin-bottom:4px; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;">${v.title}</div>
                                <div style="font-size:11px; color:#cbd5e1; font-weight:600;">${v.uploader || 'YouTube'} • ${viewsStr} views</div>
                            </div>
                        </div>
                    </div>`;
                });
                document.getElementById('searchResults').innerHTML += html; 
                currentSearchPage++;
            }
        } catch (e) {}
        isSearching = false; document.getElementById('searchLoader').style.display = "none";
    }

    document.getElementById('mainContainer').addEventListener('scroll', function() {
        if(this.scrollTop + this.clientHeight >= this.scrollHeight - 150) {
            let searchTabActive = document.getElementById('search').classList.contains('active');
            if (searchTabActive) {
                if (document.getElementById('searchPlayerMode').style.display === 'block') {
                    loadMoreRelated(); 
                } else {
                    doSearch(false); 
                }
            }
        }
    });

    function openYouTubeStyle(id, title, uploader, viewsCount) {
        document.getElementById('searchMain').style.display = 'none';
        document.getElementById('searchPlayerMode').style.display = 'block';
        document.getElementById('mainContainer').scrollTo({ top: 0, behavior: 'smooth' });
        
        document.getElementById('ytPlayerWrapper').innerHTML = `<iframe width="100%" height="100%" src="https://www.youtube.com/embed/${id}?autoplay=1" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe>`;
        document.getElementById('ytDownloadBox').style.display = 'none'; document.getElementById('ytDownloadBox').innerHTML = '';
        
        document.getElementById('ytPlayerTitle').innerText = title;
        document.getElementById('ytPlayerUploaderInitial').innerText = uploader ? uploader.charAt(0).toUpperCase() : 'Y';
        document.getElementById('ytPlayerUploader').innerText = uploader;
        document.getElementById('ytPlayerViews').innerText = formatViews(viewsCount) + " views";
        
        currentVideoId = id;
        currentRelatedQuery = title.split(' ').slice(0, 3).join(' '); 
        currentRelatedPage = 1;
        document.getElementById('ytRelatedVideos').innerHTML = '';
        loadMoreRelated();
    }

    function closeYtPlayer() {
        document.getElementById('searchPlayerMode').style.display = 'none';
        document.getElementById('searchMain').style.display = 'block';
        document.getElementById('ytPlayerWrapper').innerHTML = ''; 
    }

    function toggleYtDownloadBox() {
        let box = document.getElementById('ytDownloadBox');
        if (box.style.display === 'none' || box.style.display === '') {
            box.style.display = 'block';
            if (box.innerHTML.trim() === "") fetchYtPlayerFormats(currentVideoId);
        } else box.style.display = 'none';
    }

    async function fetchYtPlayerFormats(id) {
        let box = document.getElementById('ytDownloadBox');
        box.innerHTML = '<div style="text-align:center; font-weight:bold; color:#34d399; padding:10px;"><i class="fa-solid fa-spinner fa-spin"></i> Video details aur Size (MB) nikal raha hai...</div>';
        
        try {
            let data = await api.post('/api/fetch', {url: 'https://www.youtube.com/watch?v=' + id, range: ''});
            searchMetaMap[id] = data; 
            
            let selHtml = `<select id="q-yt-${id}" class="input" style="padding:10px; font-size:12px; width:100%; margin-bottom:10px; border-radius:8px; background: rgba(0,0,0,0.6); color: white; border: 1px solid rgba(255,255,255,0.2);"><option value="best" selected>🌟 Best Auto Quality</option>`;
            if(data.formats) { data.formats.forEach(f => { selHtml += `<option value="${f.format_id}">🎬 ${f.label} [Size: ${f.size_str}]</option>`; }); }
            selHtml += `</select>`;
            
            let audHtml = `<select id="a-yt-${id}" class="input" style="padding:10px; font-size:12px; width:100%; margin-bottom:15px; border-radius:8px; background: rgba(0,0,0,0.6); color: white; border: 1px solid rgba(255,255,255,0.2);">
                <option value="mp3">🎵 MP3 Format (320 kbps)</option><option value="m4a">🎵 M4A Format</option>
            </select>`;
            
            box.innerHTML = `
                <label style="font-size:12px; color:#cbd5e1; font-weight:bold; margin-bottom:6px; display:block;"><i class="fa-solid fa-video" style="color:#60a5fa;"></i> Select Video Quality (MB Data):</label>
                ${selHtml}
                <label style="font-size:12px; color:#cbd5e1; font-weight:bold; margin-bottom:6px; display:block;"><i class="fa-solid fa-music" style="color:#facc15;"></i> Select Audio Quality:</label>
                ${audHtml}
                <div style="display:flex; gap:10px;">
                    <button class="btn btn-green" style="padding:12px; font-size:13px; margin:0; flex:1; border-radius:10px;" onclick="executeYtDl('${id}', 'video')"><i class="fa-solid fa-download"></i> Save Video</button>
                    <button class="btn btn-orange" style="padding:12px; font-size:13px; margin:0; flex:1; border-radius:10px;" onclick="executeYtDl('${id}', 'audio')"><i class="fa-solid fa-music"></i> Save Audio</button>
                </div>
            `;
        } catch(e) {
            box.innerHTML = `<button class="btn btn-warn" style="padding:10px; width:100%; border-radius:10px; font-size:12px;" onclick="fetchYtPlayerFormats('${id}')"><i class="fa-solid fa-rotate-right"></i> Fetch Fail! Firse Try Karein.</button>`;
        }
    }

    async function loadMoreRelated() {
        if(isRelatedSearching || !currentRelatedQuery) return;
        isRelatedSearching = true; document.getElementById('ytRelatedLoader').style.display = 'block';
        
        try {
            let data = await api.post('/api/search', {query: currentRelatedQuery + " video", page: currentRelatedPage});
            let html = "";
            
            if(data.results) {
                data.results.forEach(v => {
                    if (v.id === currentVideoId) return; 
                    let thumb = v.thumbnails && v.thumbnails.length > 0 ? v.thumbnails[v.thumbnails.length-1].url : 'https://via.placeholder.com/320x180?text=No+Image';
                    let mins = Math.floor((v.duration || 0) / 60); let secs = (v.duration || 0) % 60;
                    let durStr = v.duration ? `${mins}:${secs.toString().padStart(2, '0')}` : 'Live';
                    let viewsStr = formatViews(v.view_count);
                    let safeTitle = v.title ? v.title.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "Video";
                    let safeUploader = v.uploader ? v.uploader.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "YouTube";

                    html += `
                    <div class="glass-inset" style="display:flex; gap:10px; margin-bottom:12px; padding:10px; border-radius:12px; cursor:pointer; background:rgba(0,0,0,0.3); align-items:flex-start;" onclick="openYouTubeStyle('${v.id}', '${safeTitle}', '${safeUploader}', '${v.view_count}')">
                        <div style="position:relative; width:130px; flex-shrink:0;">
                            <img src="${thumb}" style="width:100%; aspect-ratio:16/9; object-fit:cover; border-radius:8px;">
                            <div style="position:absolute; bottom:4px; right:4px; background:rgba(0,0,0,0.8); color:white; font-size:9px; font-weight:bold; padding:2px 4px; border-radius:4px;">${durStr}</div>
                        </div>
                        <div style="flex:1; overflow:hidden; display:flex; flex-direction:column; justify-content:center;">
                            <div style="font-size:13px; font-weight:800; text-shadow:1px 1px 2px black; line-height:1.4; margin-bottom:4px; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;">${v.title}</div>
                            <div style="font-size:10px; color:#cbd5e1; font-weight:700; margin-bottom:2px;">${v.uploader || 'YouTube'}</div>
                            <div style="font-size:10px; color:#94a3b8; font-weight:600;">${viewsStr} views</div>
                        </div>
                    </div>`;
                });
                document.getElementById('ytRelatedVideos').innerHTML += html; currentRelatedPage++;
            }
        } catch(e) {}
        isRelatedSearching = false; document.getElementById('ytRelatedLoader').style.display = 'none';
    }

    async function executeYtDl(id, type) {
        let meta = searchMetaMap[id];
        let q = document.getElementById(`q-yt-${id}`).value;
        let a = document.getElementById(`a-yt-${id}`).value;
        try {
            await api.post('/api/download', { meta: meta, type: type, format_id: q, audio_fmt: a, naming_style: 'full_title' });
            showToast("Video Download Queue me add ho gaya!");
            switchNav('downloads', document.querySelectorAll('.nav-btn')[1]);
        } catch(e) { showToast('Download start nahi ho paya!', true); }
    }

    let currentBatchUrls = [];
    async function fetchBatchInfo() {
        const urls = document.getElementById('batchUrls').value.split('\\n').filter(u=>u.trim());
        if(!urls.length) return showToast('Links enter karein!', true);
        
        document.getElementById('batchResultsWrapper').style.display = 'block';
        document.getElementById('batchResults').innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Links verify ho rahe hain...';
        document.getElementById('batchDownloadBtn').style.display = 'none';
        
        try {
            let data = await api.post('/api/batch_fetch', {urls: urls});
            currentBatchUrls = data;
            let html = '<div style="margin-bottom:10px; font-weight:900; color:#facc15;">🎬 Fetched Videos List:</div>';
            data.forEach((item) => {
                html += `<div style="font-size:12px; margin-bottom:8px; border-bottom:1px dashed rgba(255,255,255,0.2); padding-bottom:5px; font-weight:bold; color:#34d399;">✅ ${item.title}</div>`;
            });
            document.getElementById('batchResults').innerHTML = html;
            document.getElementById('batchDownloadBtn').style.display = 'block';
            showToast("Batch Links verified!");
        } catch(e) {
            document.getElementById('batchResults').innerHTML = 'Links fetch karne me error aaya. Internet check karein!';
            showToast("Batch Fetch Failed!", true);
        }
    }

    async function startBatchDownload() {
        if(!currentBatchUrls.length) return;
        let urls = currentBatchUrls.map(x => x.url);
        let quality = document.getElementById('batchQuality').value;
        await api.post('/api/download', { meta: {mode:'batch', urls:urls, title:'Batch Package'}, type: 'video', format_id: quality, audio_fmt: 'mp3', naming_style: 'full_title' });
        showToast('Batch downloads start ho gaye!');
        document.getElementById('batchUrls').value = ''; document.getElementById('batchResultsWrapper').style.display = 'none';
        switchNav('downloads', document.querySelectorAll('.nav-btn')[1]);
    }

    async function loadHistory() {
        let data = await api.get('/api/history'); 
        if(!data) return;
        let html = '';
        data.forEach(h => {
            let icon = h.type === 'audio' ? 'fa-music' : 'fa-video'; 
            let color = h.type === 'audio' ? '#facc15' : '#34d399';
            let safeTitle = h.title ? h.title.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "Video";
            
            // 🚀 SMART HISTORY PLAY BUTTON
            html += `
            <div class="glass-inset media-item" style="border-left: 4px solid ${color}; padding: 12px; align-items:center;">
                <div style="flex:1; padding-right:10px;">
                    <div style="word-break: break-word; font-weight:900; font-size:13px; margin-bottom:6px; line-height: 1.4;"><i class="fa-solid ${icon}" style="margin-right:6px; color:${color};"></i>${h.title}</div>
                    <div style="font-size:10px; color:#cbd5e1; font-weight:800;">🕒 ${h.date} • ${h.type.toUpperCase()} • ${h.size}</div>
                </div>
                <button class="btn btn-green" style="width:40px; height:40px; padding:0; margin:0; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;" onclick="playFromHistory('${safeTitle}', '${h.type}')"><i class="fa-solid fa-play" style="margin-left:3px;"></i></button>
            </div>`;
        });
        document.getElementById('historyList').innerHTML = html || '<div style="text-align:center; padding:15px; font-weight:bold;">Koi history records nahi milen.</div>';
    }

    async function clearHistory() { 
        if(confirm("Kya aap saari download history delete karna chahte hain?")) { 
            await api.post('/api/clear_history', {}); loadHistory(); showToast("History Clear Ho Gayi!");
        } 
    }

    async function loadFiles() {
        let data = await api.get('/api/files'); 
        if(!data) return;
        let html = '';
        data.forEach(f => {
            let icon = f.type == 'audio' ? 'fa-music' : 'fa-film'; 
            let color = f.type == 'audio' ? '#facc15' : '#34d399';
            let safeName = f.name ? f.name.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "Unknown";
            
            html += `
            <div class="glass-inset media-item" style="padding:12px;">
                <div style="flex:1; padding-right:10px; word-break:break-word; font-weight:800; font-size:13px; line-height:1.4;"><i class="fa-solid ${icon}" style="color:${color}; margin-right:8px;"></i>${f.name}</div>
                <div style="display:flex; gap:6px;">
                    <button class="btn btn-green" style="width:auto; padding:8px 12px; margin:0; font-size:11px;" onclick="playMedia('${f.type}', '${f.path}', '${safeName}')"><i class="fa-solid fa-play"></i> Play</button>
                    <button class="btn btn-warn" style="width:auto; padding:8px 12px; margin:0; font-size:11px;" onclick="deleteFile('${f.path}')"><i class="fa-solid fa-trash"></i></button>
                </div>
            </div>`;
        });
        document.getElementById('fileList').innerHTML = html || '<div style="text-align:center; padding:15px; font-weight:bold;">Storage folder khali hai.</div>';
    }

    // 🚀 SMART HISTORY PLAYER (Dhoond kar chalayega)
    async function playFromHistory(title, type) {
        showToast("Storage me file dhoondh raha hai...");
        let data = await api.get('/api/files');
        if(!data) return;
        
        let searchStr = title.replace(/[^a-zA-Z0-9]/g, "").toLowerCase().substring(0, 15);
        let match = data.find(f => f.type === type && f.name.replace(/[^a-zA-Z0-9]/g, "").toLowerCase().includes(searchStr));
        
        if(match) {
            let safeName = match.name ? match.name.replace(/'/g, "\\'").replace(/"/g, "&quot;") : "Playing";
            switchNav('player', document.querySelectorAll('.nav-btn')[2]);
            playMedia(match.type, match.path, safeName);
        } else {
            showToast("File storage me nahi mili (Shayad delete ho gayi hai)", true);
        }
    }

    function playMedia(type, path, name) {
        document.getElementById('mediaContainer').style.display = 'block'; 
        let v = document.getElementById('vidPlayer'); let a = document.getElementById('audPlayer');
        let vis = document.getElementById('audioVisualizer'); let titleEl = document.getElementById('nowPlayingTitle');
        
        v.style.display = 'none'; a.style.display = 'none'; vis.style.display = 'none';
        v.pause(); a.pause(); titleEl.innerText = name || "Playing Media...";
        
        if(type === 'audio') { 
            a.src = '/play/' + path; vis.style.display = 'flex'; a.style.display = 'block'; a.play(); 
        } else { 
            v.src = '/play/' + path; v.style.display = 'block'; v.play(); 
        }
        showToast("Playing Media...");
        document.getElementById('mainContainer').scrollTo({ top: 0, behavior: 'smooth' });
    }

    async function deleteFile(path) { 
        if(confirm("Is file ko permanently delete karein?")) { 
            await api.post('/api/delete', {path: path}); loadFiles(); showToast("File Delete Ho Gayi!");
        } 
    }

    async function loadStorage(){ 
        let data = await api.get('/api/storage'); 
        if(data) document.getElementById('storageBox').innerHTML = `Total Storage: <b>${data.total} GB</b><br>Used Space: <b>${data.used} GB</b><br>Free Space: <b style="color:#34d399; font-size:15px;">${data.free} GB</b>`; 
    }
    
    async function loadDashboard(){ 
        let data = await api.get('/api/dashboard'); 
        if(data) document.getElementById('dashData').innerHTML = `📥 Downloads Total: <b>${data.downloads}</b><br>🎬 Saved Videos: <b>${data.videos}</b><br>🎵 Saved Music: <b>${data.music}</b><br>⚡ Active Tasks: <b style="color:#60a5fa;">${data.active}</b>`; 
    }
    
    loadStorage(); loadDashboard();
</script>
</body>
</html>
"""

# =========================================================
# ⚙️ FLASK API ROUTES
# =========================================================
@app.route('/')
def home():
    get_current_user() # Force auto-login
    return render_template_string(HTML_UI, username=session.get('username', 'Randhir Kumar'))

@app.route('/api/search', methods=['POST'])
def search_api():
    get_current_user()
    query = request.json.get('query')
    page = int(request.json.get('page', 1))
    import yt_dlp
    opts = { "extract_flat": True, "quiet": True, "socket_timeout": 10 }
    try:
        limit = page * 10
        with yt_dlp.YoutubeDL(opts) as ydl: info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        start_idx = (page - 1) * 10
        current = info.get('entries', [])[start_idx:start_idx+10]
        res = [{"title": e.get('title'), "id": e.get('id'), "duration": e.get('duration'), "uploader": e.get('uploader'), "view_count": e.get('view_count', 0), "thumbnails": e.get('thumbnails', [])} for e in current]
        return jsonify({"results": res})
    except Exception as e: return jsonify({"error": str(e)}), 400

@app.route('/api/batch_fetch', methods=['POST'])
def batch_fetch_api():
    get_current_user()
    urls = request.json.get('urls', [])
    res = []
    import yt_dlp
    opts = { "extract_flat": True, "quiet": True, "socket_timeout": 10, "cookiefile": COOKIES_PATH if os.path.exists(COOKIES_PATH) else None }
    with yt_dlp.YoutubeDL(opts) as ydl:
        for u in urls:
            try:
                info = ydl.extract_info(clean_youtube_url(u), download=False)
                res.append({"url": u, "title": info.get('title', 'Unknown Media')})
            except Exception: res.append({"url": u, "title": "❌ Invalid ya Private URL"})
    return jsonify(res)

def parse_formats(info):
    best = {}
    if 'formats' in info:
        dur = info.get('duration', 0) or 0
        audios = [f for f in info['formats'] if f.get('vcodec') == 'none' and f.get('acodec') != 'none']
        aud_size = sorted(audios, key=lambda x: x.get('tbr') or 0, reverse=True)[0].get('filesize', 0) if audios else 0
        for f in info['formats']:
            if f.get('vcodec') != 'none':
                h = f.get('height')
                if not h or h < 144: continue
                score = ((f.get('fps') or 0) * 10000) + (f.get('tbr') or 0)
                if h not in best or score > best[h]['score']:
                    v = f.get('filesize') or f.get('filesize_approx') or 0
                    if f.get('acodec') == 'none' and v > 0: v += aud_size
                    best[h] = {"format_id": f['format_id'], "label": f"{h}p ({f.get('ext', 'mp4')})", "size_str": f"{v/1024/1024:.1f} MB" if v > 0 else "Auto MB", "score": score, "height": h}
    fl = list(best.values())
    fl.sort(key=lambda x: x['height'], reverse=True)
    return fl

def get_single_video_formats(video_url):
    import yt_dlp
    opts = { "quiet": True, "socket_timeout": 15, "cookiefile": COOKIES_PATH if os.path.exists(COOKIES_PATH) else None }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
            return parse_formats(info)
    except:
        return []

@app.route('/api/fetch', methods=['POST'])
def fetch_api():
    get_current_user()
    import yt_dlp
    data = request.json
    url = clean_youtube_url(data.get('url')) 
    range_val = data.get('range', '').strip()
    
    opts = { "extract_flat": "in_playlist", "lazy_playlist": False, "playlistend": 5000, "quiet": True, "socket_timeout": 15, "ignoreerrors": True, "cookiefile": COOKIES_PATH if os.path.exists(COOKIES_PATH) else None }
    try:
        if "/@" in url or "/channel/" in url:
            c_url = url + "/videos" if not url.endswith("/videos") else url
            with yt_dlp.YoutubeDL(opts) as ydl: info = ydl.extract_info(c_url, download=False)
            ents = list(info.get("entries", []))
            urls = [e["url"] for e in ents if e and e.get("url")]
            p_items = [e.get("title", "Unknown") for e in ents if e]
            
            formats = get_single_video_formats(urls[0]) if urls else []
            return jsonify({"title": info.get("title","Channel"), "urls": urls, "formats": formats, "mode": "channel", "count": len(urls), "total_count": len(urls), "playlist_items": p_items})

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            urls, mode, p_items, o_count = [url], "single", [], 1
            if 'entries' in info:
                mode, o_count = "playlist", len(list(info.get('entries', [])))
                v_eps = set()
                if range_val:
                    for p in range_val.split(','):
                        if '-' in p: 
                            try: v_eps.update(range(int(p.split('-')[0]), int(p.split('-')[1]) + 1))
                            except Exception: pass
                        elif p.strip().isdigit(): v_eps.add(int(p.strip()))
                urls_data = []
                for idx, e in enumerate(list(info.get('entries', [])), 1):
                    if not e: continue
                    t = e.get('title', '')
                    m = re.search(r'(?:Ep|Part|Lec|#)\s*[-_:]?\s*0*(\d+)', t, re.IGNORECASE)
                    ep = int(m.group(1)) if m else (int([n for n in re.findall(r'\b\d+\b', t) if int(n) < 2000][-1]) if [n for n in re.findall(r'\b\d+\b', t) if int(n) < 2000] else idx)
                    
                    if not range_val or ep in v_eps: 
                        urls_data.append({"url": e.get('url') or f"https://www.youtube.com/watch?v={e['id']}", "title": t})
                        
                urls = [u['url'] for u in urls_data if u['url']]
                p_items = [u['title'] for u in urls_data]
                if not urls and range_val: return jsonify({"error": "Range not found!"}), 400

            formats = parse_formats(info) if mode == "single" else (get_single_video_formats(urls[0]) if urls else [])
            return jsonify({"title": info.get('title', 'Media'), "urls": urls, "formats": formats, "mode": mode, "count": len(urls), "total_count": o_count, "playlist_items": p_items})
            
    except Exception as e: return jsonify({"error": str(e)}), 400

@app.route('/api/download', methods=['POST'])
def dl_api():
    uid = get_current_user()
    d = request.json
    m = d['meta']
    tid = str(uuid.uuid4())[:8]
    active_tasks[tid] = { "title": m['title'], "percent": 0, "status": "Connecting...", "is_active": True, "speed": "0 KB/s", "eta": "--:--", "dl_size": "0 MB", "total_size": "Calc...", "rem_size": "Calc..." }
    cancel_flags[tid], pause_flags[tid] = False, False
    threading.Thread(target=bg_downloader, args=(tid, m['urls'], d['format_id'], d['type'], d.get('audio_fmt', 'mp3'), m['mode'] in ['playlist', 'channel'], m['title'], d.get('naming_style', 'full_title'), uid, m.get('playlist_items', []))).start()
    return jsonify({"success": True})

@app.route('/api/status')
def status_api():
    for k in [k for k,v in active_tasks.items() if not v['is_active'] and v.get('status','').startswith(('✅','❌'))]: active_tasks.pop(k, None) 
    return jsonify(active_tasks)

@app.route('/api/cancel', methods=['POST'])
def cancel_api(): cancel_flags[request.json.get('task_id')] = True; return jsonify({"msg": "Cancelled"})
@app.route('/api/pause', methods=['POST'])
def pause_task(): pause_flags[request.json.get("task_id")] = True; return jsonify({"msg":"Paused"})
@app.route('/api/resume', methods=['POST'])
def resume_task(): pause_flags[request.json.get("task_id")] = False; return jsonify({"msg":"Resumed"})
@app.route('/api/history')
def history_api():
    try:
        with get_db_connection() as c: return jsonify([dict(r) for r in c.execute("SELECT * FROM history WHERE user_id=? ORDER BY id DESC LIMIT 100", (get_current_user(),)).fetchall()])
    except Exception: return jsonify([])
@app.route('/api/clear_history', methods=['POST'])
def clear_history_api():
    with get_db_connection() as c: c.execute("DELETE FROM history WHERE user_id=?", (get_current_user(),))
    return jsonify({"success": True})
@app.route('/api/files')
def files_api():
    fs = []
    try:
        if os.path.exists(BASE_VIDEO_DIR): [fs.append({"name": f, "type": "video", "path": f"video/{f}"}) for f in os.listdir(BASE_VIDEO_DIR) if f.endswith(('.mp4', '.mkv', '.webm'))]
        if os.path.exists(MUSIC_DIR): [fs.append({"name": f, "type": "audio", "path": f"audio/{f}"}) for f in os.listdir(MUSIC_DIR) if f.endswith(('.mp3', '.m4a', '.wav'))]
    except Exception: pass
    return jsonify(fs)
@app.route('/api/delete', methods=['POST'])
def delete_file():
    try:
        fd, fn = request.json.get("path").split('/', 1)
        os.remove(os.path.join(MUSIC_DIR if fd == 'audio' else BASE_VIDEO_DIR, fn))
        return jsonify({"success":True})
    except Exception: return jsonify({"success":False})
@app.route('/play/<type>/<path:filename>')
def play_media(type, filename): return send_from_directory(MUSIC_DIR if type == 'audio' else BASE_VIDEO_DIR, filename)
@app.route('/api/storage')
def storage():
    try: t, u, f = shutil.disk_usage("/"); return jsonify({ "total": round(t/1024**3,2), "used": round(u/1024**3,2), "free": round(f/1024**3,2) })
    except Exception: return jsonify({ "total": "N/A", "used": "N/A", "free": "N/A" })
@app.route('/api/dashboard')
def dashboard():
    td = 0
    try:
        with get_db_connection() as c: td = c.execute("SELECT COUNT(*) FROM history WHERE user_id=?", (get_current_user(),)).fetchone()[0]
    except Exception: pass
    return jsonify({ "downloads": td, "active": len(active_tasks), "videos": len(os.listdir(BASE_VIDEO_DIR)) if os.path.exists(BASE_VIDEO_DIR) else 0, "music": len(os.listdir(MUSIC_DIR)) if os.path.exists(MUSIC_DIR) else 0 })

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print(f"\n🚀 System Running on Port: {port}\n")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)

