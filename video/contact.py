# 5x5 contact sheet (432 px tiles) of 25 frames spread over the video -> out/contact.png
import glob, os
from PIL import Image
here = os.path.dirname(os.path.abspath(__file__))
fs = sorted(glob.glob(os.path.join(here, "frames", "f_*.png")))
idx = [round(i * (len(fs) - 1) / 24) for i in range(25)]
sheet = Image.new("RGB", (2160, 2160))
for k, i in enumerate(idx):
    sheet.paste(Image.open(fs[i]).convert("RGB").resize((432, 432), Image.LANCZOS), ((k % 5) * 432, (k // 5) * 432))
os.makedirs(os.path.join(here, "out"), exist_ok=True)
sheet.save(os.path.join(here, "out", "contact.png"))
print("contact.png from frames", idx)
