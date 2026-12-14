"""Draws docs/diagrams/architecture.png with the official AWS / tool icons.

The icons come from the `diagrams` package (no Graphviz needed, we only use its PNGs).
Run from the repo root:
    uv run --no-project --python 3.12 --with diagrams --with matplotlib python docs/diagrams/architecture.py
"""
import pathlib

import diagrams
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

ICON = 7.5
ICONS = pathlib.Path(diagrams.__file__).parent.parent / "resources"
OUT = pathlib.Path(__file__).with_name("architecture.png")

AWS_ORANGE = "#FF9900"
VPC_GREEN = "#248814"
PRIV_BLUE = "#147EBA"
PUB_GREEN = "#7AA116"
GREY = "#5A6B86"
INK = "#232F3E"

fig, ax = plt.subplots(figsize=(18, 10), dpi=110)
ax.set_xlim(0, 180)
ax.set_ylim(0, 100)
ax.axis("off")
ax.set_aspect("equal")


def icon(path, x, y, size=8, label=None, sub=None):
    """Place an icon `size` units wide centred on (x, y), label underneath."""
    img = plt.imread(ICONS / path)
    h = size * img.shape[0] / img.shape[1]
    ax.imshow(img, extent=(x - size / 2, x + size / 2, y - h / 2, y + h / 2), zorder=3, interpolation="antialiased")
    dy = h / 2 + 1.2
    if label:
        ax.text(x, y - dy, label, ha="center", va="top", fontsize=10.5, weight="bold", color=INK)
    if sub:
        ax.text(x, y - dy - 2.9, sub, ha="center", va="top", fontsize=8.6, color=GREY, linespacing=1.25)


def box(x, y, w, h, title, color, dashed=False, fill="none", title_icon=None):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=1.2",
                                lw=1.8, ec=color, fc=fill, ls=(0, (5, 3)) if dashed else "-"))
    tx = x + 1.5
    if title_icon:
        img = plt.imread(ICONS / title_icon)
        ax.imshow(img, extent=(x + 0.8, x + 4.4, y + h - 4.4, y + h - 0.8), zorder=3)
        tx = x + 5.2
    ax.text(tx, y + h - 2.6, title, ha="left", va="center", fontsize=10, weight="bold", color=color)


def arrow(a, b, text=None, color=INK, dashed=False, rad=0.0, tpos=0.5, toff=(0, 1.6)):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=16, lw=1.6, color=color,
                                 ls=(0, (5, 3)) if dashed else "-",
                                 connectionstyle=f"arc3,rad={rad}", shrinkA=4, shrinkB=4))
    if text:
        mx = a[0] + (b[0] - a[0]) * tpos + toff[0]
        my = a[1] + (b[1] - a[1]) * tpos + toff[1]
        ax.text(mx, my, text, ha="center", va="bottom", fontsize=8.4, color=color, style="italic",
                bbox=dict(fc="white", ec="none", pad=0.6))


# ------------------------------------------------------------------ title
ax.text(90, 97, "Mineral Lease Acquisition – Data Platform Architecture", ha="center",
        fontsize=17, weight="bold", color=INK)
ax.text(90, 93.4, "County land records + prospect maps  →  one PostGIS database  →  owner groups & prospect reports",
        ha="center", fontsize=10.5, color=GREY)

# ------------------------------------------------------------------ sources
box(2, 10, 30, 78, "Data sources (files)", GREY, fill="#F7F8FA")
icon("programming/flowchart/multiple-documents.png", 17, 78, ICON, "County tax rolls",
     "fixed-width text exports\nper county")
icon("programming/flowchart/document.png", 17, 60, ICON, "County parcel exports",
     "Excel + district levies")
icon("generic/network/subnet.png", 17, 42, ICON, "State parcel layer",
     "parcel shapes (GeoJSON)")
icon("programming/flowchart/stored-data.png", 17, 25, ICON, "Prospect maps",
     "operator shapefiles\n(tiers + leased land)")

# ------------------------------------------------------------------ analyst workstation
box(38, 30, 30, 58, "Analyst workstation", INK, fill="#FFFFFF")
icon("aws/general/client.png", 53, 78, ICON, "Laptop (Windows)", "AWS CLI · Session Manager plugin")
icon("programming/language/python.png", 47, 55, ICON, "Python loaders", "load · match\nQA · reports")
icon("onprem/database/postgresql.png", 61.5, 55, ICON, "pgAdmin", "read-only access")

arrow((32, 62), (40, 60), "files")

# ------------------------------------------------------------------ AWS cloud
box(74, 6, 74, 84, "AWS Cloud – one Region", AWS_ORANGE, title_icon="aws/general/general.png")
box(78, 26, 66, 56, "VPC 10.20.0.0/16", VPC_GREEN, title_icon="aws/network/vpc.png")
box(81, 30, 24, 44, "Public subnet", PUB_GREEN, fill="#F2F8E8")
box(110, 30, 31, 44, "Private subnets (2 AZs)", PRIV_BLUE, fill="#EAF3FA")

icon("aws/management/systems-manager.png", 93, 66, ICON, "Session Manager", "port-forward tunnel\nno SSH, no open ports")
icon("aws/compute/ec2-instance.png", 93, 41, ICON, "Admin host (EC2)", "t4g · IAM role")
icon("aws/database/rds-postgresql-instance.png", 125.5, 58, 11, "PostgreSQL 17 + PostGIS",
     "Amazon RDS · encrypted\nnot publicly accessible")
ax.text(125.5, 39, "schemas:\nmeta · raw · staging\ncore · match · gis · crm", ha="center", va="top",
        fontsize=8.2, color=PRIV_BLUE, family="monospace")

icon("aws/security/secrets-manager.png", 87, 16, ICON, "Secrets Manager", "DB passwords per role")
icon("aws/security/key-management-service.png", 108, 16, ICON, "KMS", "storage encryption key")
icon("aws/management/cloudformation.png", 129, 16, ICON, "CloudFormation", "whole stack as code")

# tunnel + connections
arrow((66, 77), (88.5, 68), "aws ssm start-session\nlocal port → DB", color=AWS_ORANGE, tpos=0.12, toff=(1, 1.4))
arrow((93, 52.5), (93, 45.5))
arrow((97.5, 42), (119.5, 56), "TLS · port 5432", color=PRIV_BLUE, tpos=0.45, toff=(-1.5, 0.8))
arrow((55, 30), (83, 19), "get password", color=GREY, dashed=True, tpos=0.4, toff=(-3, 0.5))
arrow((109, 21), (116, 30), "encrypts", color=GREY, dashed=True, tpos=0.5, toff=(4.5, -1))

# ------------------------------------------------------------------ outputs
box(152, 10, 26, 78, "Outputs", INK, fill="#F7F8FA")
icon("programming/flowchart/document.png", 165, 77, ICON, "Excel reports", "prospect parcels · KPIs\ndata model · insights")
icon("aws/general/users.png", 165, 61, ICON, "Owner groups", "decision maker\nper family / entity")
icon("programming/flowchart/display.png", 165, 37, ICON, "Web map", "planned")
icon("aws/general/toolkit.png", 165, 22, ICON, "CRM sync", "planned")
ax.add_patch(FancyBboxPatch((154, 11.5), 22, 33.5, boxstyle="round,pad=0,rounding_size=1",
                            lw=1.2, ec=GREY, fc="none", ls=(0, (3, 3))))

arrow((137, 66), (155, 77), "report scripts", color=INK, tpos=0.5, toff=(-2, 1))
arrow((137, 58), (155, 61), "match.py", color=INK, tpos=0.5, toff=(0, 0.6))
arrow((137, 48), (155, 37), color=GREY, dashed=True)

# legend
ax.text(2, 3.2, "Solid arrow = in use     Dashed = credentials / planned     "
        "Database is reachable only through the Session Manager tunnel.",
        fontsize=8.8, color=GREY)

ax.set_xlim(0, 180)
ax.set_ylim(0, 100)
fig.savefig(OUT, bbox_inches="tight", facecolor="white")
print("wrote", OUT)
