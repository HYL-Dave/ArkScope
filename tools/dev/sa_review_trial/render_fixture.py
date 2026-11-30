"""Offline maintainer-only renderer. The rubric is never part of a request."""

import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def render():
    rubric = json.loads((Path(__file__).parent / "fixtures/pixel-rubric.json").read_text())
    image = Image.new("RGB", (512, 512), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=24)
    heading = ImageFont.load_default(size=28)
    draw.text((38, 28), rubric["metric"], font=heading, fill="#172025")
    for tick in range(0, 100001, 20000):
        y = 428 - tick * 340 / 100000
        draw.line((92, y, 474, y), fill="#d7dce1", width=1)
        draw.text((6, y - 9), str(tick), font=ImageFont.load_default(size=13), fill="#42494e")
    top = 428 - rubric["value"] * 340 / 100000
    draw.rectangle((174, top, 378, 428), fill="#208e83")
    draw.text((196, top - 38), f'{rubric["value"]:,}', font=heading, fill="#172025")
    draw.text((225, 450), rubric["subject"], font=font, fill="#172025")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


if __name__ == "__main__":
    # Explicit generation only; refusing overwrite preserves a reviewed fixture.
    path = Path(__file__).parent / "fixtures/pixel-chart.png"
    with path.open("xb") as stream:
        stream.write(render())
