"""Draws icon.ico / icon.png for Dual Screen Audio (run once: python make_icon.py)."""
from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 1024
RED, WHITE, DARK = (212, 42, 66, 255), (235, 232, 228, 255), (30, 28, 34, 255)

mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((40, 40, S - 40, S - 40), radius=200, fill=255)

img = Image.new("RGBA", (S, S), (14, 12, 16, 255))
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(glow).ellipse((200, 480, 824, 960), fill=(200, 20, 45, 170))
img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(110)))
d = ImageDraw.Draw(img)

def monitor(x, y, w, h):
    d.rounded_rectangle((x, y, x + w, y + h), radius=26, fill=WHITE)
    d.rounded_rectangle((x + 22, y + 22, x + w - 22, y + h - 22), radius=12, fill=DARK)
    cx = x + w // 2
    d.rectangle((cx - 20, y + h, cx + 20, y + h + 50), fill=WHITE)
    d.rounded_rectangle((cx - 80, y + h + 44, cx + 80, y + h + 74), radius=14, fill=WHITE)

monitor(130, 170, 340, 240)
monitor(S - 130 - 340, 170, 340, 240)

# speaker with waves going left and right  (( ● ))
cx, cy = S // 2, 700
d.ellipse((cx - 70, cy - 70, cx + 70, cy + 70), fill=RED)
for r in (130, 220, 310):
    w = 44
    d.arc((cx - r, cy - r, cx + r, cy + r), start=-38, end=38, fill=RED, width=w)
    d.arc((cx - r, cy - r, cx + r, cy + r), start=142, end=218, fill=RED, width=w)

out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
out.paste(img, (0, 0), mask)
out.save("icon.png")
out.save("icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ok")
