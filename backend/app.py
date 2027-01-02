import ipaddress
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import httpx
import yt_dlp
from yt_dlp.networking.common import Request as YdlRequest
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

app = FastAPI(title="CodevSave API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
)

PREVIEW_STREAM_CACHE: dict[str, tuple[str, dict[str, str]]] = {}


@app.middleware("http")
async def add_pna_headers(request, call_next):
    response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


class InspectRequest(BaseModel):
    url: str


def resolve_ffmpeg_location() -> Optional[str]:
    """Locate ffmpeg either in system PATH or bundled imageio-ffmpeg."""
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return os.path.dirname(sys_ffmpeg)
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return None


def validate_public_url(raw_url: str) -> str:
    """Ensure URL uses http(s) and does not target private/internal addresses."""
    url = (raw_url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Please paste a valid link.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Invalid URL format.")

    host = parsed.hostname
    if host.lower() in ("localhost", "127.0.0.1", "::1") or host.lower().endswith(".local"):
        raise HTTPException(status_code=400, detail="Local network URLs are not allowed.")
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            addr_str = info[4][0].split("%")[0]
            ip = ipaddress.ip_address(addr_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
                raise HTTPException(status_code=400, detail="Private network addresses are not allowed.")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Could not resolve target host.")
    return url


def detect_platform(url: str) -> str:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if any(k in host for k in ("youtube.com", "youtu.be", "youtube-nocookie.com")):
        return "YouTube"
    if "tiktok.com" in host or "vm.tiktok" in host:
        return "TikTok"
    if "instagram.com" in host or "instagr.am" in host:
        return "Instagram"
    if any(k in host for k in ("facebook.com", "fb.watch", "fb.com")):
        return "Facebook"
    if any(k in host for k in ("twitter.com", "x.com", "t.co")):
        return "X"
    if "soundcloud.com" in host or "snd.sc" in host:
        return "SoundCloud"
    if "reddit.com" in host or "redd.it" in host:
        return "Reddit"
    if "pinterest." in host or "pin.it" in host:
        return "Pinterest"
    if "vimeo.com" in host:
        return "Vimeo"
    return "Web"


def safe_filename(name: str, ext: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', " ", (name or "CodevSave_Media")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:90].strip() or "CodevSave_Media"
    clean_ext = re.sub(r"[^a-zA-Z0-9]", "", ext or "mp4") or "mp4"
    return f"{cleaned}.{clean_ext}"


def human_size(num_bytes: Optional[float]) -> Optional[int]:
    if not num_bytes or num_bytes <= 0:
        return None
    return int(num_bytes)


def map_friendly_error(raw_msg: str, platform: str) -> str:
    low = (raw_msg or "").lower()
    if "sign in to confirm" in low or "not a bot" in low or "cookies" in low:
        if platform == "YouTube":
            return "YouTube temporarily blocked this server IP (bot check). Try TikTok, Instagram, X, Facebook, SoundCloud, or run locally / add YouTube cookies."
        return f"{platform} requested authentication to access this media."
    if "private" in low or "login" in low:
        return f"This {platform} post is private or requires login."
    if "unavailable" in low or "removed" in low or "404" in low:
        return "This media was removed or is unavailable."
    return "Could not extract downloadable streams from this link."


def build_ydl_base_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
        "geo_bypass": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        },
    }
    ffmpeg_loc = resolve_ffmpeg_location()
    if ffmpeg_loc:
        opts["ffmpeg_location"] = ffmpeg_loc
    cookies_file = os.environ.get("CODEVSAVE_COOKIES_FILE")
    if cookies_file and os.path.isfile(cookies_file):
        opts["cookiefile"] = cookies_file
    return opts


def build_format_options(info: dict[str, Any], ffmpeg_available: bool, url: str) -> dict[str, list[dict[str, Any]]]:
    formats = info.get("formats") or []
    best_audio_size = 0
    best_m4a = None
    best_any_audio = None

    for f in formats:
        acodec = f.get("acodec")
        vcodec = f.get("vcodec")
        if acodec and acodec != "none" and (not vcodec or vcodec == "none"):
            size = human_size(f.get("filesize") or f.get("filesize_approx")) or 0
            abr = f.get("abr") or 0
            if size > best_audio_size:
                best_audio_size = size
            if f.get("ext") == "m4a" and (not best_m4a or abr > (best_m4a.get("abr") or 0)):
                best_m4a = f
            if not best_any_audio or abr > (best_any_audio.get("abr") or 0):
                best_any_audio = f

    by_height: dict[int, dict[str, Any]] = {}
    for f in formats:
        vcodec = f.get("vcodec")
        height = f.get("height")
        if not vcodec or vcodec == "none" or not height:
            continue
        ext = (f.get("ext") or "mp4").lower()
        vcodec = (f.get("vcodec") or "").lower()
        is_h264 = ("avc" in vcodec) or ("h264" in vcodec)
        has_audio = bool(f.get("acodec") and f.get("acodec") != "none")
        if not has_audio and not ffmpeg_available:
            continue
        score = (
            200 if is_h264 else 0,
            10 if ext == "mp4" else 0,
            5 if has_audio else 0,
            float(f.get("fps") or 0),
            float(f.get("tbr") or 0),
        )
        cur = by_height.get(int(height))
        if not cur or score > cur["_score"]:
            est_size = human_size(f.get("filesize") or f.get("filesize_approx"))
            if est_size and not has_audio and best_audio_size:
                est_size += best_audio_size
            by_height[int(height)] = {
                "_score": score,
                "id": f"v_{int(height)}",
                "kind": "video",
                "formatId": str(f.get("format_id") or ""),
                "height": int(height),
                "label": f"{int(height)}p" + (" HD" if int(height) >= 720 else ""),
                "ext": "mp4" if (ext == "mp4" or ffmpeg_available) else ext,
                "fps": int(f.get("fps")) if f.get("fps") else None,
                "hasAudio": has_audio,
                "needsMerge": not has_audio,
                "sizeBytes": est_size,
                "note": "No Watermark" if "tiktok" in url.lower() else ("HD Merged" if not has_audio else "Fast Direct"),
            }

    video_list = sorted(by_height.values(), key=lambda x: x["height"], reverse=True)[:8]
    for item in video_list:
        item.pop("_score", None)

    if not video_list and formats:
        fallback = next((f for f in reversed(formats) if f.get("url")), None)
        if fallback:
            video_list.append({
                "id": "v_best",
                "kind": "video",
                "formatId": str(fallback.get("format_id") or "best"),
                "height": fallback.get("height"),
                "label": f"{fallback.get('height')}p" if fallback.get("height") else "Best Video",
                "ext": (fallback.get("ext") or "mp4").lower(),
                "fps": None,
                "hasAudio": True,
                "needsMerge": False,
                "sizeBytes": human_size(fallback.get("filesize") or fallback.get("filesize_approx")),
                "note": "Standard",
            })

    audio_list: list[dict[str, Any]] = []
    duration = float(info.get("duration") or 0)
    if ffmpeg_available:
        for kbps in (320, 192, 128):
            approx = int(duration * (kbps * 1000 / 8)) if duration > 0 else None
            audio_list.append({
                "id": f"a_mp3_{kbps}",
                "kind": "audio",
                "formatId": "bestaudio/best",
                "label": f"MP3 {kbps}kbps",
                "ext": "mp3",
                "bitrate": kbps,
                "sizeBytes": approx,
                "note": "High Quality" if kbps == 320 else ("Balanced" if kbps == 192 else "Compact"),
            })
    ref_audio = best_m4a or best_any_audio
    if ref_audio or not audio_list:
        audio_list.append({
            "id": "a_m4a",
            "kind": "audio",
            "formatId": str(ref_audio.get("format_id") if ref_audio else "bestaudio/best"),
            "label": f"{(ref_audio.get('ext') if ref_audio else 'm4a').upper()} Original",
            "ext": (ref_audio.get("ext") if ref_audio else "m4a").lower(),
            "bitrate": int(ref_audio.get("abr")) if ref_audio and ref_audio.get("abr") else None,
            "sizeBytes": human_size((ref_audio or {}).get("filesize") or (ref_audio or {}).get("filesize_approx")),
            "note": "Fast Direct",
        })

    image_list: list[dict[str, Any]] = []
    thumb_url = info.get("thumbnail")
    if thumb_url:
        image_list.append({
            "id": "img_cover",
            "kind": "image",
            "formatId": thumb_url,
            "label": "Cover / Thumbnail",
            "ext": "jpg",
            "sizeBytes": None,
            "note": "Original",
        })

    return {"video": video_list, "audio": audio_list, "image": image_list}


async def inspect_direct_media(url: str, platform: str) -> Optional[dict[str, Any]]:
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        async with httpx.AsyncClient(follow_redirects=True, timeout=12.0, headers=headers) as client:
            resp = await client.head(url)
            if resp.status_code >= 400:
                resp = await client.get(url, headers={"Range": "bytes=0-65535"})
            ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            cl = resp.headers.get("content-length")
            size_bytes = int(cl) if cl and cl.isdigit() else None
            if ct.startswith(("video/", "audio/", "image/")) or ct in ("application/pdf", "application/zip", "application/octet-stream"):
                ext = mimetypes.guess_extension(ct) or Path(urllib.parse.urlparse(url).path).suffix or ".bin"
                ext = ext.lstrip(".")
                kind = "image" if ct.startswith("image/") else ("audio" if ct.startswith("audio/") else ("video" if ct.startswith("video/") else "file"))
                name = Path(urllib.parse.urlparse(url).path).name or f"CodevSave.{ext}"
                item = {
                    "id": f"direct_{kind}",
                    "kind": kind if kind in ("video", "audio", "image") else "direct",
                    "formatId": "direct",
                    "label": f"Direct {ext.upper()}",
                    "ext": ext,
                    "sizeBytes": size_bytes,
                    "note": ct or "Direct File",
                }
                formats = {"video": [], "audio": [], "image": []}
                bucket = kind if kind in formats else "video"
                formats[bucket].append(item)
                return {
                    "url": str(resp.url),
                    "platform": platform,
                    "title": urllib.parse.unquote(name),
                    "author": urllib.parse.urlparse(url).hostname or platform,
                    "duration": None,
                    "thumbnail": str(resp.url) if kind == "image" else None,
                    "thumbnailProxy": f"/api/thumb?url={urllib.parse.quote(str(resp.url), safe='')}" if kind == "image" else None,
                    "formats": formats,
                    "isDirect": True,
                }

            # Fallback for non-social general web pages (HTML with <video>, <audio>, og:video, og:image, etc.)
            if "text/html" in ct or "application/xhtml" in ct or ct == "":
                page_resp = await client.get(url)
                html = page_resp.text[:350000] if page_resp.text else ""
                base_url = str(page_resp.url)
                title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
                og_title_m = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:title|twitter:title)["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                page_title = (og_title_m.group(1) if og_title_m else (title_m.group(1) if title_m else "")) or (urllib.parse.urlparse(base_url).hostname or "Web Media")
                page_title = re.sub(r"\s+", " ", page_title).strip()[:120]

                vid_urls: list[str] = []
                aud_urls: list[str] = []
                img_urls: list[str] = []

                for pat in (
                    r'<meta[^>]+(?:property|name)=["\'](?:og:video(?::url|:secure_url)?|twitter:player:stream)["\'][^>]+content=["\']([^"\']+)["\']',
                    r'<video[^>]+src=["\']([^"\']+)["\']',
                    r'<source[^>]+src=["\']([^"\']+\.(?:mp4|webm|mov|m4v)(?:\?[^"\']*)?)["\']',
                ):
                    for m in re.findall(pat, html, re.I):
                        vid_urls.append(urllib.parse.urljoin(base_url, m.strip()))

                for pat in (
                    r'<meta[^>]+property=["\']og:audio(?::url|:secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
                    r'<audio[^>]+src=["\']([^"\']+)["\']',
                    r'<source[^>]+src=["\']([^"\']+\.(?:mp3|m4a|wav|ogg)(?:\?[^"\']*)?)["\']',
                ):
                    for m in re.findall(pat, html, re.I):
                        aud_urls.append(urllib.parse.urljoin(base_url, m.strip()))

                for pat in (
                    r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::url|:secure_url)?|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
                    r'<img[^>]+src=["\']([^"\']+\.(?:jpg|jpeg|png|webp)(?:\?[^"\']*)?)["\']',
                ):
                    for m in re.findall(pat, html, re.I):
                        img_urls.append(urllib.parse.urljoin(base_url, m.strip()))

                vid_urls = list(dict.fromkeys([u for u in vid_urls if u.startswith(("http://", "https://"))]))[:5]
                aud_urls = list(dict.fromkeys([u for u in aud_urls if u.startswith(("http://", "https://"))]))[:5]
                img_urls = list(dict.fromkeys([u for u in img_urls if u.startswith(("http://", "https://"))]))[:5]

                if vid_urls or aud_urls or img_urls:
                    formats = {"video": [], "audio": [], "image": []}
                    for i, vu in enumerate(vid_urls):
                        ext = (Path(urllib.parse.urlparse(vu).path).suffix.lstrip(".") or "mp4").lower()
                        formats["video"].append({
                            "id": f"web_v_{i}",
                            "kind": "video",
                            "formatId": "direct",
                            "directUrl": vu,
                            "label": f"Web Video {i+1}" if i else "Web Video",
                            "ext": ext if len(ext) <= 5 else "mp4",
                            "sizeBytes": None,
                            "note": "Extracted from Page",
                        })
                    for i, au in enumerate(aud_urls):
                        ext = (Path(urllib.parse.urlparse(au).path).suffix.lstrip(".") or "mp3").lower()
                        formats["audio"].append({
                            "id": f"web_a_{i}",
                            "kind": "audio",
                            "formatId": "direct",
                            "directUrl": au,
                            "label": f"Web Audio {i+1}" if i else "Web Audio",
                            "ext": ext if len(ext) <= 5 else "mp3",
                            "sizeBytes": None,
                            "note": "Extracted from Page",
                        })
                    for i, iu in enumerate(img_urls):
                        ext = (Path(urllib.parse.urlparse(iu).path).suffix.lstrip(".") or "jpg").lower()
                        formats["image"].append({
                            "id": f"web_i_{i}",
                            "kind": "image",
                            "formatId": "direct",
                            "directUrl": iu,
                            "label": "Page Cover Image" if i == 0 else f"Page Image {i+1}",
                            "ext": ext if len(ext) <= 5 else "jpg",
                            "sizeBytes": None,
                            "note": "Original",
                        })
                    if vid_urls:
                        PREVIEW_STREAM_CACHE[base_url] = (vid_urls[0], {"User-Agent": headers["User-Agent"]}, None)
                    thumb = img_urls[0] if img_urls else None
                    return {
                        "url": base_url,
                        "platform": platform or "Web",
                        "title": page_title,
                        "author": urllib.parse.urlparse(base_url).hostname or "Web",
                        "duration": None,
                        "thumbnail": thumb,
                        "thumbnailProxy": f"/api/thumb?url={urllib.parse.quote(thumb, safe='')}" if thumb else None,
                        "formats": formats,
                        "isDirect": True,
                    }
    except Exception:
        return None
    return None


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "ytdlpVersion": getattr(yt_dlp.version, "__version__", "unknown"),
        "ffmpegReady": bool(resolve_ffmpeg_location()),
    }


def cache_preview_entry(page_url: str, info: dict[str, Any], ydl: Any = None) -> None:
    fmts = info.get("formats") or []
    best_cand = None
    best_score = -1
    for f in fmts:
        url = f.get("url")
        vcodec = f.get("vcodec")
        proto = (f.get("protocol") or "").lower()
        ext = (f.get("ext") or "").lower()
        height = f.get("height") or 0
        if not url or not vcodec or vcodec == "none":
            continue
        if proto not in ("https", "http") or "m3u8" in proto:
            continue
        fmt_id = (f.get("format_id") or "").lower()
        fmt_note = (f.get("format_note") or "").lower()
        is_watermarked = ("watermark" in fmt_note) or ("watermark" in fmt_id) or (fmt_id == "download")
        has_audio = bool(f.get("acodec") and f.get("acodec") != "none")
        is_h264 = ("avc" in vcodec.lower()) or ("h264" in vcodec.lower())
        is_dash = "dash" in (f.get("container") or "").lower() or bool(f.get("fragments"))
        score = (
            (300 if not is_watermarked else -500)
            + (30 if not is_dash else 0)
            + (20 if has_audio else 0)
            + (15 if ext == "mp4" else 0)
            + (10 if is_h264 else 0)
            + (8 if 140 <= height <= 480 else (4 if height <= 720 else 1))
        )
        if score > best_score:
            best_score = score
            best_cand = f

    stream_url = (best_cand or {}).get("url") or info.get("url")
    if stream_url:
        if len(PREVIEW_STREAM_CACHE) >= 40:
            PREVIEW_STREAM_CACHE.clear()
        hdrs = dict((best_cand or {}).get("http_headers") or info.get("http_headers") or {})
        PREVIEW_STREAM_CACHE[page_url] = (stream_url, hdrs, ydl)


@app.post("/api/inspect")
async def inspect_url(payload: InspectRequest):
    url = validate_public_url(payload.url)
    platform = detect_platform(url)
    ffmpeg_ready = bool(resolve_ffmpeg_location())

    opts = build_ydl_base_opts()
    try:
        ydl = yt_dlp.YoutubeDL(opts)
        info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("Empty media metadata")
        if "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), None) or info
        cache_preview_entry(url, info, ydl)
        thumb = info.get("thumbnail")
        return {
            "url": url,
            "platform": info.get("extractor_key") or platform,
            "title": info.get("title") or "Untitled Media",
            "author": info.get("uploader") or info.get("channel") or platform,
            "duration": int(info["duration"]) if info.get("duration") else None,
            "thumbnail": thumb,
            "thumbnailProxy": f"/api/thumb?url={urllib.parse.quote(thumb, safe='')}" if thumb else None,
            "formats": build_format_options(info, ffmpeg_ready, url),
            "ffmpegReady": ffmpeg_ready,
            "isDirect": False,
        }
    except Exception as exc:
        direct = await inspect_direct_media(url, platform)
        if direct:
            direct["ffmpegReady"] = ffmpeg_ready
            return direct
        raise HTTPException(status_code=422, detail=map_friendly_error(str(exc), platform))


def _resolve_preview_session(clean_url: str):
    entry = PREVIEW_STREAM_CACHE.get(clean_url)
    if entry and len(entry) == 3 and entry[2] is not None:
        return entry
    opts = build_ydl_base_opts()
    try:
        ydl = yt_dlp.YoutubeDL(opts)
        info = ydl.extract_info(clean_url, download=False)
        if info:
            if "entries" in info and info["entries"]:
                info = next((e for e in info["entries"] if e), None) or info
            cache_preview_entry(clean_url, info, ydl)
            return PREVIEW_STREAM_CACHE.get(clean_url)
    except Exception:
        return None
    return None


@app.get("/api/preview_stream")
def proxy_preview_stream(request: Request, url: str = Query(...)):
    """Proxy progressive preview stream via yt-dlp's own cookie/TLS session for smooth hover playback across YouTube & TikTok."""
    clean_url = validate_public_url(url)
    entry = _resolve_preview_session(clean_url)
    if not entry:
        raise HTTPException(status_code=404, detail="Preview stream unavailable")

    stream_url, hdrs, ydl = entry
    req_headers = dict(hdrs or {})
    range_hdr = request.headers.get("range")
    if range_hdr:
        req_headers["Range"] = range_hdr

    try:
        upstream = ydl.urlopen(YdlRequest(stream_url, headers=req_headers))
    except Exception:
        PREVIEW_STREAM_CACHE.pop(clean_url, None)
        entry = _resolve_preview_session(clean_url)
        if not entry:
            raise HTTPException(status_code=404, detail="Preview stream expired")
        stream_url, hdrs, ydl = entry
        req_headers = dict(hdrs or {})
        if range_hdr:
            req_headers["Range"] = range_hdr
        try:
            upstream = ydl.urlopen(YdlRequest(stream_url, headers=req_headers))
        except Exception:
            raise HTTPException(status_code=404, detail="Preview stream blocked")

    status_code = getattr(upstream, "status", 200) or 200
    resp_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "public, max-age=1800",
    }
    raw_headers = getattr(upstream, "headers", None) or {}
    for h in ("Content-Range", "Content-Length"):
        val = raw_headers.get(h) or raw_headers.get(h.lower())
        if val:
            resp_headers[h] = str(val)
    media_type = str(raw_headers.get("Content-Type") or raw_headers.get("content-type") or "video/mp4").split(";")[0]

    def body_iter():
        try:
            while True:
                chunk = upstream.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    return StreamingResponse(
        body_iter(),
        status_code=status_code,
        media_type=media_type,
        headers=resp_headers,
    )


@app.get("/api/thumb")
async def proxy_thumbnail(url: str = Query(...)):
    clean_url = validate_public_url(url)
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=10.0) as client:
            resp = await client.get(
                clean_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            if resp.status_code >= 400:
                raise HTTPException(status_code=404, detail="Thumbnail unavailable")
            ct = resp.headers.get("content-type", "image/jpeg")
            if not ct.startswith("image/"):
                raise HTTPException(status_code=400, detail="Not an image")
            return Response(
                content=resp.content,
                media_type=ct,
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=502, detail="Thumbnail proxy error")


@app.get("/api/preview_url")
async def preview_stream_url(url: str = Query(...)):
    """Return a fast progressive direct stream URL for card hover preview."""
    clean_url = validate_public_url(url)
    opts = build_ydl_base_opts()
    opts["format"] = "best[height<=480][ext=mp4]/best[ext=mp4]/best"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(clean_url, download=False)
        if not info:
            raise ValueError("No preview")
        if "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), None) or info
        stream_url = info.get("url")
        if not stream_url:
            fmts = info.get("formats") or []
            cand = next((f for f in reversed(fmts) if f.get("url") and f.get("vcodec") != "none"), None)
            stream_url = cand.get("url") if cand else None
        if not stream_url:
            raise ValueError("No playable preview stream")
        return {"streamUrl": stream_url}
    except Exception:
        raise HTTPException(status_code=404, detail="Preview stream unavailable")


@app.get("/api/download")
async def download_media(
    url: str = Query(...),
    kind: str = Query("video"),
    format_id: str = Query(""),
    ext: str = Query("mp4"),
    quality: Optional[int] = Query(None),
    title: str = Query("CodevSave_Media"),
):
    clean_url = validate_public_url(url)
    platform = detect_platform(clean_url)

    # Direct file / thumbnail download
    if kind == "image" or format_id == "direct":
        target = format_id if (kind == "image" and format_id.startswith("http")) else clean_url
        validate_public_url(target)
        tmpdir = tempfile.mkdtemp(prefix="codevsave_dir_")
        out_path = os.path.join(tmpdir, safe_filename(title, ext))
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=60.0) as client:
                async with client.stream(
                    "GET",
                    target,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                ) as r:
                    r.raise_for_status()
                    with open(out_path, "wb") as fp:
                        async for chunk in r.aiter_bytes(65536):
                            fp.write(chunk)
            return FileResponse(
                path=out_path,
                filename=safe_filename(title, ext),
                media_type="application/octet-stream",
                background=BackgroundTask(shutil.rmtree, tmpdir, True),
            )
        except Exception:
            shutil.rmtree(tmpdir, True)
            raise HTTPException(status_code=502, detail="Could not download target file.")

    tmpdir = tempfile.mkdtemp(prefix="codevsave_")
    out_tmpl = os.path.join(tmpdir, "media.%(ext)s")
    opts = build_ydl_base_opts()
    opts["outtmpl"] = out_tmpl

    if kind == "audio":
        opts["format"] = "bestaudio/best" if ext == "mp3" else (format_id or "bestaudio/best")
        if ext == "mp3" and resolve_ffmpeg_location():
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": str(quality or 192),
                }
            ]
    else:
        ffmpeg_dir = resolve_ffmpeg_location()
        if format_id and format_id != "best":
            if ffmpeg_dir:
                opts["format"] = f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/{format_id}/best"
                opts["merge_output_format"] = "mp4"
            else:
                opts["format"] = f"{format_id}/best[ext=mp4]/best"
        elif quality:
            if ffmpeg_dir:
                opts["format"] = f"bestvideo[vcodec^=avc1][height<={quality}]+bestaudio[ext=m4a]/bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<={quality}]+bestaudio/best[height<={quality}]/best"
                opts["merge_output_format"] = "mp4"
            else:
                opts["format"] = f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"
        else:
            if ffmpeg_dir:
                opts["format"] = "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best"
                opts["merge_output_format"] = "mp4"
            else:
                opts["format"] = "best[ext=mp4]/best"
        if ffmpeg_dir:
            opts["ffmpeg_location"] = ffmpeg_dir

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([clean_url])
        files = [
            os.path.join(tmpdir, fn)
            for fn in os.listdir(tmpdir)
            if os.path.isfile(os.path.join(tmpdir, fn)) and not fn.endswith((".part", ".ytdl"))
        ]
        if not files:
            raise FileNotFoundError("No downloaded artifact created")
        final_file = max(files, key=os.path.getsize)
        real_ext = Path(final_file).suffix.lstrip(".") or ext

        # Ensure downloaded video is WhatsApp / Mobile friendly (H.264 + AAC + faststart MP4)
        if kind != "audio":
            ff_loc = resolve_ffmpeg_location()
            ffmpeg_exe = ff_loc if (ff_loc and os.path.isfile(ff_loc)) else (os.path.join(ff_loc, "ffmpeg.exe" if os.name == "nt" else "ffmpeg") if ff_loc else shutil.which("ffmpeg"))
            if ffmpeg_exe and os.path.isfile(ffmpeg_exe):
                probe = subprocess.run([ffmpeg_exe, "-i", final_file], capture_output=True, text=True)
                info_txt = (probe.stderr or "").lower()
                is_h264_stream = ("video: h264" in info_txt) or ("avc1" in info_txt)
                is_aac_stream = ("audio: aac" in info_txt) or ("audio:" not in info_txt)
                need_transcode = (not is_h264_stream) or (not is_aac_stream) or (real_ext.lower() != "mp4")
                if need_transcode:
                    compat_out = os.path.join(tmpdir, "whatsapp_ready.mp4")
                    cmd = [
                        ffmpeg_exe, "-y", "-i", final_file,
                        "-c:v", "copy" if is_h264_stream else "libx264",
                        *([] if is_h264_stream else ["-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]),
                        "-c:a", "copy" if is_aac_stream else "aac",
                        *([] if is_aac_stream else ["-b:a", "192k"]),
                        "-movflags", "+faststart",
                        compat_out,
                    ]
                    conv = subprocess.run(cmd, capture_output=True, timeout=240)
                    if conv.returncode == 0 and os.path.isfile(compat_out) and os.path.getsize(compat_out) > 1024:
                        final_file = compat_out
                        real_ext = "mp4"

        return FileResponse(
            path=final_file,
            filename=safe_filename(title, real_ext),
            media_type="video/mp4" if real_ext.lower() == "mp4" else "application/octet-stream",
            background=BackgroundTask(shutil.rmtree, tmpdir, True),
        )
    except Exception as exc:
        shutil.rmtree(tmpdir, True)
        raise HTTPException(status_code=422, detail=map_friendly_error(str(exc), platform))


# When running locally in CodevSave/, mount parent folder so http://127.0.0.1:8787/ serves the web app too.
FRONTEND_DIR = Path(__file__).resolve().parent.parent
if (FRONTEND_DIR / "index.html").is_file():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
