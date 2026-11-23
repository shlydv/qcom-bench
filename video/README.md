# Season replay video (1080x1080, 30 fps, no audio)

Replays seed 4 of the two season runs (Inkling 2 Mini vs DeepSeek V4.1 Flash).

1. `./make.sh` runs everything below in order (about a few minutes).
2. `build_data.py` reads the two `runs/*/episodes.jsonl` files (read-only), computes every number,
   checks every quote is verbatim (whitespace-collapsed substring), writes `data.js`, fails loudly on any mismatch.
3. `replay.html` is the whole animation as a pure function `renderAt(t)`; open it in a browser to watch
   (space = pause, left/right = seek 1 s) or use `replay.html?t=12.3` for one still frame.
4. `capture.mjs` drives headless Chrome over DevTools and writes `frames/f_%05d.png`
   (`--times=1.5,20` renders only those moments).
5. `encode.swift` turns the frames into `out/season-replay.mp4` (H.264, ~8 Mbit/s) with AVFoundation.
6. `quotes_report.txt` lists every on-screen quote piece with its message index.
7. Contact sheet: `../.venv/bin/python contact.py` writes `out/contact.png`.
