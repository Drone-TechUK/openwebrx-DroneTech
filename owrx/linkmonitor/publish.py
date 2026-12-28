"""Copies the monitor page beside simulated sessions, to view in any browser.

    python3 -m owrx.linkmonitor.scenarios SITE/recordings
    python3 -m owrx.linkmonitor.publish SITE
"""

import os
import shutil
import sys

PAGE = os.path.join(os.path.dirname(__file__), "..", "..", "htdocs", "monitor")

HEAD = """<title>RF link monitor</title>
<meta name="claude:search" content="A simulated radio link monitor for telemetry and control links. It lists each link on the air, raises an alert when a new one starts, and shows a waterfall that zooms from the whole session to a single packet. It also works out the network ID of SiK radios and warns when two share one. Pick one of seven simulated sessions, pause, zoom, look back, add marks and save CSV files.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700&display=swap">"""


def main(site):
    for name in ("monitor.css", "monitor.js"):
        shutil.copy(os.path.join(PAGE, name), site)
    with open(os.path.join(PAGE, "index.html")) as f:
        page = f.read()
    # the unit in the field has no internet, so web fonts are only for this copy
    with open(os.path.join(site, "index.html"), "w") as f:
        f.write(page.replace("<title>RF link monitor</title>", HEAD))


if __name__ == "__main__":
    main(sys.argv[1])
