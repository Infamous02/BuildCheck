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

The current rows are **placeholder sample data** (`brand = Sample`, `source_url = SAMPLE`), and the
`price_usd` values on them are **sample prices**, not real retail prices. They exist so the engine,
the web app and the tests have something to run against. Replace them with verified manufacturer
data and put the real `source_url` on each row. One cooler is left unpriced on purpose so the quote's
"price needed" handling can be seen.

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

Seed builds: 1 = PASS, 2 and 3 = FAIL, 4 = WARN. Demo builds (from `py -m db.demo_seed`): PASS,
off-QVL RAM (WARN), wrong socket (FAIL), GPU too long for the case (FAIL), CPU needs a newer BIOS (WARN).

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
   (R11 FAIL), CPU needs a newer BIOS (R03 WARN), each with a specific reason.
5. **Fix, save, quote.** Change parts until the build passes, enter a name, **Save build**, then
   **View quote** and print (Save as PDF) the customer quote and technician sheet.
6. **Evaluation.** Open the latest `eval/results/eval_<timestamp>.md` for regex vs LLM accuracy on the
   harder manuals and the list of where extraction failed.
