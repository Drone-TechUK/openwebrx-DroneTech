"""Copies the monitor page beside simulated sessions, to view in any browser.

    python3 -m linkmonitor.scenarios SITE/recordings
    python3 -m linkmonitor.publish SITE
"""

import os
import shutil
import sys

PAGE = os.path.join(os.path.dirname(__file__), "page")

HEAD = """<title>RF link monitor</title>
<meta name="claude:search" content="A simulated radio link monitor for telemetry and control links. It stacks a live waterfall for each band, 433 MHz, 868 to 915 MHz and 2.4 GHz, and each zooms on its own from the whole session to a single packet. Tick the bands to listen to, or collapse one to a small row. A sidebar holds the Link List and a Timeline, and pop-ups report new links. A link that returns with a registered ID goes green again; other returns are marked likely or possible. Pick a simulation, pause, zoom and save CSV files.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700&display=swap">"""


def main(site):
    for name in ("monitor.css", "monitor.js"):
        shutil.copy(os.path.join(PAGE, name), site)
    with open(os.path.join(PAGE, "index.html"), encoding="utf-8") as f:
        page = f.read()
    # the unit in the field has no internet, so web fonts are only for this copy
    with open(os.path.join(site, "index.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(page.replace("<title>RF link monitor</title>", HEAD))


if __name__ == "__main__":
    main(sys.argv[1])
