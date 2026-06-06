#!/usr/bin/env python3
"""
BiliScript 本地服务器
- /extract  : 用 yt-dlp + ffmpeg 下载并合并 B站视频 → 本地 mp4
- /progress : 轮询下载进度
- /video    : 流式传输合并后的 mp4（支持 Range，可拖动）
- /ping     : 健康检查

用法:
    python3 server.py
"""
import json, os, re, sys, threading, subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT   = 7645
TMP    = "/tmp/biliscript"
os.makedirs(TMP, exist_ok=True)

# 全局下载状态
_state = {"status": "idle", "percent": 0, "msg": "", "out_file": ""}
_lock  = threading.Lock()

# ──────────────────────────────────
def ytdlp(*args, **kw):
    """调用 python3 -m yt_dlp，始终能找到模块"""
    return [sys.executable, "-m", "yt_dlp"] + list(args)

def do_download(url: str):
    out = os.path.join(TMP, "latest.mp4")
    if os.path.exists(out):
        os.remove(out)

    cmd = ytdlp(
        "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "--merge-output-format", "mp4",
        "--ffmpeg-location", "/opt/homebrew/bin/ffmpeg",
        "-o", out,
        "--no-playlist",
        "--newline",
        url,
    )

    # bufsize=1 → 行缓冲；stdout+stderr 合并，readline() 逐行读，不堆积
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    pct_re = re.compile(r"\[download\]\s+([\d.]+)%")
    last_log = ""
    while True:
        line = proc.stdout.readline()
        if not line:
            break
        line = line.rstrip()
        print(f"  yt-dlp: {line}")
        m = pct_re.search(line)
        if m:
            pct = float(m.group(1))
            with _lock:
                _state["percent"] = pct
                _state["msg"]     = line
        elif "[Merger]" in line or "Merging" in line:
            with _lock:
                _state["percent"] = 99
                _state["msg"]     = "合并音视频中…"
        last_log = line

    proc.wait()
    with _lock:
        if proc.returncode == 0 and os.path.exists(out):
            _state.update({"status":"done","percent":100,"msg":"完成","out_file":out})
        else:
            _state.update({"status":"error","percent":0,
                           "msg": f"下载失败（exit {proc.returncode}）：{last_log}"})

# ──────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"  {self.address_string()} {fmt % args}")

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin",  "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
        self.send_header("Access-Control-Expose-Headers","Content-Range, Accept-Ranges, Content-Length")

    def do_OPTIONS(self):
        self.send_response(200); self._cors(); self.end_headers()

    # ── GET ──────────────────────────────
    def do_GET(self):
        p = self.path.split("?")[0]

        if p == "/ping":
            self._json(200, {"status": "ok"})

        elif p == "/progress":
            with _lock:
                self._json(200, dict(_state))

        elif p == "/video":
            self._serve_video()

        else:
            self.send_response(404); self.end_headers()

    # ── POST ─────────────────────────────
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body   = json.loads(self.rfile.read(length) or b"{}")

        if self.path == "/extract":
            url = body.get("url", "").strip()
            if not url:
                self._json(400, {"error": "missing url"}); return

            with _lock:
                if _state["status"] == "downloading":
                    self._json(200, {"status": "downloading", "msg": "已在下载中"}); return
                _state.update({"status":"downloading","percent":0,"msg":"启动中…","out_file":""})

            # 同时获取视频 meta（标题、时长）
            meta_proc = subprocess.run(
                ytdlp("--print","%(title)s\t%(duration)s\t%(uploader)s","--no-playlist", url),
                capture_output=True, text=True, timeout=20,
            )
            title, duration, uploader = "", 0, ""
            if meta_proc.returncode == 0:
                parts = meta_proc.stdout.strip().split("\t")
                title    = parts[0] if len(parts) > 0 else ""
                duration = round(float(parts[1])) if len(parts) > 1 else 0
                uploader = parts[2] if len(parts) > 2 else ""

            # 后台线程下载
            t = threading.Thread(target=do_download, args=(url,), daemon=True)
            t.start()

            self._json(200, {
                "status": "downloading",
                "title": title, "duration": duration, "uploader": uploader,
                "video_url": f"http://localhost:{PORT}/video",
            })

        elif self.path == "/info":
            url = body.get("url","").strip()
            if not url:
                self._json(400,{"error":"missing url"}); return
            try:
                r = subprocess.run(
                    ytdlp("--print","%(title)s\t%(duration)s\t%(uploader)s","--no-playlist",url),
                    capture_output=True, text=True, timeout=20)
                parts = r.stdout.strip().split("\t")
                self._json(200,{"title":parts[0],"duration":int(parts[1]) if len(parts)>1 else 0,
                                "uploader":parts[2] if len(parts)>2 else ""})
            except Exception as e:
                self._json(500,{"error":str(e)})
        else:
            self.send_response(404); self.end_headers()

    # ── VIDEO STREAM (Range支持) ──────────
    def _serve_video(self):
        f = _state.get("out_file","") or os.path.join(TMP, "latest.mp4")
        if not os.path.exists(f):
            self._json(404, {"error": "视频还未准备好，请等待下载完成"}); return

        size = os.path.getsize(f)
        rng  = self.headers.get("Range","")
        start, end = 0, size - 1

        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end   = int(m.group(2)) if m.group(2) else size - 1
            code = 206
        else:
            code = 200

        length = end - start + 1
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type",   "video/mp4")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges",  "bytes")
        self.send_header("Content-Range",  f"bytes {start}-{end}/{size}")
        self.end_headers()

        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk: break
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    break
                remaining -= len(chunk)

    # ── helpers ──────────────────────────
    def _json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type",   "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ──────────────────────────────────
if __name__ == "__main__":
    server = HTTPServer(("localhost", PORT), Handler)
    print(f"✅ BiliScript 服务器 → http://localhost:{PORT}")
    print(f"   视频缓存目录: {TMP}")
    print(f"   按 Ctrl+C 退出\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        sys.exit(0)
