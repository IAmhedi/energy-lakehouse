"""Estimate what this project would cost per month on Azure. Nothing is created or bought.

python -m src.cost.estimate             the sums, with the prices saved in docs/cloud-prices.json
python -m src.cost.estimate --refresh   get today's prices first, from Azure's public price list
"""

import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

SAVED_PRICES = Path(__file__).resolve().parents[2] / "docs" / "cloud-prices.json"
API = "https://prices.azure.com/api/retail/prices"
REGION = "germanywestcentral"  # Frankfurt

# Name: service, product, size, meter, unit.
METERS = {
    "cpu": ("Azure Container Apps", "Azure Container Apps", "Standard", "Standard vCPU Active Usage", "1 Second"),
    "memory": ("Azure Container Apps", "Azure Container Apps", "Standard", "Standard Memory Active Usage",
               "1 GiB Second"),
    "database": ("Azure Database for PostgreSQL",
                 "Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute", "B1MS", "B1MS", "1 Hour"),
    "bigger database": ("Azure Database for PostgreSQL",
                        "Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute", "B2S", "B2S",
                        "1 Hour"),
    "database disk": ("Azure Database for PostgreSQL", "Azure Database for PostgreSQL Flex Server Storage", "Storage",
                      "Storage Data Stored", "1 GB/Month"),
    "files": ("Storage", "General Block Blob v2 Hierarchical Namespace", "Hot LRS", "Hot LRS Data Stored",
              "1 GB/Month"),
    "file writes": ("Storage", "General Block Blob v2 Hierarchical Namespace", "Hot LRS", "Hot LRS Write Operations",
                    "10K"),
    "file reads": ("Storage", "General Block Blob v2 Hierarchical Namespace", "Hot LRS", "Hot LRS Read Operations",
                   "10K"),
    "images": ("Container Registry", "Container Registry", "Basic", "Basic Registry Unit", "1/Day"),
    "server": ("Virtual Machines", "Virtual Machines Basv2 Series", "B2as v2", "B2as v2", "1 Hour"),
    "server disk": ("Storage", "Standard SSD Managed Disks", "E6 LRS", "E6 LRS Disk", "1/Month"),
    "address": ("Virtual Network", "IP Addresses", "Standard", "Standard IPv4 Static Public IP", "1 Hour"),
    "fabric": ("Microsoft Fabric", "Fabric Capacity", "Apache Airflow job Capacity Usage",
               "Apache Airflow job Capacity Usage CU", "1 Hour"),
}

HOURS, DAYS = 730, 365 / 12  # in an average month

# Measured on 1 and 2 January 2027 in containers limited to 2 CPUs and 4 GB: seconds per day.
SILVER, GOLD, FORECAST = 74, 71, 144
# Assumed, on the high side.
START = 30  # seconds to start each of those three steps
DOWNLOADS = 300  # seconds, with a quarter of a CPU and half a GB
PAGE = 3600  # seconds per day that someone has the web page open, with half a CPU and 1 GB
FILES_GB, WRITES, READS = 1, 2_000, 5_000  # stored in total, and operations per day
DATABASE_DISK_GB = 32  # the smallest Azure offers
FABRIC_UNITS = 8  # F8, the smallest that Microsoft recommends for its managed Airflow

FREE_CPU, FREE_MEMORY = 180_000, 360_000  # seconds and GB-seconds a month, per Azure subscription


def download_price(meter: tuple, currency: str) -> float:
    names = ("serviceName", "productName", "skuName", "meterName", "unitOfMeasure")
    wanted = {"armRegionName": REGION, "priceType": "Consumption", **dict(zip(names, meter))}
    query = {"currencyCode": currency, "$filter": " and ".join(f"{k} eq '{v}'" for k, v in wanted.items())}
    with urllib.request.urlopen(f"{API}?{urllib.parse.urlencode(query)}", timeout=60) as response:
        items = json.load(response)["Items"]
    # Large customers pay less per unit; we are in the first price band.
    found = {item["retailPrice"] for item in items if item["tierMinimumUnits"] == 0}
    if len(found) != 1:
        raise ValueError(f"expected one price for {meter}, found {sorted(found)}")
    return found.pop()


def refresh() -> dict:
    """Ask in dollars and convert: in euros, the list rounds prices per second down to zero."""
    dollars = {name: download_price(meter, "USD") for name, meter in METERS.items()}
    rate = download_price(METERS["bigger database"], "EUR") / dollars["bigger database"]
    return {
        "source": API,
        "region": REGION,
        "date": date.today().isoformat(),
        "euros_per_dollar": round(rate, 4),
        "dollars": {name: {"price": price, "per": METERS[name][4], "meter": ", ".join(METERS[name][1:4])}
                    for name, price in dollars.items()},
    }


def computing(growth: int = 1) -> tuple[float, float]:
    """CPU-seconds and GB-seconds a month when every step starts, runs and stops."""
    big_steps = (SILVER + GOLD) * growth + FORECAST + 3 * START
    cpu = big_steps * 2 + DOWNLOADS * 0.25 + PAGE * 0.5
    memory = big_steps * 4 + DOWNLOADS * 0.5 + PAGE * 1
    return cpu * DAYS, memory * DAYS


def setups(saved: dict, growth: int = 1) -> dict[str, dict[str, float]]:
    """Euros a month for each part of each setup. growth=100 means a hundred times more data."""
    price = {name: item["price"] * saved["euros_per_dollar"] for name, item in saved["dollars"].items()}
    cpu, memory = computing(growth)
    page_cpu, page_memory = PAGE * 0.5 * DAYS, PAGE * DAYS
    database = (price["database" if growth == 1 else "bigger database"] * HOURS
                + price["database disk"] * DATABASE_DISK_GB)
    files = (price["files"] * FILES_GB * growth
             + DAYS * (price["file writes"] * WRITES + price["file reads"] * READS) / 10_000)
    images = price["images"] * DAYS
    return {
        "Lean": {
            "Database, always on": database,
            "Storage for the Docker images": images,
            "Computing, only while something runs": price["cpu"] * cpu + price["memory"] * memory,
            "Data files": files,
        },
        "Same as today": {
            # A server of twice the size costs twice as much.
            "Server, always on": price["server"] * HOURS * (1 if growth == 1 else 2),
            "Disk, 64 GB": price["server disk"],
            "Internet address": price["address"] * HOURS,
        },
        "Big-company style": {
            "Microsoft Fabric F8, always on": price["fabric"] * FABRIC_UNITS * HOURS,
            "Database for the web page": database,
            "Storage for the web page's image": images,
            "Computing for the web page": price["cpu"] * page_cpu + price["memory"] * page_memory,
            "Data files": files,
        },
    }


def tables(saved: dict) -> str:
    """The note's tables, in Markdown."""
    now = setups(saved)
    grown = setups(saved, growth=100)
    lines = ["| Setup | Per month | Per year | Per month with 100 times more data |", "|---|---|---|---|"]
    for name, parts in now.items():
        total = sum(parts.values())
        lines.append(f"| {name} | €{total:,.0f} | €{total * 12:,.0f} | €{sum(grown[name].values()):,.0f} |")
    for name, parts in now.items():
        lines += ["", f"| {name} | € per month | Share |", "|---|---|---|"]
        total = sum(parts.values())
        lines += [f"| {part} | {cost:,.2f} | {cost / total:.0%} |" for part, cost in parts.items()]
        lines.append(f"| **Total** | **{total:,.2f}** | |")
    lines += ["", "| Lean, with 100 times more data | € per month |", "|---|---|"]
    lines += [f"| {part} | {cost:,.2f} |" for part, cost in grown["Lean"].items()]
    lines += ["", "| Price | US dollars | Unit | Azure's name for it |", "|---|---|---|---|"]
    lines += [f"| {name} | {item['price']:.6f}".rstrip("0").rstrip(".") + f" | {item['per']} | {item['meter']} |"
              for name, item in saved["dollars"].items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Estimate the monthly cost on Azure.")
    parser.add_argument("--refresh", action="store_true", help="get today's prices first")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.refresh:
        SAVED_PRICES.write_text(json.dumps(refresh(), indent=2) + "\n", encoding="utf-8", newline="\n")
    saved = json.loads(SAVED_PRICES.read_text(encoding="utf-8"))
    print(f"Azure prices of {saved['date']}, Frankfurt, without tax. €1 = ${1 / saved['euros_per_dollar']:.4f}\n")
    print(tables(saved))
    cpu, memory = computing()
    print(f"\nComputing in the lean setup: {cpu:,.0f} CPU-seconds and {memory:,.0f} GB-seconds a month"
          f" ({cpu / FREE_CPU:.0%} and {memory / FREE_MEMORY:.0%} of Azure's free amount)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
