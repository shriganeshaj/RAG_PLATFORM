"""Screenshot the non-chat pages against the same mocked API, to check they hold up under the new theme.

Endpoints the mock does not know answer 404, so these pages show their empty/error states; the point
is the shell, tokens and typography, not the data. Usage: python scripts/visual_pages.py [light|dark]
"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from visual_check import BASE, install_mocks

OUT = Path(__file__).parent / "shots"
PAGES = ["admin/login", "collections", "traces", "metrics", "eval-compare", "mcp", "admin", "admin/users", "account", "login"]


def main():
    theme = sys.argv[1] if len(sys.argv) > 1 else "light"
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": 1536, "height": 1024}, device_scale_factor=1)
        ctx.add_init_script(f"localStorage.setItem('rag_theme','{theme}')")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        install_mocks(page)
        for name in PAGES:
            page.goto(f"{BASE}/{name}")
            page.wait_for_timeout(1200)
            page.screenshot(path=str(OUT / f"page-{name.replace('/', '-')}-{theme}.png"))
        browser.close()
    print("page errors:", errors or "none")


if __name__ == "__main__":
    main()
