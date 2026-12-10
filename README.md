# diplomacy-ws-stand — экспериментальный стенд (ПР3/ПР4)

Исследуется p95 сквозной задержки доставки сообщения в «переговорной комнате» на трёх серверах WebSocket:
Node.js + ws, Node.js + Socket.IO, Go + gorilla/websocket (комнаты на 50 и 200 участников).
Подробности: `docs/pr3-report.md` (проект, гипотезы), `docs/pr4-report.md` (реализация и результаты), `docs/protocol.md`.

## Требования
Linux (желательно), Docker Engine с Compose v2, [uv](https://docs.astral.sh/uv/), make, git; минимум 4 логических ядра и 8 ГБ RAM
(SUT на ядрах 0–1, генератор на 2–3; если ядер меньше, измените `resources` в `configs/experiment.yaml`).
На macOS и Windows Docker работает через виртуальную машину: сравнивайте только отношения, не абсолютные значения.

## Воспроизведение (Docker)
```bash
git clone https://github.com/st-st3pa/diplomacy-ws-stand.git diplomacy-ws-stand && cd diplomacy-ws-stand
git checkout v1.2          # тег релиза с результатами ПР4
make doctor                # проверка окружения
make up                    # сборка образов, запуск cAdvisor и Prometheus
make smoke                 # серверы отвечают
make aa                    # A/A-тест (10 прогонов, около 15 мин) -> results/processed_aa/aa.json
make experiment            # 60 прогонов, около 2–2,5 ч, сырые данные -> results/raw
make analyze               # runs.csv, summary.csv, pairwise.csv, графики -> results/processed
make verify                # сравнение с results/reference/summary.json (PASS/FAIL)
make down
```
Ожидаемый результат: `make verify` печатает PASS по каждому пункту. На железе того же класса добавьте
`VERIFYARGS=--same-hardware` (медианы в пределах ±15%); на другом железе проверяются отношения медиан (±30%) и выводы по гипотезам.

Сокращённая проверка (около 5 минут): `make experiment CONFIG=configs/experiment.ci.yaml`.

## Режим без Docker (отладка)
`MODE=native make up && MODE=native make experiment` — нужны node ≥ 22, go ≥ 1.23, `taskset`.
Процессы закрепляются за ядрами из `resources` (см. `--set resources.sut_cpuset=0`). Контейнерные результаты и нативные не смешивать.

## Параметры без правки кода
Все параметры — в `configs/*.yaml`; одиночные значения можно переопределять:
`make experiment SET="repetitions=3 load.duration_seconds=20"`.

## Что сохраняется
`results/raw/<прогон>.json` — манифест (git-коммит, признак незакоммиченных правок, хэш конфига, параметры, сид, время,
железо, версии и digest образов/хэши lock-файлов, оценка CPU и RSS SUT); `<прогон>_gen.json` — итоги генератора
(p50/p95/p99, доля доставленных, CPU генератора, опоздания); `<прогон>_latency.npy` — задержки всех доставок окна измерения (мс).
`results/raw/plan.json` — порядок прогонов.

## Структура
`sut/` серверы · `load/` генератор · `runner/` оркестрация, smoke, verify · `analysis/` статистика и графики ·
`configs/` параметры · `monitoring/` Prometheus · `results/` данные · `docs/` отчёты и протокол.

## Фиксация окружения
Код — git-тег; Python — `uv.lock` (образ генератора ставится по `load/requirements.lock.txt` с хэшами);
Node — `package-lock.json` и `npm ci`; Go — `go.sum`; образы — точные теги в `docker-compose.yml`,
`make pin` печатает digest. Сиды: `seed` из конфига (порядок прогонов, отправители, bootstrap).

## Сырые данные основного эксперимента
Архив (60 прогонов: задержки всех доставок и манифесты) опубликован в релизе v1.1:
https://github.com/st-st3pa/diplomacy-ws-stand/releases/download/v1.1/diplomacy-ws-raw-20261210.tar.gz

SHA-256: `da337736054d7c28810ca2bb766da8f6a76a2a98b15b0ab273c3d333b0cd11ec`

Проверка и пересчёт статистики без повторного эксперимента:
```bash
sha256sum diplomacy-ws-raw-20261210.tar.gz
mkdir -p results && tar xzf diplomacy-ws-raw-20261210.tar.gz -C results   # появится results/raw
make analyze
```
