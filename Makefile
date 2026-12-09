# Использование: make doctor | up | smoke | experiment | aa | analyze | verify | down
# Без Docker (отладка): MODE=native make experiment   (нужны node, go, taskset; make native-build)
MODE ?= docker
CONFIG ?= configs/experiment.yaml
SET ?=
PY = uv run --frozen python
SETARGS = $(foreach s,$(SET),--set $(s))

.PHONY: doctor up smoke experiment aa calibrate analyze analyze-aa verify reference ci down native-build pin

doctor:
	@echo "== проверка окружения =="; nproc; uname -a
	@if [ "$(MODE)" = docker ]; then docker --version && docker compose version; else node --version; go version; fi
	@uv --version
	@echo "Для конфигурации по умолчанию нужно >= 4 логических ядер (SUT 0-1, генератор 2-3)."

native-build:
	cd sut/ws-node && npm ci
	cd sut/socketio-node && npm ci
	cd sut/go && mkdir -p bin && go build -trimpath -o bin/server .

up:
	uv sync --frozen
ifeq ($(MODE),docker)
	docker compose build
	docker compose up -d prometheus cadvisor
else
	$(MAKE) native-build
endif

smoke:
	$(PY) runner/smoke.py --mode $(MODE) --config $(CONFIG)

experiment:
	$(PY) runner/run_experiment.py --mode $(MODE) --config $(CONFIG) --out results/raw $(SETARGS)

aa:
	$(PY) runner/run_experiment.py --mode $(MODE) --config configs/aa.yaml --out results/raw_aa $(SETARGS)
	$(PY) analysis/analyze.py --raw results/raw_aa --out results/processed_aa --aa

calibrate:
	$(PY) runner/run_experiment.py --mode $(MODE) --config configs/calibration.yaml --out results/raw_calibration $(SETARGS)
	$(PY) analysis/analyze.py --raw results/raw_calibration --out results/processed_calibration

analyze:
	$(PY) analysis/analyze.py --raw results/raw --out results/processed

verify:
	$(PY) runner/verify.py --result results/processed/summary.json --reference results/reference/summary.json $(VERIFYARGS)

reference:
	cp results/processed/summary.json results/reference/summary.json

# сокращённый прогон для CI
ci: up smoke
	$(PY) runner/run_experiment.py --mode $(MODE) --config configs/experiment.ci.yaml --out results/raw
	$(PY) analysis/analyze.py --raw results/raw --out results/processed

pin:
	@docker compose config --images | sort -u | while read i; do echo "$$i  $$(docker image inspect --format '{{index .RepoDigests 0}}' $$i 2>/dev/null)"; done

down:
ifeq ($(MODE),docker)
	docker compose down --remove-orphans
endif
