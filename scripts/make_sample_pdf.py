"""Generate a small demo PDF with known content (fictional product).

The facts here are invented for demonstration and are the ground truth for
examples/sample_qa.jsonl and scripts/evaluate.py.

Usage: python scripts/make_sample_pdf.py [output.pdf]
Requires: reportlab (dev extra).
"""

from __future__ import annotations

import sys
from pathlib import Path

PAGES: list[str] = [
    # Page 1
    (
        "Aurora Smart Thermostat — Product Manual\n"
        "The Aurora Smart Thermostat model AUR-2000 is a programmable heating and "
        "cooling controller for residential homes. It supports schedules for up to "
        "seven days, with four programmable periods per day. The device connects "
        "to home Wi-Fi using WPA2 encryption and can be controlled from the Aurora "
        "mobile application on iOS and Android. A firmware update in version 2.3 "
        "added geofencing, which adjusts the temperature when the last occupant "
        "leaves home. The thermostat measures indoor temperature with an accuracy "
        "of plus or minus 0.5 degrees Celsius."
    ),
    # Page 2
    (
        "Installation and Compatibility\n"
        "The Aurora thermostat is compatible with most 24V heating and cooling "
        "systems, including furnaces, boilers, heat pumps, and central air "
        "conditioners. It is not compatible with line-voltage 120V or 240V systems. "
        "Installation takes about thirty minutes: turn off power at the breaker, "
        "label the existing wires, connect the corresponding wires to the Aurora "
        "backplate, mount the display, and restore power. A C-wire is required "
        "for continuous Wi-Fi operation, or shoppers may use the optional C-wire "
        "adapter included in the box. The required tools are a small flathead "
        "screwdriver and a drill for wall anchors."
    ),
    # Page 3
    (
        "Warranty and Support\n"
        "The Aurora Smart Thermostat includes a three-year limited warranty "
        "covering manufacturing defects in parts and labour. The warranty does "
        "not cover damage from power surges, water ingress, or installation by "
        "an unlicensed contractor. Customers can extend coverage to five years "
        "by registering the device within sixty days of purchase. Technical "
        "support is available by phone seven days a week from 8am to 10pm, and "
        "the average first response time for email support is four hours. "
        "Replacement units are shipped within two business days by free courier."
    ),
]


def build(output: str | Path) -> Path:
    from reportlab.lib.enums import TA_JUSTIFY
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    normal = styles["Normal"]
    normal.alignment = TA_JUSTIFY
    story = []
    for i, text in enumerate(PAGES):
        title, _, body = text.partition("\n")
        story.append(Paragraph(title, styles["Heading1"]))
        story.append(Paragraph(body, normal))
        if i < len(PAGES) - 1:
            from reportlab.platypus import PageBreak

            story.append(Spacer(1, 12))
            story.append(PageBreak())
    SimpleDocTemplate(str(out), pagesize=LETTER).build(story)
    return out


if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else "examples/aurora-thermostat-manual.pdf"
    print(build(dest))
