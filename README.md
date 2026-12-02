# BuildCheck

PC build configurator with a rules-driven hardware compatibility engine (CIT 347 capstone,
for Twin Creek Digital's custom PC build service). Every compatibility verdict traces back to
the manufacturer document it came from.

| Folder | What it is |
|---|---|
| `ingest/` | Extraction: manufacturer PDF → parsed JSON (`data/parsed/`) → staged JSON (`data/staged/`) |
| `db/` | Postgres schema, migrations, seed CSVs, loaders, review queue, demo builds |
| `engine/` | Rules engine (17 rules), technician checklist, quote, source citations, CLI |
| `web/` | Local web app (FastAPI + Jinja2 + HTMX): builder, saved builds, quotes, review queue |
| `eval/` | Extraction accuracy evaluation against hand-labeled ground truth |
| `engine/buildcheck.py` + `parts.json` | Module 2 prototype (JSON-based, kept for reference, data unverified) |

## Setup

1. Install PostgreSQL and create two databases, one real and one throwaway for tests:
   ```
   createdb buildcheck
   createdb buildcheck_test
   ```
2. Install Python packages:
   ```
   py -m pip install -r requirements.txt
   ```
   If importing psycopg fails with *"An Application Control policy has blocked this file"*,
   that's Windows Smart App Control checking the new DLL. It cleared on its own here. If it
   persists, install plain `psycopg` and add PostgreSQL's `bin` folder (which has `libpq.dll`) to `PATH`.
3. Create a `.env` file in the repo root. It's git-ignored. Percent-encode special characters
   in the password (`!` → `%21`, `@` → `%40`).
   ```
   DATABASE_URL=postgresql://postgres:yourpassword@localhost:5432/buildcheck
   TEST_DATABASE_URL=postgresql://postgres:yourpassword@localhost:5432/buildcheck_test
   ```
4. Build the database. Pick one:
   - **Fresh database** (this **drops and recreates every table**):
     ```
     py -m db.load_seed
     py -m db.demo_seed
     ```
     `schema.sql` already includes every migration, so nothing else is needed.
   - **Existing database from before Module 6** (keeps your data):
     ```
     py -m db.migrate
     py -m db.demo_seed
     ```
     `py -m db.migrate --status` shows which migrations are applied. Migrations live in
     `db/migrations/` and are recorded in the `schema_migrations` table.
5. Set the real business values. `labor_fee_usd` (150.00) and `tax_rate` (0.0725) are **placeholders**:
   ```sql
   UPDATE settings SET value = '175.00' WHERE key = 'labor_fee_usd';
   UPDATE settings SET value = '0.0825' WHERE key = 'tax_rate';
   ```
   The other settings are `business_name`, `business_email` and `quote_valid_days`.

### Seed data

`db/seed/*.csv` holds one CSV per table. Column names match `db/schema.sql`, and array columns use
Postgres syntax, e.g. `"{ATX,mATX,ITX}"`. Header-only templates are in `db/seed/templates/`.

The catalog is **real retail products**: 11 CPUs (Intel Core Ultra 200S, Ryzen 9000/7000/5000), 10 boards,
6 RAM kits, 5 GPUs, 4 cases, 4 PSUs and 5 coolers, plus 47 CPU-support rows, 24 QVL rows and the 7 demo builds.
Where each value came from:

- **Motherboards**: 8 of the 10 are boards with a manual in `data/raw/`. Their specs come from the hand-labeled
  `eval/ground_truth/` files, and the `evidence` column carries the page and quote, so the builder's Source
  column cites e.g. `gig_z890.pdf p.7`. The ASUS ROG STRIX B650E-I and MSI MAG B550 TOMAHAWK come from the
  manufacturer spec pages in `source_url`. The MSI X870E GAMING PLUS WIFI is left out of the seed on purpose:
  it's the board the extract → review → approve demo loads.
- **Other parts**: specs from the manufacturer product pages in `source_url`. Clearances that depend on
  configuration (e.g. the Fractal North's GPU limit drops to 300 mm with a 360 mm front radiator) are in
  `extraction_notes`.
- **`shipped_bios` is blank on every board**, since it varies by production batch. When a board launched
  before a CPU, the support row's `min_bios` holds the AGESA version that CPU needs (e.g. Ryzen 9000 on a
  2022 B650 board needs `AGESA 1.2.0.0`), so R03 warns the technician to check the BIOS.
- **QVL rows** pair each board with popular kits for its platform. They weren't checked line by line
  against each board's current QVL PDF. Spot-check them before relying on R08.
- **Prices are approximate US street prices** (MSRP for the NVIDIA Founders Editions). Confirm with the
  supplier before quoting. The Noctua NH-L9a-AM5 is left unpriced on purpose so the quote's "price needed"
  handling can be seen.
- One CPU (Ryzen 5 9600) and its support rows load as `needs_review`, so the review queue has a
  hand-entered example next to the extracted board.

The loaders normalize values: sockets become `LGA1851`/`AM5` (no spaces, no "Socket" prefix; the
extractor and the rules use the same format), memory type becomes `DDR4`/`DDR5`, speeds become integer
MT/s (`DDR5-6400`, `6400MHz` and `6400 MT/s` all load as `6400`) and form factors become
`ATX`/`mATX`/`ITX`/`E-ATX`.

## Start the web app

```
py -m uvicorn web.app:app --reload
```

Open http://127.0.0.1:8000.

- **Builder** (`/`): pick parts and every rule re-runs as you go. Results are sorted FAIL, WARN, PASS,
  SKIP, and the **Source** column cites the document and page for any value read from a manual.
  Local PDFs in `data/raw/` open at the cited page. Incompatible parts aren't filtered out on purpose.
- **Saved Builds** (`/builds`): status and totals are recomputed from current approved data each time.
- **Quote** (*View quote* in the builder, or `/builds/{id}/quote`): the customer quote, then the
  technician build sheet on a second page. Use the browser's Print → Save as PDF.
- **Review (N)** (`/review`): extracted records waiting for a human.

## Run extraction and load the results

```
py -m ingest.parse data/raw/X870E.pdf --out data/parsed/msi_board.json   # PDF -> page text + tables
py -m ingest.extract data/parsed/msi_board.json                          # -> data/staged/msi_board.json
py -m db.load_extracted data/staged/msi_board.json                       # -> motherboards, needs_review
```

`ingest.extract` modes: `--mode hybrid` (default: regex, then the LLM fills gaps), `deterministic`,
`llm`, `compare`. The LLM is LM Studio by default (start its local server first; see `ingest/llm.py`).

When the LLM runs it also returns **notes** for conditional or ambiguous specs ("M.2_2 disables SATA 5/6",
"requires BIOS F5 or later"). Each note has a page and evidence quote and goes through the same
evidence check as the fields. In hybrid mode the LLM only runs when a field is missing, so add
`--notes` to ask for notes anyway.

The loader stores those notes, low-confidence fields (below 0.8) and extractor problems in
`extraction_notes`, plus each field's page, evidence and confidence in `evidence`. Extracted records
always come in as `needs_review`, and checks only use `approved` rows.

## Review extracted records

In the web app, open **Review (N)**. Records with notes have a ⚑ flag.

1. Open a record. The notes box at the top lists what to check first.
2. Compare each value with the page number and evidence quote next to it (the page link opens the PDF).
3. Fill in what the extractor doesn't read (`shipped_bios`, `bios_flashback`, `price_usd`) and fix any wrong value.
   Values are normalized on save, and invalid ones are shown inline.
4. For a motherboard, add its CPU support rows at the bottom so rules R02/R03 can check it.
5. **Approve** (save and approve), **Save edits** (stays in the queue) or **Reject**.

The CLI does the same approve/reject with the same code:

```
py -m engine.cli list motherboards
py -m engine.cli review --table motherboards --id 6 --approve    # or --reject, --needs-review
```

## Check a build from the command line

```
py -m engine.cli check --build 1
py -m engine.cli check --cpu 1 --board 1 --kit 1 --kit-qty 1 --gpu 1 --case 1 --psu 2 --cooler 1
```

`--gpu` and `--cooler` are optional. The command exits with code 1 when the overall status is FAIL.

Seed builds (the same 7 demo builds `py -m db.demo_seed` checks): 1 and 6 = PASS (Intel and AMD gaming
builds), 2 = WARN (RAM not on the QVL), 3 = FAIL (AM5 CPU on an LGA1851 board), 4 = FAIL (RTX 5090 Astral
too long for the Fractal North), 5 = WARN (Ryzen 9000 on a 2022 B650 board needs a BIOS update),
7 = FAIL (NH-D15 G2 too tall for the NR200P V2).

## Run the extraction evaluation

1. Label the manuals. `eval/manuals.csv` lists every PDF in `data/raw/`. For each one, fill in
   `eval/ground_truth/<manual_id>.csv` by hand from the PDF (`_TEMPLATE.csv` shows the format) and add
   `difficulty_notes` in `manuals.csv`.
   - Leave `expected_value` blank when the manual doesn't state the field. A value extracted for a
     blank field counts as `extra`, a possible hallucination.
   - For more than one acceptable answer, such as a multi-SKU manual, separate them with `|`.
   - A manual whose ground truth file is completely blank is skipped and listed as "not labeled".
2. Run it (start LM Studio first for the LLM method):
   ```
   py -m eval.run_eval                          # every labeled manual, regex and llm
   py -m eval.run_eval --method regex           # no LLM needed
   py -m eval.run_eval --manual msi_x870e_gaming_plus_wifi
   ```
3. Read `eval/results/eval_<timestamp>.md`. It has a per-manual table comparing regex and LLM, overall
   accuracy, accuracy by field, the hallucination (`extra`) count and every wrong, missing or extra
   field with its evidence quote. The matching `.csv` has one row per manual × method × field. If a
   manual fails entirely (or LM Studio isn't running), the error is recorded and the run continues.

## Tests

```
py -m pytest -v
```

Rules, quote, citation, extraction and eval tests use in-memory fixtures and fakes (no database, no LLM).
Database and web tests run when `TEST_DATABASE_URL` is set (in the environment or `.env`) and are
skipped otherwise. Point it at a **throwaway** database, never `buildcheck`, because those tests drop
and reload every table.

## Demo flow

1. **Extract and load.** Start LM Studio, run `py -m ingest.extract data/parsed/msi_board.json --notes`, then
   `py -m db.load_extracted data/staged/msi_board.json`. The board shows up under **Review (N)** with a ⚑,
   and its notes (CUDIMM bypass mode only, PCIe/M.2 speeds that depend on the CPU series) are highlighted.
2. **Review.** Open it. The notes box says the max memory speed wasn't found (the MSI manual doesn't
   state one). Check socket/chipset/slots against page 17 using the evidence quotes, fill in
   `shipped_bios` and `bios_flashback`, add a supported AM5 CPU, then **Approve**.
3. **Builder.** Select the newly approved MSI board with an AM5 CPU. Checks update live, and the Source
   column cites `X870E.pdf p.17` / `p.20`.
4. **Catch problems.** Open the demo builds from **Saved Builds**: wrong socket (R01 FAIL), GPU too long
   (R11 FAIL), CPU needs a newer BIOS (R03 WARN), cooler too tall for the case (R14 FAIL), each with a
   specific reason.
5. **Fix, save, quote.** Change parts until the build passes, enter a name, **Save build**, then
   **View quote** and print (Save as PDF) the customer quote and technician sheet.
6. **Evaluation.** Open the latest `eval/results/eval_<timestamp>.md` for regex vs LLM accuracy on the
   harder manuals and the list of where extraction failed.
