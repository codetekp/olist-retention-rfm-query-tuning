# E-Commerce Retention, RFM & Query-Tuning Engine
# Windows without make: use `python run_all.py` (same pipeline).

PYTHON ?= python

.PHONY: all up down reset install synthetic etl analytics benchmark test dashboard

all:            ## full pipeline: docker -> ETL -> analytics -> benchmark -> tests
	$(PYTHON) run_all.py

install:        ## install Python dependencies
	$(PYTHON) -m pip install -r requirements.txt

up:             ## start PostgreSQL 18 and wait for the healthcheck
	docker compose up -d --wait

down:           ## stop the database (data volume is kept)
	docker compose down

reset:          ## stop the database AND delete its data volume
	docker compose down -v

synthetic: up   ## generate 100K synthetic orders with dirty-data traps and load them
	$(PYTHON) -m etl.load_data --synthetic

etl: up         ## load the real Kaggle CSVs from data/raw/
	$(PYTHON) -m etl.load_data

analytics:      ## print RFM / cohort / growth / SLA reports and save CSVs
	$(PYTHON) -m olist.analytics

benchmark:      ## EXPLAIN ANALYZE before/after indexes
	$(PYTHON) sql/05_indexing_benchmark.py

test:           ## pytest suite
	$(PYTHON) -m pytest -q

dashboard:      ## Streamlit dashboard
	$(PYTHON) -m streamlit run app.py
