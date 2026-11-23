// Renders every frame of replay.html through headless Chrome's DevTools protocol.
// usage: node capture.mjs [--frames=0,30,60 | --times=1.5,3.2] [--out=frames]
import { spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const FPS = 30;
const arg = (k) => (process.argv.find((a) => a.startsWith(`--${k}=`)) || "").split("=")[1];
const outDir = resolve(HERE, arg("out") || "frames");
mkdirSync(outDir, { recursive: true });
if (!arg("frames") && !arg("times") && !arg("textcheck")) for (const f of readdirSync(outDir)) if (f.startsWith("f_")) rmSync(join(outDir, f));

const profile = mkdtempSync(join(tmpdir(), "replay-chrome-"));
const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`,
  "--window-size=1080,1080", "--hide-scrollbars", "--force-device-scale-factor=1", "--no-first-run",
  "--no-default-browser-check", "--disable-extensions", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
const cleanup = () => { try { chrome.kill("SIGKILL"); } catch {} try { rmSync(profile, { recursive: true, force: true }); } catch {} };
process.on("exit", cleanup); process.on("SIGINT", () => { cleanup(); process.exit(1); });

const wsUrl = await new Promise((res, rej) => {
  let buf = ""; const to = setTimeout(() => rej(new Error("no DevTools URL from Chrome")), 20000);
  chrome.stderr.on("data", (d) => { buf += d; const m = buf.match(/DevTools listening on (ws:\/\/\S+)/); if (m) { clearTimeout(to); res(m[1]); } });
  chrome.on("exit", () => rej(new Error("Chrome exited early")));
});
const port = new URL(wsUrl).port;
const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = targets.find((t) => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => (ws.onopen = r));
let id = 0; const pend = new Map();
ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && pend.has(m.id)) { const { res, rej } = pend.get(m.id); pend.delete(m.id); m.error ? rej(new Error(JSON.stringify(m.error))) : res(m.result); } };
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pend.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); });

await send("Page.enable"); await send("Runtime.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1080, height: 1080, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: pathToFileURL(join(HERE, "replay.html")).href + "?t=0" });
await new Promise((r) => setTimeout(r, 1000));
const ev = async (expr) => (await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true })).result.value;
const DURATION = await ev("window.DURATION");
if (arg("info")) { console.log(await ev("JSON.stringify(window.TIMELINE)")); ws.close(); cleanup(); process.exit(0); }
const total = Math.round(DURATION * FPS);
console.log(`duration ${DURATION.toFixed(2)} s -> ${total} frames`);

let list;
if (arg("frames")) list = arg("frames").split(",").map(Number);
else if (arg("times")) list = arg("times").split(",").map((s) => Math.min(total - 1, Math.round(parseFloat(s) * FPS)));
else list = Array.from({ length: total }, (_, i) => i);
const idRe = /\bP(10|[1-9])\b/; let badText = 0;
for (const f of list) {
  await ev(`window.renderAt(${f / FPS})`);
  if (arg("textcheck")) { const tx = await ev("document.getElementById('stage').innerText"); if (idRe.test(tx)) { badText++; console.log("BARE PRODUCT ID at frame", f, tx.match(idRe)[0]); } continue; }
  const shot = await send("Page.captureScreenshot", { format: "png", clip: { x: 0, y: 0, width: 1080, height: 1080, scale: 1 } });
  writeFileSync(join(outDir, `f_${String(f).padStart(5, "0")}.png`), Buffer.from(shot.data, "base64"));
  if (f % 150 === 0) console.log("frame", f);
}
ws.close(); cleanup();
console.log(arg("textcheck") ? `text check: ${badText} frames with bare product ids of ${list.length}` : `done ${list.length} frames`);
