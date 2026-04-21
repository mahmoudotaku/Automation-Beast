import os
import requests
import uuid
from flask import Flask, request, send_file, jsonify
from moviepy.editor import ImageClip, TextClip, CompositeVideoClip, concatenate_videoclips
from moviepy.config import change_settings

app = Flask(__name__)
temp_dir = "temp_media"
os.makedirs(temp_dir, exist_ok=True)


@app.route('/')
def health_check():
    return "Video Engine is Running on Railway! 🚀"


@app.route('/generate', methods=['POST'])
def generate_video():
    try:
        data = request.json
        scenes = data.get('scenes', [])
        if not scenes:
            return jsonify({"error": "No scenes provided"}), 400

        final_clips = []

        for i, scene in enumerate(scenes):
            img_url = scene.get('image_url')
            text = scene.get('vo_text', '')

            img_res = requests.get(img_url, timeout=15)
            img_path = os.path.join(temp_dir, f"img_{uuid.uuid4()}.jpg")
            with open(img_path, 'wb') as f:
                f.write(img_res.content)

            clip = ImageClip(img_path).set_duration(5).resize(height=1280)
            clip = clip.set_position('center')

            txt_clip = TextClip(
                text,
                fontsize=70,
                color='white',
                size=(600, None),
                method='caption',
                font='Arial-Bold'
            ).set_duration(5).set_position(('center', 800))

            video_scene = CompositeVideoClip([clip, txt_clip], size=(720, 1280))
            final_clips.append(video_scene)

        final_video = concatenate_videoclips(final_clips, method="compose")
        output_filename = f"video_{uuid.uuid4()}.mp4"
        output_path = os.path.join(temp_dir, output_filename)

        final_video.write_videofile(
            output_path,
            fps=24,
            preset="ultrafast",
            codec="libx264",
            audio_codec="aac",
            threads=4
        )

        return send_file(output_path, mimetype='video/mp4')

    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
