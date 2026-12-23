from collections import deque
from PIL import Image

img = Image.open("jarvis.png").convert("RGBA")
img.thumbnail((512, 512), Image.Resampling.LANCZOS)
w, h = img.size
px = img.load()

# Strip outer white background while protecting the bright center of the orb
if px[0, 0][3] > 200 and min(px[0, 0][:3]) > 220:
    cx, cy = w / 2, h / 2
    protect_r2 = (min(w, h) * 0.25) ** 2

    def is_bg(r, g, b):
        low = min(r, g, b)
        return low > 228 and (max(r, g, b) - low) < 25

    visited = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            i = y * w + x
            if not visited[i]:
                visited[i] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            i = y * w + x
            if not visited[i]:
                visited[i] = 1
                q.append((x, y))

    while q:
        x, y = q.popleft()
        r, g, b, _ = px[x, y]
        if not is_bg(r, g, b) or (x - cx) ** 2 + (y - cy) ** 2 < protect_r2:
            continue

        low = min(r, g, b)
        new_a = 0 if low >= 246 else max(0, min(255, int((246 - low) * 14)))
        px[x, y] = (r, g, b, new_a)

        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < w and 0 <= ny < h:
                ni = ny * w + nx
                if not visited[ni]:
                    visited[ni] = 1
                    q.append((nx, ny))

# Crop tightly around the orb and center it on a square transparent canvas
alpha = img.getchannel("A")
bbox = alpha.point(lambda p: 255 if p > 25 else 0).getbbox()
if bbox:
    img = img.crop(bbox)

side = int(max(img.size) * 1.06)
square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
square.paste(img, ((side - img.width) // 2, (side - img.height) // 2))

final = square.resize((256, 256), Image.Resampling.LANCZOS)
final.save("jarvis_transparent.png", format="PNG")
final.save(
    "jarvis.ico",
    format="ICO",
    sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
)
print("Done! Created jarvis.ico and jarvis_transparent.png")