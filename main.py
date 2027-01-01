import os
import subprocess
import json
import time
import random
import threading
import requests
import snfy
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from google import genai
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request

app = FastAPI(title="ClipAuto AI")

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    FFMPEG = r"C:\Users\sa44j\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin\ffmpeg.exe"
    BASE_DIR = r"C:\Users\sa44j\ClipAutoAI"
else:
    FFMPEG = "ffmpeg"
    BASE_DIR = "/tmp/clipauto"

DOWNLOADS_DIR = os.path.join(BASE_DIR, "downloads")
SHORTS_DIR = os.path.join(BASE_DIR, "shorts")
CLIENT_SECRETS = os.path.join(BASE_DIR, "client_secrets.json")
TOKEN_FILE = os.path.join(BASE_DIR, "token.json")
HISTORY_FILE = os.path.join(BASE_DIR, "history.json")
USED_TOPICS_FILE = os.path.join(BASE_DIR, "used_topics.json")
os.makedirs(DOWNLOADS_DIR, exist_ok=True)
os.makedirs(SHORTS_DIR, exist_ok=True)

PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "59356068-94a946db5231cd313bd314161")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

if not GEMINI_API_KEY:
    raise ValueError("GEMINI_API_KEY environment variable set karo")

client = genai.Client(api_key=GEMINI_API_KEY)

# 25 topics — 5 din ke liye 6-6 topics
DAILY_GROUPS = [
    ["street food", "cheese burger", "spicy ramen", "chocolate cake", "pizza", "ice cream"],
    ["sushi", "biryani", "paneer tikka", "momos", "cold coffee", "milkshake"],
    ["pasta", "sandwich", "french fries", "chole bhature", "dosa", "burger"],
    ["noodles", "pav bhaji", "gulab jamun", "samosa", "vada pav", "butter chicken"],
    ["dal makhani", "street food", "cheese burger", "spicy ramen", "chocolate cake", "pizza"],
]

class ShortRequest(BaseModel):
    topic: str
    duration: int = 18

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def generate_ai_text(prompt: str) -> str:
    fallback_models = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-4-neon"]
    last_err = None
    for model_name in fallback_models:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                return resp.text
            except Exception as e:
                err_str = str(e)
                last_err = e
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    break
                if "404" in err_str or "NOT_FOUND" in err_str:
                    break
                time.sleep(3)
    return json.dumps({"error": str(last_err)})

def generate_voiceover(text: str, output_audio: str):
    engine = snfy.SonifyEngine()
    engine.synthesize(text, emotion=snfy.Emotion.HAPPY, output_path=output_audio)

def get_youtube_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        try:
            creds = Credentials.from_authorized_user_file(TOKEN_FILE)
        except Exception as e:
            print(f"Token file load failed: {e}")
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                print(f"Token refresh failed: {e}")
                creds = None

        if not creds and IS_WINDOWS:
            flow = InstalledAppFlow.from_client_secrets_file(
                CLIENT_SECRETS,
                scopes=[
                    "https://www.googleapis.com/auth/youtube.upload",
                    "https://www.googleapis.com/auth/youtube.readonly",
                    "https://www.googleapis.com/auth/youtube"
                ]
            )
            creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

        if creds:
            with open(TOKEN_FILE, "w") as token:
                token.write(creds.to_json())

    if not creds:
        raise Exception("YouTube credentials nahi mile. Render par YOUTUBE_TOKEN_JSON env variable check karo.")

    return build("youtube", "v3", credentials=creds)

def create_video_job(topic: str, duration: int = 18):
    ts = str(int(time.time()))
    input_file = os.path.join(DOWNLOADS_DIR, f"stock_{ts}.mp4")
    output_file = os.path.join(SHORTS_DIR, f"short_{ts}.mp4")
    voice_file = os.path.join(DOWNLOADS_DIR, f"voice_{ts}.mp3")

    search_url = f"https://pixabay.com/api/videos/?key={PIXABAY_API_KEY}&q={topic}&per_page=5"
    r = requests.get(search_url, timeout=30)
    if r.status_code != 200:
        return {"status": "error", "detail": f"Pixabay search failed: {r.text}"}

    videos = r.json().get("hits", [])
    if not videos:
        return {"status": "error", "detail": "Koi video nahi mili"}

    video = videos[0]
    video_files = video.get("videos", {})
    download_url = None
    for quality in ["large", "medium", "small"]:
        if video_files.get(quality, {}).get("url"):
            download_url = video_files[quality]["url"]
            break

    if not download_url:
        return {"status": "error", "detail": "Download URL nahi mila"}

    vid_r = requests.get(download_url, timeout=120, stream=True)
    with open(input_file, "wb") as f:
        for chunk in vid_r.iter_content(chunk_size=8192):
            f.write(chunk)

    prompt = f"""Generate a viral YouTube Shorts content for a short clip about: {topic}.
Return ONLY valid JSON with these keys:
- "title": viral title (max 80 chars, MUST include #shorts)
- "description": engaging description with #shorts and hashtags
- "tags": array of 5 hashtags without #
- "voiceover": a short, catchy 15-second Hinglish voiceover script (max 30 words) that starts with a STRONG HOOK in the first 2 seconds. End with a soft call-to-action like "Follow for more food shorts!".
Do not add markdown formatting or extra text."""

    ai_text = generate_ai_text(prompt)

    try:
        ai_json = json.loads(ai_text)
        title = ai_json.get("title", f"Amazing {topic} Short #shorts")
        description = ai_json.get("description", f"Check out this {topic} short video! #shorts")
        tags = ai_json.get("tags", ai_json.get("hashtags", [topic]))
        if isinstance(tags, list):
            tags = [str(t).lstrip("#") for t in tags]
        voice_script = ai_json.get("voiceover", f"Check out this amazing {topic} video!")
    except Exception:
        title = f"Amazing {topic} Short #shorts"
        description = f"Check out this {topic} short video! #shorts"
        tags = [topic]
        voice_script = f"Check out this amazing {topic} video!"

    if "#shorts" not in title.lower():
        title = title[:90] + " #shorts"
    if "#shorts" not in description.lower():
        description = "#shorts\n" + description

    try:
        generate_voiceover(voice_script, voice_file)
    except Exception:
        voice_file = None

    if voice_file and os.path.exists(voice_file):
        cmd_ff = [
            FFMPEG, "-y",
            "-stream_loop", "-1", "-i", input_file,
            "-i", voice_file,
            "-t", str(duration),
            "-vf", "crop=ih*9/16:ih,scale=1080:1920",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "28",
            "-c:a", "aac",
            "-shortest",
            output_file
        ]
    else:
        cmd_ff = [
            FFMPEG, "-y",
            "-stream_loop", "-1", "-i", input_file,
            "-t", str(duration),
            "-vf", "crop=ih*9/16:ih,scale=1080:1920",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "28",
            "-c:a", "aac",
            output_file
        ]

    ff = subprocess.run(cmd_ff, capture_output=True, text=True)
    if ff.returncode != 0:
        return {"status": "error", "detail": f"FFmpeg failed: {ff.stderr}"}

    video_id = None
    try:
        youtube = get_youtube_service()
        body = {
            "snippet": {
                "title": title[:100],
                "description": description[:5000],
                "tags": tags,
                "categoryId": "22"
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False
            }
        }
        media = MediaFileUpload(output_file, chunksize=-1, resumable=True, mimetype="video/mp4")
        insert_request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media
        )
        response = insert_request.execute()
        video_id = response.get("id")
        youtube_status = f"https://www.youtube.com/watch?v={video_id}"
    except Exception as e:
        youtube_status = f"Upload failed: {str(e)}"

    history = load_json(HISTORY_FILE, [])
    history.append({
        "timestamp": int(time.time()),
        "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        "topic": topic,
        "duration": duration,
        "title": title,
        "description": description,
        "tags": tags,
        "voiceover_script": voice_script,
        "video_id": video_id,
        "youtube_url": youtube_status,
        "views": None,
        "likes": None,
        "comments": None,
        "analyzed": False
    })
    save_json(HISTORY_FILE, history)

    return {
        "status": "ok",
        "short_path": output_file,
        "voiceover_script": voice_script,
        "ai_output": ai_text,
        "youtube_upload": youtube_status
    }

@app.get("/")
def serve_dashboard():
    for path in [
        os.path.join(BASE_DIR, "dashboard.html"),
        os.path.join(BASE_DIR, "index.html"),
        "dashboard.html",
        "/app/dashboard.html"
    ]:
        if os.path.exists(path):
            return FileResponse(path)
    return {"message": "ClipAuto AI backend running."}

@app.get("/topics")
def get_topics():
    return {"topics": DAILY_GROUPS[0]}

@app.post("/create-short")
def create_short(req: ShortRequest):
    return create_video_job(req.topic, req.duration)

@app.post("/auto-create")
def auto_create():
    day_number = int(time.strftime("%j"))
    group = DAILY_GROUPS[day_number % len(DAILY_GROUPS)]
    topic = random.choice(group)
    return create_video_job(topic, 18)

@app.get("/analytics")
def get_analytics():
    history = load_json(HISTORY_FILE, [])
    if not history:
        return {"videos": [], "summary": {}}

    youtube = None
    try:
        youtube = get_youtube_service()
    except Exception:
        pass

    updated = []
    for item in history:
        vid = item.get("video_id")
        if youtube and vid:
            try:
                resp = youtube.videos().list(
                    part="statistics,snippet",
                    id=vid
                ).execute()
                if resp.get("items"):
                    stats = resp["items"][0].get("statistics", {})
                    item["views"] = int(stats.get("viewCount", 0))
                    item["likes"] = int(stats.get("likeCount", 0))
                    item["comments"] = int(stats.get("commentCount", 0))
            except Exception:
                pass
        updated.append(item)

    save_json(HISTORY_FILE, updated)

    total_views = sum((v.get("views") or 0) for v in updated)
    total_likes = sum((v.get("likes") or 0) for v in updated)
    total_comments = sum((v.get("comments") or 0) for v in updated)

    best = max(updated, key=lambda x: x.get("views") or 0) if updated else None
    worst = min(updated, key=lambda x: x.get("views") or 0) if updated else None

    return {
        "videos": updated,
        "summary": {
            "total_videos": len(updated),
            "total_views": total_views,
            "total_likes": total_likes,
            "total_comments": total_comments,
            "best_video": best,
            "worst_video": worst
        }
    }

def auto_runner():
    """Har din 6 topics upload karega, 4 ghante ke gap se"""
    while True:
        try:
            day_number = int(time.strftime("%j"))
            group = DAILY_GROUPS[day_number % len(DAILY_GROUPS)]
            print(f"[Auto] Aaj ka din {day_number}. Topics: {group}")

            for topic in group:
                print(f"[Auto] Creating video for: {topic}")
                create_video_job(topic, 18)
                # Har video ke baad 4 ghante wait
                time.sleep(4 * 60 * 60)

            # 6 videos ke baad agla din
            print("[Auto] Aaj ke 6 videos complete. Kal ke liye wait...")
            time.sleep(12 * 60 * 60)

        except Exception as e:
            print(f"[Auto] Error: {e}")
            time.sleep(300)

@app.on_event("startup")
def startup_event():
    token_json = os.environ.get("YOUTUBE_TOKEN_JSON")
    if token_json:
        try:
            json.loads(token_json)
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(token_json)
            print("token.json created from YOUTUBE_TOKEN_JSON")
        except Exception as e:
            print(f"Invalid YOUTUBE_TOKEN_JSON: {e}")

    client_json = os.environ.get("YOUTUBE_CLIENT_SECRETS_JSON")
    if client_json:
        with open(CLIENT_SECRETS, "w", encoding="utf-8") as f:
            f.write(client_json)
        print("client_secrets.json created from env")

    threading.Thread(target=auto_runner, daemon=True).start()