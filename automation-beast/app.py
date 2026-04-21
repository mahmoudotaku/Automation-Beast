import os
import uuid
import shutil
import subprocess
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor

import requests
import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont
from flask import Flask, request, send_file, jsonify, after_this_request

app = Flask(__name__)

WIDTH, HEIGHT = 720, 1280
SCENE_DURATION = 5
FPS = 30

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/nix/store/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
]


def find_font():
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    # Fallback search
    for root in ["/usr/share/fonts", "/nix/store"]:
        if not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            for f in files:
                if f.lower().endswith((".ttf", ".otf")):
                    return os.path.join(dirpath, f)
    return None


FONT_PATH = find_font()


def shape_text(text: str) -> str:
    """Reshape Arabic text and apply bidi for proper RTL rendering."""
    if not text:
        return ""
    try:
        reshaped = arabic_reshaper.reshape(text)
        return get_display(reshaped)
    except Exception:
        return text


def render_scene_image(img_bytes: bytes, text: str, out_path: str):
    """Compose a single 720x1280 frame: image (cover) + text overlay. PNG output."""
    # Load and cover-fit image
    from io import BytesIO
    src = Image.open(BytesIO(img_bytes)).convert("RGB")
    sw, sh = src.size
    scale = max(WIDTH / sw, HEIGHT / sh)
    nw, nh = int(sw * scale), int(sh * scale)
    src = src.resize((nw, nh), Image.LANCZOS)
    left = (nw - WIDTH) // 2
    top = (nh - HEIGHT) // 2
    canvas = src.crop((left, top, left + WIDTH, top + HEIGHT))

    # Darken bottom area for text legibility
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rectangle([(0, 720), (WIDTH, HEIGHT)], fill=(0, 0, 0, 130))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")

    # Draw text
    if text and FONT_PATH:
        draw = ImageDraw.Draw(canvas)
        display_text = shape_text(text)
        font_size = 60
        font = ImageFont.truetype(FONT_PATH, font_size)

        # Wrap text to fit width
        max_chars = 28
        lines = []
        for paragraph in display_text.split("\n"):
            wrapped = textwrap.wrap(paragraph, width=max_chars) or [""]
            lines.extend(wrapped)

        # Compute text block height
        line_heights = []
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            line_heights.append(bbox[3] - bbox[1] + 14)
        block_h = sum(line_heights)
        y = 820 - block_h // 2

        for line, lh in zip(lines, line_heights):
            bbox = draw.textbbox((0, 0), line, font=font)
            tw = bbox[2] - bbox[0]
            x = (WIDTH - tw) // 2
            # Stroke for readability
            draw.text((x, y), line, font=font, fill="white",
                      stroke_width=3, stroke_fill="black")
            y += lh

    canvas.save(out_path, "PNG", optimize=False, compress_level=1)


def download_image(url: str) -> bytes:
    res = requests.get(url, timeout=20)
    res.raise_for_status()
    return res.content


def process_scene(idx, scene, work_dir):
    img_bytes = download_image(scene.get("image_url"))
    text = scene.get("vo_text", "")
    frame_path = os.path.join(work_dir, f"scene_{idx:03d}.png")
    render_scene_image(img_bytes, text, frame_path)
    return idx, frame_path


@app.route("/")
def health_check():
    return jsonify({
        "status": "ok",
        "engine": "ffmpeg-direct",
        "font": FONT_PATH or "missing",
    })


@app.route("/generate", methods=["POST"])
def generate_video():
    data = request.get_json(silent=True) or {}
    scenes = data.get("scenes", [])
    if not scenes:
        return jsonify({"error": "No scenes provided"}), 400

    duration = float(data.get("scene_duration", SCENE_DURATION))
    work_dir = tempfile.mkdtemp(prefix="vid_")
    output_path = os.path.join(work_dir, f"out_{uuid.uuid4().hex}.mp4")

    try:
        # 1. Download + render all scene frames in parallel
        with ThreadPoolExecutor(max_workers=min(8, len(scenes))) as ex:
            results = list(ex.map(
                lambda p: process_scene(p[0], p[1], work_dir),
                enumerate(scenes)
            ))
        results.sort(key=lambda r: r[0])
        frames = [r[1] for r in results]

        # 2. Build ffmpeg concat list (each PNG shown for `duration` seconds)
        concat_file = os.path.join(work_dir, "list.txt")
        with open(concat_file, "w") as f:
            for fp in frames:
                f.write(f"file '{fp}'\n")
                f.write(f"duration {duration}\n")
            # Repeat last frame (concat demuxer requirement)
            f.write(f"file '{frames[-1]}'\n")

        # 3. Encode with ffmpeg — ultrafast preset, no audio, optimized for shorts
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", concat_file,
            "-vf", f"fps={FPS},format=yuv420p",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-tune", "stillimage",
            "-crf", "26",
            "-movflags", "+faststart",
            "-threads", "0",
            output_path,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            return jsonify({
                "error": "ffmpeg_failed",
                "stderr": proc.stderr[-2000:],
            }), 500

        @after_this_request
        def cleanup(response):
            try:
                shutil.rmtree(work_dir, ignore_errors=True)
            except Exception:
                pass
            return response

        return send_file(
            output_path,
            mimetype="video/mp4",
            as_attachment=True,
            download_name="short.mp4",
        )

    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
