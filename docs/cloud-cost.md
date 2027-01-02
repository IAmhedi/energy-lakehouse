# What would this cost in the cloud?

**About €25 a month, if it is built to match its size.** The same work on the platform a large company might choose costs about fifty times more.

| Setup | Per month | Per year | Per month with 100 times more data |
|---|---|---|---|
| Lean | €25 | €303 | €93 |
| Same as today | €67 | €805 | €126 |
| Big-company style | €1,230 | €14,762 | €1,273 |

This is an estimate. Nothing was created in Azure. It uses run times measured on my own computer and Azure's public prices of 2027-01-01 for Frankfurt, without tax.

## What the project needs

| | Measured |
|---|---|
| Data files | 60 MB, plus 31 MB in PostgreSQL |
| Silver | 74 seconds |
| Gold | 71 seconds |
| Forecast | 144 seconds |
| Most memory used by one step | 1.8 GB |
| Airflow | 1.4 GB, all day |

The steps were measured in containers limited to 2 CPUs and 4 GB, a size Azure offers. A cloud CPU may be slower or faster.

**The real work takes under five minutes a day.** Half of that is Chronos, the largest forecast model. So the question is not how fast the computers are, but what has to stay on for the rest of the day.

## The three setups

### Lean: my choice

Each step starts, runs and stops (Azure Container Apps jobs). The web page also stops when nobody is looking. Only the small database is always on.

| Lean | € per month | Share |
|---|---|---|
| Database, always on | 17.75 | 70% |
| Storage for the Docker images | 4.76 | 19% |
| Computing, only while something runs | 2.25 | 9% |
| Data files | 0.50 | 2% |
| **Total** | **25.26** | |

- **The database is the largest cost,** because it is on all day to answer a few questions. If Power BI and the web page read the data files directly, it could go.
- **Computing is 44% of what Azure gives away each month,** so on an otherwise unused subscription it would cost nothing. The table leaves that out, because a client may already use the free amount elsewhere.
- **What it gives up:** Airflow. Azure's timer can start and repeat a job, but it does not know that Gold must wait for Silver. One job running the steps in order would solve that.

### Same as today: the easiest move

One server runs the same Docker setup, Airflow included. It has 2 CPUs and 8 GB; everything together needs about 3.5 GB.

| Same as today | € per month | Share |
|---|---|---|
| Server, always on | 59.19 | 88% |
| Disk, 64 GB | 4.50 | 7% |
| Internet address | 3.43 | 5% |
| **Total** | **67.12** | |

- **You pay for 24 hours and use a few minutes.**
- **Somebody has to look after it:** updates, backups and security are your job, not Azure's.
- **Committing to one year** lowers the server from €59 to €35 a month. The lean setup is still cheaper.

### Big-company style: managed Spark and Airflow

Microsoft Fabric runs both. Its managed Airflow needs at least size F8, and Airflow keeps it on all day.

| Big-company style | € per month | Share |
|---|---|---|
| Microsoft Fabric F8, always on | 1,205.66 | 98% |
| Database for the web page | 17.75 | 1% |
| Storage for the web page's image | 4.76 | 0% |
| Computing for the web page | 1.54 | 0% |
| Data files | 0.50 | 0% |
| **Total** | **1,230.20** | |

- **It is the wrong size for this project,** not a bad product. It makes sense when many teams and pipelines share it.
- **Committing to one year** lowers Fabric from €1,206 to €717 a month.

## What if there were 100 times more data?

That would be about 6 GB.

| Lean, with 100 times more data | € per month |
|---|---|
| Database, always on | 58.64 |
| Storage for the Docker images | 4.76 |
| Computing, only while something runs | 26.84 |
| Data files | 2.32 |

- **The lean setup grows with the work.** The sums assume that every step takes 100 times longer, which is the worst case: much of today's time is Spark starting up.
- **The server needs to be twice the size,** and Fabric costs almost the same. That is the trade: lean is cheapest when small, and a large fixed platform gets better value as it fills up.
- **Time becomes the problem before money does.** In that worst case, Silver and Gold take 4 hours. Starting at 08:00, the forecast would miss the noon auction. That is the moment to let Spark use several machines, which is what it is made for.

## Is Spark a waste here?

For 60 MB, yes: a lighter tool would do. But in the lean setup, Silver and Gold cost about €0.35 a month, so replacing Spark would save cents. The expensive choice is not Spark. It is a platform that is always on.

## How I keep the cost low

1. **Turn off what is idle.** It is the largest saving here.
2. **Choose the size by measuring.** With 4 CPUs, Silver and Gold took 101 seconds instead of 145, but used 39% more paid CPU time. Nobody is waiting, so the smaller size wins.
3. **Keep the data once.** Finished years are never downloaded again, and the raw files are compressed to under 4 MB.
4. **Set a budget alert** at €40 a month, so a mistake is noticed within days.
5. **Label everything** with project, owner and environment, so each cost has a name.
6. **Commit for a year only when the size is proven.** The discount is about 40%, but you pay even if you stop.

## What is not included

- **Tax,** and discounts a client may have.
- **People's time,** which costs more than the lean setup. Files would need to move to cloud storage, and for Fabric the steps would need to be rewritten.
- **Power BI licences** for sharing the dashboard.
- **The weather service.** Its free plan is for non-commercial use only, so a business needs a paid plan.
- **Logs and data leaving Azure,** which should stay small here.

## Check it yourself

See the sums:

```powershell
python -m src.cost.estimate
```

Get today's prices first. No account is needed:

```powershell
python -m src.cost.estimate --refresh
```

After that, the tables in this note need updating too; a test fails until they match.

**Assumed, on the high side:** 30 seconds to start each step, 5 minutes of downloads a day, the web page open for one hour a day, 1 GB of files, and 7,000 file operations a day.

**Prices used,** converted at Azure's own rate of €1 = $1.0656. They are in dollars because in euros the list rounds the price of a second down to zero.

| Price | US dollars | Unit | Azure's name for it |
|---|---|---|---|
| cpu | 0.000024 | 1 Second | Azure Container Apps, Standard, Standard vCPU Active Usage |
| memory | 0.000003 | 1 GiB Second | Azure Container Apps, Standard, Standard Memory Active Usage |
| database | 0.0199 | 1 Hour | Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute, B1MS, B1MS |
| bigger database | 0.0796 | 1 Hour | Azure Database for PostgreSQL Flexible Server Burstable BS Series Compute, B2S, B2S |
| database disk | 0.137 | 1 GB/Month | Azure Database for PostgreSQL Flex Server Storage, Storage, Storage Data Stored |
| files | 0.0196 | 1 GB/Month | General Block Blob v2 Hierarchical Namespace, Hot LRS, Hot LRS Data Stored |
| file writes | 0.0702 | 10K | General Block Blob v2 Hierarchical Namespace, Hot LRS, Hot LRS Write Operations |
| file reads | 0.0056 | 10K | General Block Blob v2 Hierarchical Namespace, Hot LRS, Hot LRS Read Operations |
| images | 0.1666 | 1/Day | Container Registry, Basic, Basic Registry Unit |
| server | 0.0864 | 1 Hour | Virtual Machines Basv2 Series, B2as v2, B2as v2 |
| server disk | 4.8 | 1/Month | Standard SSD Managed Disks, E6 LRS, E6 LRS Disk |
| address | 0.005 | 1 Hour | IP Addresses, Standard, Standard IPv4 Static Public IP |
| fabric | 0.22 | 1 Hour | Fabric Capacity, Apache Airflow job Capacity Usage, Apache Airflow job Capacity Usage CU |

Sources: [Azure's public price list](https://learn.microsoft.com/en-us/rest/api/cost-management/retail-prices/azure-retail-prices), [how Container Apps are billed](https://learn.microsoft.com/en-us/azure/container-apps/billing), [sizes for Airflow in Fabric](https://learn.microsoft.com/en-us/fabric/data-factory/apache-airflow-compute).
