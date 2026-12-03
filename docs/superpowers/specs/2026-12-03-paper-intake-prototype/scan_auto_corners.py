# Prototype from 2026-12-03: auto page-quad detection + red-channel tone. Usage: python scan_auto_corners.py photo.jpg out.pdf preview.png
import sys, cv2, numpy as np
from PIL import Image
src, out_pdf, prev = sys.argv[1:4]
img = cv2.imread(src)
h, w = img.shape[:2]
sc = 1000 / max(h, w)
small = cv2.resize(img, None, fx=sc, fy=sc)
g = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (7,7), 0)
_, m = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15,15), np.uint8))
c = max(cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0], key=cv2.contourArea)
hull = cv2.convexHull(c)
for eps in np.linspace(0.01, 0.08, 30):
    a = cv2.approxPolyDP(hull, eps*cv2.arcLength(hull, True), True)
    if len(a) == 4: break
q = a.reshape(4,2).astype(np.float32)/sc
s, d = q.sum(1), np.diff(q, axis=1).ravel()
src_q = np.float32([q[np.argmin(s)], q[np.argmin(d)], q[np.argmax(s)], q[np.argmax(d)]])
print("corners", src_q.tolist())
W, H = 2550, 3300
M = cv2.getPerspectiveTransform(src_q, np.float32([[0,0],[W,0],[W,H],[0,H]]))
warp = cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderValue=(255,255,255))
r = warp[:, :, 2].astype(np.float32)
bg = cv2.GaussianBlur(cv2.morphologyEx(r, cv2.MORPH_CLOSE, np.ones((31,31), np.uint8)), (0,0), 31)
flat = np.clip(r/(bg+1)*255, 0, 255)
out = (np.clip((flat-110)/(228-110), 0, 1)**1.8*255).astype(np.uint8)
# drop isolated specks
ink = (out < 160).astype(np.uint8)
n, lab, st, _ = cv2.connectedComponentsWithStats(ink, 8)
for i in range(1, n):
    if st[i, cv2.CC_STAT_AREA] < 120:
        x, y, ww, hh = st[i, :4]
        near = ink[max(0,y-40):y+hh+40, max(0,x-40):x+ww+40].sum() - st[i, cv2.CC_STAT_AREA]
        if near == 0:
            out[lab == i] = 255
mg = 20; out[:mg] = 255; out[-mg:] = 255; out[:, :mg] = 255; out[:, -60:] = 255
im = Image.fromarray(out)
im.save(out_pdf, "PDF", resolution=300.0)
im.save(prev.replace(".png", "_full.png"))
im.resize((850,1100), Image.LANCZOS).save(prev)
