# Project diagrams

Pictures of how the platform is built and how each script works. Mermaid diagrams render
directly on GitHub; the architecture picture is a PNG drawn by [architecture.py](architecture.py).

| Diagram | What it shows | Best for |
|---|---|---|
| [Architecture](#architecture) | AWS setup, how the analyst reaches the database, inputs and outputs | everyone |
| [Sequence diagrams](sequence-diagrams.md) | Step-by-step calls and return values of each script | developers |
| [Feature diagrams](feature-diagrams.md) | Data layers, owner matching, prospect tiers, the data model | client · developers |

## Architecture

![Architecture](architecture.png)

**In short**
- The database (PostgreSQL + PostGIS on Amazon RDS) sits in **private subnets** and is not reachable from the internet.
- The analyst connects through a **Session Manager port-forward tunnel** via a small EC2 admin host. No SSH keys and no open inbound ports.
- Passwords live in **Secrets Manager** (one secret per database role). Storage is encrypted with a **KMS** key.
- The whole stack (VPC, subnets, EC2, RDS, KMS, security groups) is one **CloudFormation** template: [infra/foundation.yaml](../../infra/foundation.yaml).
- Python scripts load county files and prospect maps, build clean tables, group owners and produce Excel reports.

### End-to-end flow (one picture)

```mermaid
flowchart LR
    subgraph SRC[Source files]
        A1[County tax rolls]
        A2[County parcel exports]
        A3[State parcel layer]
        A4[Prospect shapefiles]
    end
    subgraph DB[PostgreSQL + PostGIS]
        R[(raw<br/>files as received)]
        S[(staging<br/>parsed + typed)]
        C[(core<br/>parcels · owners)]
        M[(match<br/>owner links)]
        G[(gis<br/>prospect areas)]
    end
    subgraph OUT[Outputs]
        X1[Prospect parcel report]
        X2[Owner groups +<br/>decision maker]
        X3[KPI / data-model Excel]
        X4[Web map · CRM<br/>planned]
    end
    A1 & A2 & A3 -->|load_files.py| R --> S -->|build_core.py| C -->|match.py| M --> X2
    A4 -->|load_prospects.py| G
    C & G -->|build_prospect_report.py| X1
    C --> X3
    C -.-> X4
```

## Re-drawing the architecture PNG

```bash
uv run --no-project --python 3.12 --with diagrams --with matplotlib python docs/diagrams/architecture.py
```

The icons are the official AWS / tool icons that ship with the `diagrams` package. Graphviz is not needed.
