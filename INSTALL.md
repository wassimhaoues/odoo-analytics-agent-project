# Installation and execution guide

**Project:** CommercePulse (Vela Tech): an Odoo 20 online store, a Big Data pipeline
(Kafka, Spark, HDFS) and an AI agent.

Everything runs in Docker. There is no need to install Odoo, Kafka, Spark or Hadoop by hand.

| Step | What you do |
|---|---|
| [1](#1-requirements) | Check the requirements |
| [2](#2-install-the-store) | Install the store (Odoo) |
| [3](#3-connect-the-store-to-the-pipeline) | Connect the store to the pipeline |
| [4](#4-start-the-pipeline) | Start the pipeline (Kafka, Spark, HDFS) |
| [5](#5-check-that-it-works) | Check that it works |
| [6](#6-run-the-demo) | Run the demo |
| [7](#7-the-ai-agent) | Use the AI agent |
| [8](#8-stop-and-start-again) | Stop and start again |
| [9](#9-configuration-files) | Configuration files |
| [10](#10-run-the-tests) | Run the tests |
| [11](#11-problems-and-solutions) | Problems and solutions |

## 1. Requirements

| Need | Value |
|---|---|
| System | Linux. Developed and tested on Ubuntu 24.04. Not tested on Windows or macOS |
| Software | Docker with Docker Compose, `git`, `curl`, `openssl` |
| Memory | 16 GB recommended. The full project uses about 3.5 GB |
| Disk | About 20 GB free. The Docker images take about 11 GB |
| Free ports | 8069, 8090, 8080, 4040, 9870, 3000 |
| Internet | Needed for the first installation, to download the images |

Check the software. Each command must print a version, or an empty list for the last one:

```bash
docker --version
docker compose version
git --version
docker ps
```

`docker ps` must work **without** `sudo`.

## 2. Install the store

```bash
git clone https://github.com/wassimhaoues/odoo-analytics-agent-project.git
cd odoo-analytics-agent-project
./scripts/setup.sh
```

The script does all the work:

1. creates the two local settings files, `.env` and `config/odoo.conf`, with random passwords;
2. builds Odoo and starts its PostgreSQL database;
3. creates the `CommercePulse` database;
4. installs the applications, our 5 modules and the catalogue (131 products);
5. starts the store.

It takes several minutes. It prints the *database-manager master password* once; it is also
kept in `config/odoo.conf`.

**Result:**

| Page | Address |
|---|---|
| Shop | http://localhost:8069/shop |
| Back office | http://localhost:8069/odoo (login `admin`, password `admin`) |

Change this password if the computer is shared: *Settings ▸ Users*.

All the next commands are run from the `odoo-analytics-agent-project` folder.

## 3. Connect the store to the pipeline

By default, the store keeps its events to itself. This makes it send them to Kafka:

```bash
sed -i 's/^VELA_DELIVERY_MODE=.*/VELA_DELIVERY_MODE=bridge/' .env
docker compose up -d odoo
```

## 4. Start the pipeline

```bash
./scripts/pipeline.sh up full grafana
```

The first time, this downloads and builds the images, so it takes longer. The script creates
`pipeline/.env` with random passwords, creates the Kafka topic, and waits until the services
are ready. It ends with `Ready.` and the list of addresses.

On a computer with less memory, use a smaller version:

| Command | What it starts |
|---|---|
| `./scripts/pipeline.sh up core` | Kafka and the gateway |
| `./scripts/pipeline.sh up stream` | + Spark and the results database, without HDFS |
| `./scripts/pipeline.sh up full` | + HDFS |
| add `grafana` after `stream` or `full` | + the Grafana dashboard |

## 5. Check that it works

```bash
./scripts/pipeline.sh status
```

The line `gateway health` must contain `"kafka":"up"` and `"analytics_db":"up"`. Just after the
start, wait one minute and try again.

| Page | Address | What you see |
|---|---|---|
| Results viewer | http://localhost:8090 | The numbers of the last hour and the alerts |
| Spark job | http://localhost:4040 | The streaming job, running |
| Spark master | http://localhost:8080 | The Spark worker |
| HDFS | http://localhost:9870 | The files: *Utilities ▸ Browse the file system*, folder `/vela` |
| Grafana | http://localhost:3000 | The dashboard *Vela pipeline* |

For Grafana, the login is `admin`. This command shows its password:

```bash
grep GRAFANA_ADMIN_PASSWORD pipeline/.env
```

Kafka has no web page. See its events in the terminal (step 6).

## 6. Run the demo

Use two terminals, both in the project folder.

**Terminal 1: see the events arrive in Kafka**

```bash
./scripts/pipeline.sh watch
```

**Terminal 2: send simulated visitors**

```bash
./scripts/pipeline.sh demo
```

Each visitor makes random actions: look at a product, search, add to the cart, order. The
command first sends one hour of normal history, then the visitors arrive one by one.

| Key in terminal 2 | Effect |
|---|---|
| `f` | Half of the orders fail. Press again to stop the failures |
| `q` | Stop the visitors |

**What to look at:**

1. Let the visitors run for a few minutes. The numbers rise in the viewer (http://localhost:8090).
2. Press `f`. After 1 to 2 minutes, an alert *checkout_error_spike* appears.
3. In Odoo, open *CommercePulse ▸ Overview* and choose **Demo**. The numbers and the alert are there too.

Simulated visitors are always marked **Demo**. They never mix with the **Real** data.

**With a real visit:** open the shop, accept the cookies, and look at some products. The events
appear in terminal 1 after about one minute, and in Odoo under **Real**.

**The daily job:** Spark runs it automatically after the end of each day. To run it now for today:

```bash
./scripts/pipeline.sh batch $(date -u +%F)
./scripts/pipeline.sh sql -c 'table v_daily_funnel'
```

## 7. The AI agent

In Odoo, open *CommercePulse ▸ AI Analyst ▸ Ask a question*. Choose **Real** or **Demo** data,
then write a question, for example *"Are there any alerts?"*

After the installation the agent is in **mock** mode: the answers are scripted, with no Internet
and no key. To use the real AI, an OpenAI key is needed, and **each question costs money**.

1. Open `.env` in a text editor and change these two lines:

   ```
   VELA_AI_PROVIDER=openai
   VELA_AI_API_KEY=<your key>
   ```

2. Restart Odoo:

   ```bash
   docker compose up -d odoo
   ```

The **Talk** button then appears, to speak with the agent. The browser asks to use the microphone.

Example questions:

- *What are the most viewed products today?*
- *Which products are the least viewed?*
- *Why are orders failing? Propose an action.*

The agent can only **propose** an action. A manager approves it in *AI Analyst ▸ Approval Queue*.

## 8. Stop and start again

```bash
# Stop (all the data is kept)
./scripts/pipeline.sh down
docker compose stop

# Start again
docker compose up -d
./scripts/pipeline.sh up full grafana
```

Never use `docker compose down -v`: it deletes the databases.

## 9. Configuration files

The files with passwords (`.env`, `pipeline/.env`, `config/odoo.conf`) are **not** in git. The
scripts create them from the `.example` files.

| File | Role |
|---|---|
| `docker-compose.yml` | Odoo and its PostgreSQL database |
| `.env.example` → `.env` | Database password, link with the pipeline, AI settings |
| `config/odoo.conf.example` → `config/odoo.conf` | Odoo settings |
| `docker/odoo/Dockerfile`, `docker/odoo/requirements.txt` | The Odoo image |
| `pipeline/docker-compose.yml` | Kafka, gateway, Spark, HDFS, results database, Grafana: versions, memory, ports |
| `pipeline/.env.example` → `pipeline/.env` | Passwords of the pipeline |
| `pipeline/spark/Dockerfile` | The Spark image, with the Kafka connector |
| `pipeline/hdfs/Dockerfile` | The Hadoop image |
| `pipeline/gateway/Dockerfile`, `pipeline/gateway/requirements.txt` | The gateway image |
| `pipeline/generator/Dockerfile` | The image of the simulated visitors |
| `pipeline/sql/*.sql` | Tables, views and roles of the results database |
| `pipeline/grafana/provisioning/`, `pipeline/grafana/dashboards/vela.json` | Grafana data source and dashboard |

**Main settings in `.env`:**

| Setting | Default | Meaning |
|---|---|---|
| `VELA_DELIVERY_MODE` | `local` | `local`: events stay in Odoo. `bridge`: events go to Kafka |
| `VELA_BRIDGE_URL` | `http://gateway:8000` | Address of the gateway inside Docker |
| `VELA_AI_PROVIDER` | `mock` | `mock`: scripted answers. `openai`: real AI |
| `VELA_AI_API_KEY` | empty | The OpenAI key |

After a change in `.env`, run `docker compose up -d odoo`.

## 10. Run the tests

**Pipeline** (needs Python 3.12 or newer, with `venv`):

```bash
python3 -m venv pipeline/.venv
pipeline/.venv/bin/pip install -r pipeline/requirements-dev.txt
pipeline/.venv/bin/pytest -q pipeline/tests
```

**Spark**, inside its own image:

```bash
docker build -q --target test -f pipeline/spark/Dockerfile -t vela-pipeline/spark:test pipeline
docker run --rm -v "$PWD:/repo:ro" -w /repo/pipeline vela-pipeline/spark:test \
  python3 -m pytest -q -p no:cacheprovider tests/test_stream.py tests/test_windows.py \
  tests/test_schema.py tests/test_rules.py tests/test_daily.py
```

**Odoo modules**, on a separate test database:

```bash
./scripts/setup.sh vela_test
docker compose run --rm --no-deps -e VELA_AI_PROVIDER=mock -e VELA_DELIVERY_MODE=local odoo \
  odoo -d vela_test --db-filter='^vela_test$' -u vela_analytics \
  --test-tags=/vela_analytics,/vela_ai_agent --stop-after-init --no-http
```

## 11. Problems and solutions

| Problem | Solution |
|---|---|
| `permission denied` with Docker | Add your user to the `docker` group: `sudo usermod -aG docker $USER`, then log out and log in |
| `port is already allocated` | Another program uses one of the ports of step 1. Stop it, then run the command again |
| `network vela_net missing` | Start Odoo first: `docker compose up -d` |
| `digest mismatch` when Spark is built | A download was incomplete or refused. Run the same command again |
| A container stops, or the computer is very slow | Not enough memory. Use `./scripts/pipeline.sh up stream` |
| No events from the shop in Kafka | Check step 3, and accept the cookies in the shop |
| The agent finds no data | Check the **Real / Demo** choice. Simulated visitors are in **Demo** |
| Other problem in Odoo | `docker compose logs --tail=100 odoo` |
| Other problem in the pipeline | `./scripts/pipeline.sh logs stream` (or `gateway`, `kafka`, `namenode`) |

To delete all the **pipeline** data and start again from zero: `./scripts/pipeline.sh reset`
(it asks for a confirmation). The store is not changed.

More technical details: [README.md](README.md) and [pipeline/README.md](pipeline/README.md).
