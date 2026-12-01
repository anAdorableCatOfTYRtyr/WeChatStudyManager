"""Reproduce the application icon with the pinned Pillow version."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw


APP_ICON = Path(__file__).resolve().parents[1] / "assets" / "app.ico"
SIZES = (16, 32, 48, 64, 128, 256)


def draw_icon():
    canvas = Image.new("RGBA", (768, 768))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((36, 36, 732, 732), 153, fill="#113e3d")
    # The tab and body share a fill to form a single folder silhouette.
    paper = "#f9f7ef"
    draw.rounded_rectangle((150, 218, 366, 384), 48, fill=paper)
    draw.rounded_rectangle((150, 287, 618, 557), 57, fill=paper)
    draw.polygon(((468, 287), (552, 287), (552, 440), (510, 411), (468, 440)), fill="#71ceb5")
    draw.rounded_rectangle((220, 407, 373, 439), 16, fill="#2b655b")
    with BytesIO() as output:
        canvas.resize((256, 256), Image.Resampling.LANCZOS).save(
            output, format="ICO", sizes=[(edge, edge) for edge in SIZES],
        )
        return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description="复验或重新生成项目图标")
    parser.add_argument("--output", type=Path, help="输出到尚不存在的 ICO 文件")
    args = parser.parse_args()
    icon = draw_icon()
    if args.output is None:
        if icon != APP_ICON.read_bytes():
            raise SystemExit("生成结果与仓库图标不一致。请核对 Pillow 版本和图标文件。")
        print("图标字节一致")
    else:
        with args.output.open("xb") as output:
            output.write(icon)
    print(sha256(icon).hexdigest())


if __name__ == "__main__":
    main()
