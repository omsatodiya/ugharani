"""Drive the recording page in headless Chrome on a phone-sized screen, with Chrome's fake mic.

    RECORD_KEY=test DEMO_KEY=owner RECORDINGS_DIR=out/record_check \\
        uv run uvicorn ugharani.main:app --port 8765
    SERVER=http://localhost:8765 RECORD_KEY=test DEMO_KEY=owner RECORDINGS_DIR=out/record_check \\
        uv run python scripts/record_check.py

Checks a wrong key shows "link not valid", goes through consent, records and saves two clips,
checks they are on disk as 16 kHz mono PCM16 WAVs with the right JSON, then deletes them from
the page. Screenshots go to out/record_*.png. Exits non-zero if something is wrong.
"""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import httpx
import websockets

from browser_check import CHROME, Page

SERVER = os.getenv("SERVER", "http://localhost:8765")
KEY = os.getenv("RECORD_KEY", "test")
OWNER = os.getenv("DEMO_KEY", "owner")
FOLDER = Path(os.getenv("RECORDINGS_DIR", "out/record_check"))
PORT = 9334
OUT = Path("out")


async def shot(page: Page, name: str) -> None:
    size = await page.call("Page.getLayoutMetrics")
    height = max(844, int(size["cssContentSize"]["height"]))
    r = await page.call("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                        clip={"x": 0, "y": 0, "width": 390, "height": height, "scale": 1})
    (OUT / f"record_{name}.png").write_bytes(base64.b64decode(r["data"]))
    print(f"  screenshot out/record_{name}.png")


async def record_one(page: Page, seconds: float) -> str:
    prompt = await page.js("document.getElementById('prompt-text').textContent")
    await page.js("document.getElementById('rec').click()")
    await page.wait_for("document.getElementById('rec').classList.contains('on')")
    await asyncio.sleep(seconds)
    await page.js("document.getElementById('rec').click()")
    await page.wait_for("!document.getElementById('take').hidden")
    return prompt


async def main() -> int:
    if not CHROME:
        print("no Chrome or Edge found; set CHROME=path")
        return 2
    OUT.mkdir(exist_ok=True)
    problems = []
    profile = tempfile.mkdtemp(prefix="ugharani-chrome-")
    chrome = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}",
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required", "--no-first-run", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        tabs = []
        async with httpx.AsyncClient() as http:
            for _ in range(50):
                try:
                    tabs = (await http.get(f"http://127.0.0.1:{PORT}/json")).json()
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.2)
        target = next((t for t in tabs if t["type"] == "page"), None)
        if target is None:
            print(f"Chrome did not open its debugging port {PORT} (is another Chrome using it?)")
            return 2
        async with websockets.connect(target["webSocketDebuggerUrl"], max_size=2**26) as ws:
            page = Page(ws)
            await page.call("Page.enable")
            await page.call("Runtime.enable")
            await page.call("Emulation.setDeviceMetricsOverride", width=390, height=844,
                            deviceScaleFactor=1, mobile=True)

            await page.call("Page.navigate", url=f"{SERVER}/record.html?k=wrong")
            await page.wait_for("!document.getElementById('invalid').hidden")
            print("wrong key: 'link not valid' shown")
            await shot(page, "invalid")

            await page.call("Page.navigate", url=f"{SERVER}/record.html?k={KEY}")
            await page.wait_for("!document.getElementById('consent').hidden")
            # a browser dialog would block a volunteer's page: note it if one is ever opened
            await page.js("['alert','confirm','prompt'].forEach(f => window[f] = () => { window.__dialog = f; })")
            await shot(page, "consent")
            if await page.js("document.getElementById('record').hidden") is not True:
                problems.append("the recording screen showed before consent")
            await page.js("document.getElementById('region').value = 'saurashtra'")
            await page.js("document.getElementById('agree').click()")
            await page.wait_for("!document.getElementById('record').hidden")
            await shot(page, "prompt")

            # mic setup that is slow, then fails: buttons wait for it, and the mic is let go after
            await page.js("""(() => {
              const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
              window.__realGUM = real; window.__realNode = window.AudioWorkletNode;
              navigator.mediaDevices.getUserMedia = async (c) => {
                const s = await real(c); window.__stream = s;
                await new Promise((r) => setTimeout(r, 800)); return s;
              };
              window.AudioWorkletNode = function () { throw new Error("test: worklet failed"); };
            })()""")
            await page.js("document.getElementById('rec').click()")
            await asyncio.sleep(0.3)
            pending = await page.js("['skip','rec','delete'].map(id => document.getElementById(id).disabled)")
            if pending != [True, True, True]:
                problems.append(f"skip / record / delete not blocked while the mic starts: {pending}")
            await page.wait_for("document.getElementById('status').className.includes('bad')")
            after = await page.js("({live: window.__stream.getTracks().map(t => t.readyState), "
                                  "skip: document.getElementById('skip').disabled, "
                                  "rec: document.getElementById('rec').disabled})")
            print("failed mic setup:", after)
            if after != {"live": ["ended"], "skip": False, "rec": False}:
                problems.append(f"after a failed mic setup: {after}")
            await page.js("navigator.mediaDevices.getUserMedia = window.__realGUM; "
                          "window.AudioWorkletNode = window.__realNode")

            texts = []
            for n in range(2):
                texts.append(await record_one(page, 1.5 + n))
                if n == 0:
                    await shot(page, "take")
                before = await page.js("document.getElementById('progress').textContent")
                await page.js("document.getElementById('save').click()")
                await page.wait_for("document.getElementById('status').textContent.includes('Saved')")
                after = await page.js("document.getElementById('progress').textContent")
                print(f"saved clip {n + 1}: progress {before} -> {after}")
            await shot(page, "after_save")
            speaker = await page.js("JSON.parse(localStorage.getItem('ugharani.record.speaker'))")
            saved = await page.js("JSON.parse(localStorage.getItem('ugharani.record.saved.' + "
                                  "JSON.parse(localStorage.getItem('ugharani.record.speaker'))))")
            print(f"speaker {speaker}, saved in the browser: {saved}")
            if not isinstance(speaker, str) or len(speaker) < 24:
                problems.append(f"speaker id is not a long random one: {speaker!r}")
            elif speaker in await page.js("document.body.innerText"):
                problems.append("the speaker id is shown on the page")

            metas = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FOLDER.glob("*.json"))]
            mine = [m for m in metas if m["speaker"] == speaker]
            if len(mine) != 2:
                problems.append(f"expected 2 clips on disk for {speaker}, found {len(mine)}")
            for m in mine:
                with wave.open(str(FOLDER / f"{m['id']}.wav")) as w:
                    fmt = (w.getnchannels(), w.getsampwidth(), w.getframerate())
                    secs = w.getnframes() / w.getframerate()
                    loud = max(abs(x) for x in memoryview(w.readframes(w.getnframes())).cast("h"))
                print(f"  {m['id']}.wav: {fmt}, {secs:.2f}s, peak {loud}; json {m}")
                if loud < 100:
                    problems.append(f"{m['id']}.wav is silent")
                if fmt != (1, 2, 16000):
                    problems.append(f"{m['id']}.wav is {fmt}")
                if m["text"] not in texts or m["region"] != "saurashtra" or m["source"] != "recorded":
                    problems.append(f"{m['id']}.json is wrong: {m}")
            async with httpx.AsyncClient(base_url=SERVER) as http:
                r = await http.get("/record/summary", params={"k": OWNER})
                mine_on_server = (await http.get("/record/mine", params={"k": KEY, "speaker": speaker})).json()
            print("owner summary:", r.status_code, r.text)
            if r.status_code != 200:
                problems.append(f"owner summary answered {r.status_code}")
            elif r.json()["speakers"].get(speaker, 0) < 2 or r.json()["clips"] < 2:
                problems.append(f"owner summary does not count this run's 2 clips: {r.json()}")
            if sorted(mine_on_server.get("prompt_ids", [])) != sorted(saved or []):
                problems.append(f"/record/mine {mine_on_server} differs from the browser's {saved}")

            await page.js("document.getElementById('delete').click()")
            await page.wait_for("!document.getElementById('confirm').hidden")
            await shot(page, "confirm_delete")
            await page.js("document.getElementById('confirm-yes').click()")
            await page.wait_for("document.getElementById('delete-status').textContent.includes('deleted')")
            print("delete:", await page.js("document.getElementById('delete-status').textContent"))
            left = [p for p in FOLDER.glob("*.json")
                    if json.loads(p.read_text(encoding="utf-8"))["speaker"] == speaker]
            if left:
                problems.append(f"{len(left)} clips left after delete")
            await shot(page, "deleted")

            # a browser that still remembers clips the server no longer has (an owner delete-all)
            await page.js(f"localStorage.setItem('ugharani.record.saved.{speaker}', '{json.dumps(saved)}')")
            await page.call("Page.navigate", url=f"{SERVER}/record.html?k={KEY}")
            await page.wait_for("!document.getElementById('consent').hidden")
            if await page.js("document.getElementById('resume-note').hidden") is not True:
                problems.append("after the server lost the clips, the page still says some are saved")
            else:
                print("stale browser list: reconciled with /record/mine, nothing shown as saved")
            await page.js("document.getElementById('agree').click()")
            await page.wait_for("!document.getElementById('record').hidden")

            for _ in range(60):  # skip to the end: the done screen
                if await page.js("!document.getElementById('done').hidden"):
                    break
                await page.js("document.getElementById('skip').click()")
            await page.wait_for("!document.getElementById('done').hidden")
            await shot(page, "done")
            if await page.js("window.__dialog || null"):
                problems.append("the page opened a browser dialog")
    finally:
        chrome.terminate()
        shutil.rmtree(profile, ignore_errors=True)
    print("OK" if not problems else "PROBLEMS: " + "; ".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
