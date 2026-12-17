import os
import json
import asyncio
import subprocess
import requests
import edge_tts
from gtts import gTTS
from gradio_client import Client, handle_file

WORKER_URL = os.environ['WORKER_URL'].rstrip('/')
EPISODE_ID = os.environ['EPISODE_ID']
HF_TOKEN = os.environ['HF_TOKEN']

os.makedirs('work', exist_ok=True)

def download_from_r2(key, local_path):
    res = requests.get(f"{WORKER_URL}/?action=get_file&key={key}")
    res.raise_for_status()
    with open(local_path, 'wb') as f:
        f.write(res.content)

def upload_to_r2(key, local_path):
    with open(local_path, 'rb') as f:
        res = requests.post(f"{WORKER_URL}/?action=upload_file&key={key}", data=f)
        res.raise_for_status()

print(f"Downloading storyboard for {EPISODE_ID}...")
download_from_r2(f"{EPISODE_ID}/storyboard.json", "work/storyboard.json")

with open("work/storyboard.json", "r", encoding="utf-8") as f:
    storyboard = json.load(f)

# 1. توليد الصوت المصري
async def generate_audio(text, character, out_path):
    try:
        if character.lower() == "tiki":
            voice, pitch, rate = "ar-EG-SalmaNeural", "+28Hz", "+12%"
        else:
            voice, pitch, rate = "ar-EG-SalmaNeural", "+14Hz", "+4%"
        communicate = edge_tts.Communicate(text, voice, pitch=pitch, rate=rate, max_retries=4, retry_delay=2.0)
        await communicate.save(out_path)
    except Exception as e:
        print(f"edge-tts fallback ({e})...")
        temp_mp3 = out_path + ".temp.mp3"
        tts = gTTS(text=text, lang='ar', slow=False)
        tts.save(temp_mp3)
        pitch_factor = "1.28" if character.lower() == "tiki" else "1.18"
        subprocess.run([
            "ffmpeg", "-y", "-i", temp_mp3,
            "-af", f"asetrate=24000*{pitch_factor},aresample=24000,atempo=0.95",
            out_path
        ], check=True)

# 2. تحريك الصورة الفعلي عبر أقوى سبيسات Wan 2.2 المجانية الشغالة
def animate_image(image_path, motion_prompt, out_video_path):
    spaces = [
        "zerogpu-aoti/wan2-2-fp8da-aoti-faster",
        "r3gm/wan2-2-fp8da-aoti-preview",
        "Saravutw/WAN2.2_I2V_LIGHTNING_4-8step_custom"
    ]
    for space in spaces:
        try:
            print(f"Connecting to Wan 2.2 Space: {space}...")
            client = Client(space, token=HF_TOKEN)
            api_info = client.view_api(return_format="dict")
            
            # استخراج اسم الدالة ومدخلاتها تلقائياً لضمان التوافق 100%
            for ep_name, details in api_info.get("named_endpoints", {}).items():
                params = details.get("parameters", [])
                img_param = next((p["parameter_name"] for p in params if "image" in p["parameter_name"].lower()), None)
                txt_param = next((p["parameter_name"] for p in params if "prompt" in p["parameter_name"].lower() and "neg" not in p["parameter_name"].lower()), None)
                
                if img_param and txt_param:
                    print(f"Calling endpoint {ep_name} on {space}...")
                    kwargs = {
                        img_param: handle_file(image_path),
                        txt_param: motion_prompt
                    }
                    result = client.predict(**kwargs, api_name=ep_name)
                    video_file = result[0] if isinstance(result, (list, tuple)) else result
                    if isinstance(video_file, dict) and 'video' in video_file:
                        video_file = video_file['video']
                    if video_file and os.path.exists(str(video_file)):
                        subprocess.run(["cp", str(video_file), out_video_path], check=True)
                        print(f"SUCCESS! Real Wan 2.2 animation generated from {space}!")
                        return True
        except Exception as e:
            print(f"Space {space} error: {e}")
    return False

# 3. إنشاء ملف ترجمة SRT لكل مشهد
def create_srt(dialogue, duration_sec, srt_path):
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(f"1\n00:00:00,100 --> 00:00:{int(duration_sec):02d},900\n{dialogue}\n")

scene_videos = []

for scene in storyboard['scenes']:
    num = scene['scene_number']
    char = scene['character']
    dialogue = scene['egyptian_dialogue']
    motion = scene.get('motion_prompt', '3D Disney cartoon character smiling, blinking, moving naturally')

    img_path = f"work/scene_{num}.jpg"
    aud_path = f"work/scene_{num}.mp3"
    srt_path = f"work/scene_{num}.srt"
    raw_vid_path = f"work/raw_{num}.mp4"
    final_scene_path = f"work/final_scene_{num}.mp4"

    download_from_r2(f"{EPISODE_ID}/scene_{num}.jpg", img_path)

    print(f"Generating Egyptian audio for scene {num} ({char})...")
    asyncio.run(generate_audio(dialogue, char, aud_path))

    # حساب مدة الصوت بدقة
    probe = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", aud_path])
    dur = float(probe.strip())
    create_srt(dialogue, dur, srt_path)

    animated = animate_image(img_path, motion, raw_vid_path)

    # فلتر الترجمة العربية الاحترافية (صندوق أسود شفاف وخط أبيض عريض في منتصف الشاشة)
    sub_filter = f"subtitles={srt_path}:force_style='FontName=DejaVu Sans,FontSize=18,PrimaryColour=&H00FFFFFF,BackColour=&H80000000,BorderStyle=4,Outline=0,Shadow=0,Alignment=2,MarginV=220'"

    if animated and os.path.exists(raw_vid_path):
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", raw_vid_path,
            "-i", aud_path, "-map", "0:v:0", "-map", "1:a:0",
            "-vf", f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=25,{sub_filter}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100",
            "-shortest", final_scene_path
        ]
    else:
        print(f"Fallback zoom for scene {num}...")
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", img_path, "-i", aud_path,
            "-vf", f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,zoompan=z='min(zoom+0.0015,1.15)':d=250:s=1080x1920,fps=25,{sub_filter}",
            "-c:v", "libx264", "-t", str(dur), "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100",
            "-shortest", final_scene_path
        ]

    subprocess.run(cmd, check=True)
    scene_videos.append(final_scene_path)

with open("work/concat.txt", "w") as f:
    for vid in scene_videos:
        f.write(f"file '{os.path.basename(vid)}'\n")

subprocess.run([
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/concat.txt",
    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100",
    "work/final_episode.mp4"
], check=True)

output_key = f"{EPISODE_ID}/final_episode.mp4"
upload_to_r2(output_key, "work/final_episode.mp4")
print(f"DONE! Wan 2.2 Animated Video uploaded to R2: {output_key}")
