"""
Records the /stitch demo video. Start the dev server first, then:

    pip install playwright
    playwright install ffmpeg
    python demo/record_demo.py       # English -> demo.mp4
    python demo/record_demo.py zh    # Traditional Chinese -> demo_zh.mp4

Uses the Chrome already installed on Windows. Output goes to demo/output/.
"""
import base64
import shutil
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from i18n import get_translations  # noqa: E402

LANG = "zh" if "zh" in sys.argv[1:] else "en"
SUFFIX = "_zh" if LANG == "zh" else ""
T = get_translations(LANG)

PAGE_URL = "http://localhost:5000/stitch?lang=" + LANG
VIDEO_URL = "https://www.youtube.com/watch?v=I8IAt7KgE8Y"
SIZE = {"width": 1280, "height": 720}
OUT = Path(__file__).parent / "output"
SPEED = 1.5  # playback speed of the final demo.mp4

# (English, Traditional Chinese)
CAPTIONS = {k: v[LANG == "zh"] for k, v in {
    "title": ("YouTube Screenshot Stitcher",
     "YouTube 截圖合併工具"),
    "paste": ("Paste a URL to preview the video",
     "貼上網址即可預覽影片"),
    "jump": ("Jump to a time and add it. Capture is automatic",
     "跳到指定時間並加入,系統會自動擷取"),
    "watch": ("Pick frames while watching",
     "邊看影片邊挑畫面"),
    "pause": ("Pause, then add",
     "暫停後按加入"),
    "zoom": ("Click a thumbnail to see the full frame",
     "點縮圖可以放大檢視完整畫面"),
    "main": ("Keep the main picture for the first frame",
     "第一張保留主要畫面"),
    "band": ("Keep only the subtitle band",
     "其他張只保留字幕區域"),
    "apply": ("Apply a crop to the others in one click",
     "一鍵把裁切套用到其他張"),
    "reorder": ("Reorder screenshots",
     "調整截圖順序"),
    "remove": ("Remove a screenshot",
     "移除不要的截圖"),
    "gap": ("Adjust the gap between strips",
     "調整圖片之間的間距"),
    "download": ("Download everything as one image",
     "全部合併成一張圖片下載"),
}.items()}

# Playwright videos have no mouse cursor, so draw one, plus a caption bar.
OVERLAY_JS = """() => {
  const make = (id, css) => {
    const d = document.createElement('div');
    d.id = id; d.popover = 'manual'; d.style.cssText = css;
    document.body.appendChild(d); d.showPopover();
  };
  make('demo-wm', 'position:fixed;inset:14px 18px auto auto;margin:0;border:0;padding:0;background:none;' +
       'color:#000;opacity:.3;font:600 18px sans-serif;pointer-events:none');
  document.getElementById('demo-wm').textContent = '@ckwangt · yt-clip-tool';
  make('demo-cap', 'position:fixed;inset:auto 0 18px 0;margin:0 auto;border:0;border-radius:10px;' +
       'padding:10px 22px;background:rgba(0,0,0,.82);color:#fff;font:600 22px "Microsoft JhengHei",sans-serif;pointer-events:none');
  make('demo-cur', 'position:fixed;inset:auto;left:640px;top:360px;margin:-11px 0 0 -11px;width:22px;height:22px;' +
       'padding:0;border:3px solid #fff;border-radius:50%;background:#ff3b30;box-shadow:0 0 6px #000;' +
       'pointer-events:none;transition:left .6s,top .6s,transform .15s');
}"""


def raise_overlay(page):
    """Puts the cursor and caption back above the zoom dialog."""
    page.evaluate("""() => ['demo-wm', 'demo-cap', 'demo-cur'].forEach(id => {
        const d = document.getElementById(id); d.hidePopover(); d.showPopover(); })""")


def caption(page, text, hold=900):
    page.evaluate("t => document.getElementById('demo-cap').textContent = t", text)
    page.wait_for_timeout(hold)


def point(page, locator, x_ratio=0.5, scroll=True):
    """Scrolls the element into view and glides the cursor to it."""
    if scroll:
        locator.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
        page.wait_for_timeout(600)
    box = locator.bounding_box()
    x, y = box["x"] + box["width"] * x_ratio, box["y"] + box["height"] / 2
    page.evaluate("([x, y]) => { const c = document.getElementById('demo-cur');"
                  " c.style.left = x + 'px'; c.style.top = y + 'px'; }", [x, y])
    page.wait_for_timeout(700)
    return x, y


def pulse(page):
    page.evaluate("() => { const c = document.getElementById('demo-cur');"
                  " c.style.transform = 'scale(1.6)'; setTimeout(() => c.style.transform = '', 180); }")
    page.wait_for_timeout(200)


def click(page, locator):
    point(page, locator)
    pulse(page)
    locator.click()
    page.wait_for_timeout(500)


def type_text(page, locator, text):
    click(page, locator)
    locator.fill("")
    locator.press_sequentially(text, delay=110)
    page.wait_for_timeout(300)


def wait_paused(page):
    page.wait_for_function("player.getPlayerState() === YT.PlayerState.PAUSED", timeout=30000)
    page.wait_for_timeout(900)


def wait_thumbs(page, count):
    page.wait_for_function(f"document.querySelectorAll('.thumb img').length === {count}", timeout=90000)
    page.wait_for_timeout(900)


def add_current(page, count):
    click(page, page.locator("#add-current"))
    wait_thumbs(page, count)
    # Scroll down to show what was just captured.
    page.locator(".item").nth(count - 1).evaluate(
        "e => e.scrollIntoView({behavior: 'smooth', block: 'center'})")
    page.wait_for_timeout(2000)


def scroll_to_preview(page):
    """Puts the gap slider at the top, so the whole combined image shows below."""
    page.locator("#gap").evaluate("""e => {
        document.documentElement.style.overflowAnchor = 'none';
        window.scrollTo({top: e.getBoundingClientRect().top + scrollY - 24, behavior: 'smooth'});
    }""")
    page.wait_for_timeout(1500)


def scroll_to_bottom(page):
    """Shows the end of the combined image, where screenshots get added and removed."""
    page.evaluate("""() => {
        document.body.style.paddingBottom = '90px';  // keeps the caption bar off the image
        window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'smooth'});
    }""")
    page.wait_for_timeout(1800)


def play_until(page, second):
    """Plays the preview and pauses it at the given second."""
    point(page, page.locator("#player-wrap"))
    pulse(page)
    page.evaluate("player.playVideo()")
    page.wait_for_function(
        f"player.getCurrentTime() >= {second} && (player.pauseVideo(), true)",
        polling=50, timeout=60000)
    pulse(page)
    wait_paused(page)


def slide(page, item, which, target):
    """which: 0 = top slider, 1 = bottom slider."""
    slider = page.locator(".item").nth(item).locator("input[type=range]").nth(which)
    start = int(slider.input_value())
    point(page, slider, start / 100)
    for step in range(1, 13):
        value = round(start + (target - start) * step / 12)
        slider.fill(str(value))
        box = slider.bounding_box()
        page.evaluate("([x, y]) => { const c = document.getElementById('demo-cur');"
                      " c.style.left = x + 'px'; c.style.top = y + 'px'; }",
                      [box["x"] + box["width"] * value / 100, box["y"] + box["height"] / 2])
        page.wait_for_timeout(60)
    page.wait_for_timeout(700)


def item_button(page, item, name):
    return page.locator(".item").nth(item).get_by_role("button", name=name)


def zoom(page, thumb):
    """Opens the full-size frame, holds it, then closes it."""
    opened = "document.getElementById('zoom').open && document.getElementById('zoom-img').naturalWidth > 0"
    click(page, thumb)
    if not page.evaluate("document.getElementById('zoom').open"):
        print("Zoom view did not stay open; opening it again.")
        thumb.click()
    page.wait_for_function(opened, timeout=15000)
    raise_overlay(page)
    page.wait_for_timeout(2000)
    # Any click closes the view, including a real one in the recording window.
    if page.evaluate("document.getElementById('zoom').open"):
        point(page, page.locator("#zoom-img"), scroll=False)
        pulse(page)
        page.evaluate("document.getElementById('zoom').close()")
        page.wait_for_timeout(500)


def run_steps(page):
    url_box, time_box = page.locator("#url"), page.locator("#manual")

    # 1-2: open the page and load the video
    caption(page, CAPTIONS["title"], 2000)
    caption(page, CAPTIONS["paste"])
    click(page, url_box)
    url_box.fill(VIDEO_URL)  # appears at once, like a paste
    page.wait_for_timeout(900)
    click(page, page.get_by_role("button", name=T["stitch_load"]))
    page.wait_for_selector("#add-current:not([disabled])", timeout=30000)
    page.wait_for_timeout(1500)

    # 3: jump with Enter, then add
    caption(page, CAPTIONS["jump"])
    type_text(page, time_box, "0:6")
    time_box.press("Enter")
    wait_paused(page)
    add_current(page, 1)

    # 4-5: play, pause, add
    caption(page, CAPTIONS["watch"])
    play_until(page, 8.0)
    add_current(page, 2)
    scroll_to_bottom(page)  # how it looks so far
    caption(page, CAPTIONS["pause"])
    play_until(page, 10.2)
    add_current(page, 3)
    scroll_to_bottom(page)

    # 6: zoom
    caption(page, CAPTIONS["zoom"])
    zoom(page, page.locator(".thumb").nth(0))

    # 7-9: crop
    caption(page, CAPTIONS["main"])
    slide(page, 0, 1, 90)
    caption(page, CAPTIONS["band"])
    slide(page, 1, 1, 90)
    slide(page, 1, 0, 83)
    caption(page, CAPTIONS["apply"])
    click(page, item_button(page, 1, T["stitch_apply"]))
    page.wait_for_timeout(1500)

    # 10: reorder
    caption(page, CAPTIONS["reorder"])
    click(page, item_button(page, 2, T["stitch_up"]))
    page.wait_for_timeout(1200)
    click(page, item_button(page, 1, T["stitch_down"]))
    page.wait_for_timeout(1000)

    # 11: add one more, then remove it
    caption(page, CAPTIONS["remove"])
    type_text(page, time_box, "0:12")
    time_box.press("Enter")
    wait_paused(page)
    add_current(page, 4)
    scroll_to_bottom(page)
    click(page, item_button(page, 3, T["stitch_remove"]))
    page.wait_for_timeout(1000)
    scroll_to_bottom(page)

    # 12: gap
    caption(page, CAPTIONS["gap"])
    # Hold the page still, so the gap changes are visible on the combined image.
    scroll_to_preview(page)
    gap = page.locator("#gap")
    point(page, gap, 0, scroll=False)
    for value in range(0, 21, 2):
        gap.fill(str(value))
        page.wait_for_timeout(120)
    page.wait_for_timeout(1500)
    for value in range(20, -1, -2):
        gap.fill(str(value))
        page.wait_for_timeout(120)
    page.wait_for_timeout(1200)

    # 13: download and show the result
    caption(page, CAPTIONS["download"])
    point(page, page.locator("#download"))
    pulse(page)
    with page.expect_download() as download:
        page.locator("#download").click()
    result = OUT / f"result{SUFFIX}.jpg"
    download.value.save_as(result)
    data = base64.b64encode(result.read_bytes()).decode()
    page.evaluate("""src => {
        const d = document.createElement('dialog');
        d.style.cssText = 'padding:0;border:0';
        const img = document.createElement('img');
        img.src = src; img.style.cssText = 'display:block;max-height:84vh;max-width:90vw';
        d.appendChild(img); document.body.appendChild(d); d.showModal();
    }""", "data:image/jpeg;base64," + data)
    raise_overlay(page)
    page.wait_for_timeout(4000)


def find_ffmpeg():
    if shutil.which("ffmpeg"):
        return shutil.which("ffmpeg")
    root = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    return next((str(p) for p in root.glob("Gyan.FFmpeg*/**/ffmpeg.exe")), None)


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context(viewport=SIZE, record_video_dir=str(OUT),
                                      record_video_size=SIZE, accept_downloads=True,
                                      locale="zh-TW" if LANG == "zh" else "en-US")
        page = context.new_page()
        page.goto(PAGE_URL)
        page.evaluate(OVERLAY_JS)
        try:
            run_steps(page)
        finally:
            video = page.video
            context.close()
            webm = OUT / f"demo{SUFFIX}.webm"
            video.save_as(webm)
            video.delete()
            browser.close()

    ffmpeg = find_ffmpeg()
    if ffmpeg:
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(webm),
                        "-filter:v", f"setpts=PTS/{SPEED}", "-r", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(OUT / f"demo{SUFFIX}.mp4")], check=True)
        webm.unlink()  # only the mp4 is wanted; kept if the conversion fails
    else:
        print("ffmpeg not found: no demo.mp4 was made; keeping demo.webm (normal speed).")
    print("Done:", OUT)


if __name__ == "__main__":
    main()
