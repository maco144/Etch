# Prototype from 2026-12-03 (landscape CY 925 photo). Page corners were picked by hand from crops; the product replaces this with template registration.
import cv2, numpy as np
from PIL import Image
src = '<photo.jpg>'
img = cv2.imread(src)
srcq = np.float32([[191,489],[4332,393],[4366,3287],[251,3346]])
W, H = 3300, 2550
x0, x1 = 120, 3180
bh = (x1-x0)/1.44
y0 = 255; y1 = y0 + bh
M = cv2.getPerspectiveTransform(srcq, np.float32([[x0,y0],[x1,y0],[x1,y1],[x0,y1]]))
warp = cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderValue=(235,235,235))
r = warp[:, :, 2].astype(np.float32)
# lighting estimate on a small copy with a big max-filter so the grey bars aren't treated as background
sm = cv2.resize(r, (W//8, H//8), interpolation=cv2.INTER_AREA)
sm = cv2.dilate(sm, np.ones((17,17), np.uint8))
sm = cv2.GaussianBlur(sm, (0,0), 6)
bg = cv2.resize(sm, (W, H), interpolation=cv2.INTER_CUBIC)
flat = np.clip(r/(bg+1)*255, 0, 255)
out = (np.clip((flat-90)/(222-90), 0, 1)**2.1*255).astype(np.uint8)
ink = (out < 160).astype(np.uint8)
n, lab, st, _ = cv2.connectedComponentsWithStats(ink, 8)
for i in range(1, n):
    if st[i, cv2.CC_STAT_AREA] < 120:
        x, y, ww, hh = st[i, :4]
        if ink[max(0,y-40):y+hh+40, max(0,x-40):x+ww+40].sum() == st[i, cv2.CC_STAT_AREA]:
            out[lab == i] = 255
# blank anything outside the page area the photo didn't cover
out[:40] = 255; out[-40:] = 255; out[:, :40] = 255; out[:, -40:] = 255
im = Image.fromarray(out)
im.save('out.pdf', 'PDF', resolution=300.0)
im.save('p3_full.png')
im.resize((1100, 850), Image.LANCZOS).save('p3.png')
im.crop((0, 1500, 1700, 2550)).save('p3_bl.png')
