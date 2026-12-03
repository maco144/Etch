# Prototype from 2026-12-03: page cut off by frame, so fixed rotate+crop instead of corner detection. Superseded by scan_auto_corners.py.
import sys, cv2, numpy as np
from PIL import Image
src, out_pdf, out_png = sys.argv[1:4]
img = cv2.imread(src)
h, w = img.shape[:2]
M = cv2.getRotationMatrix2D((w/2, h/2), -0.25, 1.0)
img = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderValue=(255,255,255))
img = img[175:4950, 110:w]
# red channel: yellow highlighter goes bright, blue ink and black print stay dark
r = img[:, :, 2].astype(np.float32)
bg = cv2.morphologyEx(r, cv2.MORPH_CLOSE, np.ones((31,31), np.uint8))
bg = cv2.GaussianBlur(bg, (0,0), 31)
flat = np.clip(r / (bg + 1) * 255, 0, 255)
lo, hi = 95, 222
g = np.clip((flat - lo) / (hi - lo), 0, 1) ** 1.4 * 255
out = g.astype(np.uint8)
W, Ht = 2550, 3300
hh, ww = out.shape
s = min(W/ww, Ht/hh)
rz = cv2.resize(out, (int(ww*s), int(hh*s)), interpolation=cv2.INTER_AREA)
canvas = np.full((Ht, W), 255, np.uint8)
oy, ox = (Ht-rz.shape[0])//2, (W-rz.shape[1])//2
canvas[oy:oy+rz.shape[0], ox:ox+rz.shape[1]] = rz
im = Image.fromarray(canvas)
im.save(out_png); im.save(out_pdf, "PDF", resolution=300.0)
im.resize((850,1100), Image.LANCZOS).save("preview_small.png")
im.crop((0,0,2550,1500)).save("preview_top.png")
