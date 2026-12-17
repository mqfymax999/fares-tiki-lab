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

async def generate_audio(text, character, out_path):
    try:
        if character.lower() == "tiki":
            voice, pitch, rate = "ar-EG-SalmaNeural", "+22Hz", "+10%"
        else:
            voice, pitch, rate = "ar-EG-ShakirNeural", "+35Hz", "+5%"
        communicate = edge_tts.Communicate(text, voice, pitch=pitch, rate=rate, max_retries=2)
        await communicate.save(out_path)
    except Exception as e:
        print(f"edge-tts blocked on Datacenter IP ({e}), switching to gTTS + FFmpeg pitch...")
        temp_mp3 = out_path + ".temp.mp3"
        tts = gTTS(text=text, lang='ar', slow=False)
        tts.save(temp_mp3)
        pitch_factor = "1.32" if character.lower() == "tiki" else "1.22"
        subprocess.run([
            "ffmpeg", "-y", "-i", temp_mp3,
            "-af", f"asetrate=24000*{pitch_factor},aresample=24000,atempo=0.92",
            out_path
        ], check=True)

def animate_image(image_path, motion_prompt, out_video_path):
    spaces = ["Lightricks/LTX-Video", "Wan-AI/Wan2.1-I2V-14B-720P"]
    for space in spaces:
        try:
            print(f"Trying animation on {space}...")
            client = Client(space, hf_token=HF_TOKEN)
            result = client.predict(prompt=motion_prompt, image=handle_file(image_path), api_name="/predict")
            video_file = result[0] if isinstance(result, (list, tuple)) else result
            if isinstance(video_file, dict) and 'video' in video_file:
                video_file = video_file['video']
            subprocess.run(["cp", video_file, out_video_path], check=True)
            print(f"Animated successfully with {space}!")
            return True
        except Exception as e:
            print(f"Space {space} failed: {e}")
    return False

scene_videos = []

for scene in storyboard['scenes']:
    num = scene['scene_number']
    char = scene['character']
    dialogue = scene['egyptian_dialogue']
    motion = scene.get('motion_prompt', 'Cute cartoon character smiling and moving gently')

    img_path = f"work/scene_{num}.jpg"
    aud_path = f"work/scene_{num}.mp3"
    raw_vid_path = f"work/raw_{num}.mp4"
    final_scene_path = f"work/final_scene_{num}.mp4"

    download_from_r2(f"{EPISODE_ID}/scene_{num}.jpg", img_path)

    print(f"Generating audio for scene {num} ({char})...")
    asyncio.run(generate_audio(dialogue, char, aud_path))

    animated = animate_image(img_path, motion, raw_vid_path)

    if animated and os.path.exists(raw_vid_path):
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", raw_vid_path,
            "-i", aud_path, "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", final_scene_path
        ]
    else:
        print(f"Using smooth FFmpeg camera zoom fallback for scene {num}...")
        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", img_path, "-i", aud_path,
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,zoompan=z='min(zoom+0.001,1.12)':d=250:s=1080x1920",
            "-c:v", "libx264", "-t", "10", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", final_scene_path
        ]

    subprocess.run(cmd, check=True)
    scene_videos.append(final_scene_path)

with open("work/concat.txt", "w") as f:
    for vid in scene_videos:
        f.write(f"file '{os.path.basename(vid)}'\n")

subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/concat.txt", "-c", "copy", "work/final_episode.mp4"], check=True)

output_key = f"{EPISODE_ID}/final_episode.mp4"
upload_to_r2(output_key, "work/final_episode.mp4")
print(f"DONE! Video uploaded to R2: {output_key}")
