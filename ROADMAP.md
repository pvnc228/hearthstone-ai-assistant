# ROADMAP.md — Hearthstone AI Assistant

## Приоритет на 23 декабря 2026 — качество датасетов

Цель HearthAI — выбирать ход из доступных игроку действий. Сначала проверяем,
правильно ли восстановлены позиция, варианты и выбор игрока. Силу хода оцениваем отдельно.
[План работ и критерии приёмки](plans/2026-12-23-datasets.md).

| Источник | Зафиксированный срез | Назначение сейчас |
|---|---|---|
| HDT, 549 побед Ranked | 12 840 решений из 540 игр, 1 862 в карантине | База сравнения с явным выбором игрока. Сохраняем manifest v1 |
| HDT, пересборка D1, 957 побед Ranked | 23 531 принято, 3 477 в карантине | Включает старый срез. Новые игры вне выборок v1 |
| HDT D2, 957 побед и 859 поражений Ranked | 26 903 и 21 419 решений, 203 исключены | Два раздельных среза. Победы заменяют D1 при сравнении |
| Firestone, 1 758 игр | 38 523 кандидата из 1 713 игр, 22 548 пакетов в карантине | Проверка восстановления решений. Пока исключён из обучения |
| SabberStone Lab, pilot100 | 6 544 решения в 100 играх, отдельно от pilot10 | Проверка формата и поведения ботов. Random служит контролем |

### Очередь работ

- [x] **D1. Аудит срезов.** [Результаты и ограничения](docs/D1_DATASET_AUDIT_2026-12-23.md). Все прежние решения HDT сопоставлены. Подозрительные пары отложены для D3.
- [x] **D2. Проверить HDT.** [Пересборка и аудит](docs/D2_HDT_2026-12-23.md). Учтены 48 525 событий, 48 322 прошли проверку. Поражения хранятся отдельно. Разбиение v1 не менялось.
- [ ] **D3. Проверить Firestone.** Сверить восстановленные варианты с HDT, разобрать локации и цели, проверить пересечения игр. Выпускать только проверяемые группы.
- [ ] **D4. Проверить Lab.** На существующем пилоте найти пробелы в покрытии и спорные решения. Спланировать точечные серии для этих пробелов.
- [ ] **D5. Зафиксировать новую версию.** Отдельные манифесты источников, единые проверки утечек и отчёт об изменениях. Затем сравнить модели на одинаковых условиях.

Эта очередь определяет порядок работы. Фазы ниже отражают состояние компонентов.
Генерация партий и обучение запускаются по отдельному запросу.

## Легенда статусов
- ⚪ **Planned** (Запланировано)
- 🟡 **In Progress** (В процессе)
- 🟢 **Completed** (Завершено)
- 🔴 **Blocked** (Заблокировано)

---

## Фаза 1: Локальная база карт и семантический движок (Card DB)
- [x] 🟢 **1.1. XML Card Indexer**: Создан модуль `src/card_db/indexer.py` для парсинга `CardDefs.ruRU.xml` и `CardDefs.base.xml`.
- [x] 🟢 **1.2. Быстрый кэш SQLite / JSON**: Сгенерирован индекс на 35 807 карт с поддержкой современных механик (Титаны, Области, Туристы, Звездолеты, Руны DK, Миниатюризация, Гигантизация).
- [x] 🟢 **1.3. Форматтер описания сущностей**: Создан модуль `src/card_db/formatter.py` для генерации компактных семантических описаний карт и стола под LLM-промпты.
- [x] 🟢 **1.4. Семантический граф токенов (TokenGraph)**: Интегрирован граф порождаемых карт и токенов (`src/card_db/token_graph.py`) на базе датасета `TraceOnSnow` (8 661 карт, 6 069 связей).

---

## Фаза 2: Экстрактор реплеев и датасет (Replay Pipeline)
- [x] 🟢 **2.1. Unzip & Log Streamer**: Модуль `src/parser/replay_reader.py` для потокового чтения `output_log.txt` из `.hdtreplay` без распаковки на диск.
- [x] 🟢 **2.2. GameState Tracker**: Детерминированный восстановитель состояния игры `src/parser/state_tracker.py` (ход, мана, здоровье героев, стол, рука игрока, сыгранные карты и цели атак).
- [x] 🟢 **2.3. Turn Dataset Generator**: Production `src/parser/dataset_generator.py` перегенерировал 3 049 turn records с 11 704 действиями из 549 победных Ranked replay -> `data/processed/train_actions.jsonl`.
- [x] 🟢 **2.4. Replay Option Oracle**: Парсятся `DebugPrintOptions`, `SendOption` и `CHANGE_ENTITY`; state tracker сохраняет pre-action snapshot, полный `error=NONE` candidate set и выбранный tuple с entity/target/sub-option/position IDs.
- [x] 🟢 **2.5. Next-action schema v2**: `src/parser/next_action_dataset.py` создал 12 840 accepted и 1 862 quarantine из 14 702 option decisions (87.3351% coverage); accepted gate violations — 0.
- [x] 🟢 **2.6. Firestone, этапы 0–2.** Адаптер и первичная калибровка на HDT. [История и ограничения](docs/FIRESTONE_ADAPTER_2026-11-05.md).
- [ ] 🟡 **2.7. Firestone, этапы 3–3g.** Реализованы проверки атак, требований к целям по HDT и текстам карт, обработка нулевой и альтернативной стоимости. Остались непроверенные цели, ресурсы и выборы. [Исходный план](plans/2026-11-05-firestone-stage3-targets.md) · [Продолжение D3](plans/2026-12-23-datasets.md#d3-firestone).
- [ ] ⚪ **2.8. Firestone, этап 4: корпуса без легальности опций**: муллиганы и discover (`Choices`/`ChosenEntities`), статистика колод и матчапов из `meta.json`, последовательности розыгрышей соперника.

---

## Фаза 3: Ретроспективный тренер матчей (Post-Game Coach)
- [x] 🟢 **3.1. Ollama LLM Client & Resilient Parser**: Модули `src/llm/ollama_client.py`, `src/llm/candidate_generator.py` и `src/llm/response_parser.py` с поддержкой `qwen2.5:1.5b-instruct-q8_0` / `7b` и защитой от галлюцинаций малых моделей.
- [x] 🟢 **3.2. Turn Analyzer & Lethal Detector**: Пошаговый разбор матча `src/coach/analyzer.py`: поиск упущенного летального урона, темповых потерь и сравнение с ходами игрока.
- [x] 🟢 **3.3. Coach CLI**: Консольный инструмент `python -m src.coach.cli --latest` / `--replay <file>` с выводом структурированного отчета на русском языке.

---

## Фаза 4: Live In-Game Watcher & Assistant Harness (Реальное время)
- [x] 🟢 **4.1. Power.log Watcher**: Потоковый tailer src/live/watcher.py для D:\Hearthstone\Logs\Hearthstone_* с автопоиском сессии, поддержкой ротации файлов и mock-стримером по реплеям.
- [x] 🟢 **4.2. Rule Validator & Action Guidance**: Модули src/live/guidance.py и src/live/event_hub.py для перевода опций DebugPrintOptions в понятные инструкции игроку (позиция в руке, стол, цель) без инъекций в память игры.
- [x] 🟢 **4.3. Real-Time Advisor CLI Harness**: Диспетчер моделей src/live/dispatcher.py (LethalDetector + Ranker + Ollama CoT) и консольный HUD src/live/main.py со временем отклика < 15 мс.
- [ ] ⚪ **4.4. HDT-style Floating/Docked Overlay**: Разработка полноценного графического оверлея в привычном стиле Hearthstone Deck Tracker (Phase 2).

---

## Фаза 5: Персонализация и Fine-Tuning (QLoRA)
- [x] 🟡 **5.1. Legacy SFT artifacts**: Старые free-text ChatML/Alpaca файлы созданы, но исключены из training-ready контура из-за несовпадения с production `PLAN: [индексы]` контрактом.
- [x] 🟢 **5.2. Production next-action artifact**: Schema v2 использует `state + legal candidates -> chosen candidate ID`; 1 862 decisions с непроверенной Tradeable/mana/sub-option семантикой остаются в quarantine.
- [x] 🟡 **5.3. QLoRA код**: `src/llm/train_qlora.py` и `configs/qlora_config.json` существуют, но training environment после аудита не ревалидирован.
- [x] 🟢 **5.4a. Frozen schema-v2 splits**: Создан `next_action_split_manifest_v1.json`; 540 игр распределены без пересечений на train/validation/test/temporal holdout, исходный accepted JSONL закреплен SHA-256.
- [x] 🟢 **5.4b. Schema-v2 formatter и trainer guard**: Общий prompt-контракт подключен к `MatchCoach`, ChatML formatter и QLoRA trainer; trainer отбрасывает legacy free-text config и проверяет manifest membership.
- [x] 🟢 **5.4c. Base-model evaluator**: Добавлен evaluator top-1/format/existence/latency с разбиением по типам действий; smoke подтвердил блокировку при недоступном Ollama.
- [ ] 🔴 **5.4d. Remaining readiness gates**: Проверить state transitions/dynamic costs, классифицировать 9 replay без option-событий, восстановить QLoRA-зависимости/CUDA/NF4 и выполнить полный baseline; quarantine для первого пилота исключен формальной политикой manifest.
- [ ] ⚪ **5.5. Запуск полного обучения и экспорт**: Только после readiness gates; обучение и экспорт сейчас не выполнялись.


## Фаза 6. SabberStone Lab и оценка игры

В рабочем репозитории SabberStone см. [этапы 9–15](file:///D:/AI/SabberStone/ROADMAP.md#sabberstone-lab).
Результаты относятся к указанным в отчётах сборкам Modern и снимку Wild 255130.

- [x] 🟢 **6.1. Запуск и экспорт (9–10).** Проверка колод, воспроизводимые серии, экспорт состояния перед действием и вариантов. В HearthAI локально добавлены [сборщик](src/parser/lab_build.py), [загрузчик](src/parser/lab_dataset.py) и [тесты](tests/test_lab_dataset.py). [Приёмка пилотов](file:///D:/AI/SabberStone/reports/lab10/REPORT.md).
- [x] 🟢 **6.2. Инструменты Lab (11–13).** GUI поверх CLI, пошаговый повтор и C# SDK для ботов. Для повторов сохранять точную сборку. На контрольной записи этапа 12 внутренний Core расходился с Modern на решении 10.
- [x] 🟢 **6.3. Сравнение ботов (14–15).** Матрица матчей, рейтинг и [воспроизводимый бенчмарк](file:///D:/AI/SabberStone/reports/lab15/REPORT.md). Проверены базовые боты. Оценка модели HearthAI впереди.
- [ ] ⚪ **6.4. Альтернативные ходы.** После D4 проверить возможность воспроизвести позицию и разыграть разные продолжения при сопоставимых условиях. Пары предпочтений для DPO потребуют отдельной проверки качества.

## Фаза 7. Модель после проверки данных

- [ ] **7.1. ModernCE.** По плану от 18 сентября в [журнале](JOURNAL.md) сначала оценивать тип действия, затем вариант внутри типа. Проверить, перестала ли модель игнорировать END_TURN и HERO_POWER без потери качества PLAY. Перебор весов классов остановлен.
- [ ] **7.2. Оценка.** Сравнить вклад источников по D5. В интеграцию допускать только после независимой проверки качества и задержки. У QLoRA остаются отдельные условия 5.4d.
- [ ] **7.3. Продукт.** После проверки модели подключить её к Live Advisor и оценить в повторах. Оверлей 4.4 остаётся в очереди. Веб-дашборд отложен до появления проверенных пар предпочтений.
