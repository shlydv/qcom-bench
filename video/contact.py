# 4x4 contact sheet (540 px tiles) of 16 frames spread over the video -> out/contact.png
import glob, os
from PIL import Image
here = os.path.dirname(os.path.abspath(__file__))
fs = sorted(glob.glob(os.path.join(here, "frames", "f_*.png")))
idx = [round(i * (len(fs) - 1) / 15) for i in range(16)]
sheet = Image.new("RGB", (2160, 2160))
for k, i in enumerate(idx):
    sheet.paste(Image.open(fs[i]).convert("RGB").resize((540, 540), Image.LANCZOS), ((k % 4) * 540, (k // 4) * 540))
os.makedirs(os.path.join(here, "out"), exist_ok=True)
sheet.save(os.path.join(here, "out", "contact.png"))
print("contact.png from frames", idx)
