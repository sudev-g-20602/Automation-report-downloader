"""
Video maker — creates MP4 video from step screenshots with subtitle overlays.

Uses the timestamp embedded in each screenshot filename to determine real-time
playback duration between steps, producing a video that mirrors the actual
test execution pace (clamped to 0.5–5 seconds per step).
"""

import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

VIDEO_WIDTH = 1280
VIDEO_HEIGHT = 720
SUBTITLE_BAR_HEIGHT = 90
MIN_FRAME_DURATION_MS = 500
MAX_FRAME_DURATION_MS = 5000
DEFAULT_FRAME_DURATION_MS = 2000
VIDEO_FPS = 2


def _load_font(size: int = 22):
    from PIL import ImageFont

    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for fp in font_paths:
        try:
            return ImageFont.truetype(fp, size)
        except (OSError, IOError):
            continue

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(text: str, font, max_width: int, draw) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines = []
    current_line = ""

    for word in words:
        test_line = f"{current_line} {word}".strip()
        bbox = draw.textbbox((0, 0), test_line, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current_line = test_line
        else:
            if current_line:
                lines.append(current_line)
            current_line = word

    if current_line:
        lines.append(current_line)

    return lines or [""]


def create_steps_video(
    steps: list[dict],
    steps_dir: Path,
    output_path: str,
    title: str = "",
    fps: int = VIDEO_FPS,
) -> Optional[str]:
    """
    Create an MP4 video from step screenshots with subtitle text.

    Each frame shows the screenshot with a subtitle bar at the bottom displaying
    the step number and description. Frame duration is derived from the timestamp
    gap between consecutive screenshots.

    Returns the output path on success, None on failure.
    """
    try:
        import cv2
        import numpy as np  # noqa: F811
        from PIL import Image, ImageDraw
    except ImportError as e:
        logger.warning("Video dependencies not available (%s) — skipping video generation", e)
        return None

    valid_steps = []
    for s in steps:
        fname = s.get("filename", "")
        num = s.get("step_number", 0)
        if not fname:
            continue
        img_path = steps_dir / f"{num:03d}_{fname}"
        if img_path.exists():
            valid_steps.append({**s, "_img_path": str(img_path)})

    if not valid_steps:
        logger.warning("No step images found for video creation")
        return None

    header_font = _load_font(22)
    subtitle_font = _load_font(17)
    title_font = _load_font(28)
    title_sub_font = _load_font(18)

    for i, step in enumerate(valid_steps):
        if i < len(valid_steps) - 1:
            ts_curr = step.get("timestamp", 0)
            ts_next = valid_steps[i + 1].get("timestamp", 0)
            if ts_curr and ts_next and ts_next > ts_curr:
                dur = ts_next - ts_curr
                dur = max(MIN_FRAME_DURATION_MS, min(MAX_FRAME_DURATION_MS, dur))
            else:
                dur = DEFAULT_FRAME_DURATION_MS
        else:
            dur = DEFAULT_FRAME_DURATION_MS
        step["_duration_ms"] = dur

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(output_path, fourcc, fps, (VIDEO_WIDTH, VIDEO_HEIGHT))

    if not writer.isOpened():
        logger.error("Failed to open video writer at %s", output_path)
        return None

    total_steps = len(valid_steps)

    # Title card (3 seconds)
    if title:
        title_frame = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (17, 20, 28))
        draw = ImageDraw.Draw(title_frame)

        display_title = title if len(title) <= 80 else title[:77] + "..."
        title_lines = _wrap_text(display_title, title_font, VIDEO_WIDTH - 80, draw)
        y_start = VIDEO_HEIGHT // 2 - 50
        for line in title_lines[:3]:
            bbox = draw.textbbox((0, 0), line, font=title_font)
            x = (VIDEO_WIDTH - (bbox[2] - bbox[0])) // 2
            draw.text((x, y_start), line, fill=(138, 180, 248), font=title_font)
            y_start += 38

        sub_text = f"{total_steps} steps"
        bbox = draw.textbbox((0, 0), sub_text, font=title_sub_font)
        x = (VIDEO_WIDTH - (bbox[2] - bbox[0])) // 2
        draw.text((x, y_start + 20), sub_text, fill=(160, 160, 160), font=title_sub_font)

        title_bgr = cv2.cvtColor(np.array(title_frame), cv2.COLOR_RGB2BGR)
        for _ in range(fps * 3):
            writer.write(title_bgr)

    for idx, step in enumerate(valid_steps):
        try:
            img = Image.open(step["_img_path"]).convert("RGB")
        except Exception as e:
            logger.warning("Failed to load image %s: %s", step["_img_path"], e)
            continue

        content_height = VIDEO_HEIGHT - SUBTITLE_BAR_HEIGHT
        img_ratio = img.width / img.height
        target_ratio = VIDEO_WIDTH / content_height

        if img_ratio > target_ratio:
            new_w = VIDEO_WIDTH
            new_h = int(VIDEO_WIDTH / img_ratio)
        else:
            new_h = content_height
            new_w = int(content_height * img_ratio)

        img = img.resize((new_w, new_h), Image.LANCZOS)

        frame = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (17, 17, 17))

        x_off = (VIDEO_WIDTH - new_w) // 2
        y_off = (content_height - new_h) // 2
        frame.paste(img, (x_off, y_off))

        draw = ImageDraw.Draw(frame)

        bar_y = VIDEO_HEIGHT - SUBTITLE_BAR_HEIGHT
        draw.rectangle([(0, bar_y), (VIDEO_WIDTH, VIDEO_HEIGHT)], fill=(20, 24, 36))
        draw.line([(0, bar_y), (VIDEO_WIDTH, bar_y)], fill=(50, 60, 80), width=2)

        # Progress bar
        progress = (idx + 1) / total_steps
        bar_width = int(VIDEO_WIDTH * progress)
        draw.rectangle([(0, bar_y), (bar_width, bar_y + 3)], fill=(138, 180, 248))

        step_num = step.get("step_number", idx + 1)
        progress_text = f"Step {step_num} / {total_steps}"
        draw.text((14, bar_y + 10), progress_text, fill=(138, 180, 248), font=header_font)

        desc = step.get("description", "")
        if desc:
            lines = _wrap_text(desc, subtitle_font, VIDEO_WIDTH - 28, draw)
            for line_idx, line in enumerate(lines[:2]):
                y = bar_y + 40 + (line_idx * 22)
                draw.text((14, y), line, fill=(220, 220, 220), font=subtitle_font)

        frame_bgr = cv2.cvtColor(np.array(frame), cv2.COLOR_RGB2BGR)

        n_frames = max(1, round(step["_duration_ms"] / (1000 / fps)))
        for _ in range(n_frames):
            writer.write(frame_bgr)

    # End card (2 seconds)
    end_frame = Image.new("RGB", (VIDEO_WIDTH, VIDEO_HEIGHT), (17, 20, 28))
    draw = ImageDraw.Draw(end_frame)
    end_text = "End of Steps"
    bbox = draw.textbbox((0, 0), end_text, font=title_font)
    x = (VIDEO_WIDTH - (bbox[2] - bbox[0])) // 2
    y = VIDEO_HEIGHT // 2 - 20
    draw.text((x, y), end_text, fill=(138, 180, 248), font=title_font)

    end_bgr = cv2.cvtColor(np.array(end_frame), cv2.COLOR_RGB2BGR)
    for _ in range(fps * 2):
        writer.write(end_bgr)

    writer.release()

    logger.info("Video created: %s (%d steps)", output_path, total_steps)
    return output_path
