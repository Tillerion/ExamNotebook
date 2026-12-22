"""Check the clock contrast on an unscaled Android screenshot, using Pillow."""
from argparse import ArgumentParser
from collections import Counter
from PIL import Image


def luminance(rgb):
    def linear(value):
        value /= 255
        return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
    return sum(linear(v) * w for v, w in zip(rgb, (.2126, .7152, .0722)))


def check(path, height):
    with Image.open(path) as screen:
        clock = screen.crop((0, 0, screen.width // 4, height)).convert("RGB")
    counts = Counter(clock.get_flattened_data() if hasattr(clock, "get_flattened_data") else clock.getdata())
    background = counts.most_common(1)[0][0]
    base = luminance(background) + .05

    def contrast(rgb):
        level = luminance(rgb) + .05
        return max(level / base, base / level)

    # Reject isolated antialiasing or compression artifacts.
    foreground = max((rgb for rgb, n in counts.items() if n >= 20), key=contrast)
    ratio = contrast(foreground)
    print(f"{path}: {background} / {foreground} = {ratio:.2f}:1")
    return ratio >= 4.5


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("height", type=int, help="status bar height in physical pixels")
    parser.add_argument("screens", nargs="+")
    args = parser.parse_args()
    results = [check(path, args.height) for path in args.screens]
    raise SystemExit(0 if all(results) else 1)
