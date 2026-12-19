---
description: "Инсталирай Mozuk, свържи го с Claude Code и търси в старите си сесии с пет стъпки. Работи и без Ollama, по ключови думи."
---

# Бърз старт

Mozuk v0.1.0a4 е алфа версия, разработвана на Windows. CI минава на Windows, macOS и Linux. Още не е пробвана на истински Mac.

## Какво ти трябва

- Python 3.11+ и [uv](https://docs.astral.sh/uv/)
- Claude Code, с транскрипти в `~/.claude/projects/`
- По желание: [Ollama](https://ollama.com/) за търсене по смисъл (търсенето по ключови думи работи и без него)
- По желание: [restic](https://restic.net/) за backup (на Windows: `winget install restic.restic`)

## Пет стъпки

1. Инсталирай програмата:
   ```bash
   uv tool install mozuk
   ```
   С pip: `pip install mozuk` (Python 3.11+).
2. Свържи я с Claude Code. Plugin-ът добавя hook-овете (архив и предаване в началото на сесията, живия индекс след
   всеки ход). MCP сървърът дава на Claude инструмента `mozuk_history`.
   ```bash
   claude plugin marketplace add Aransok/mozuk
   claude plugin install mozuk@mozuk
   claude mcp add --transport stdio --scope user mozuk -- mozuk-mcp
   ```
3. Архивирай сесиите си и ги импортирай в индекса за търсене. Командата записва и правилата за честен режим в
   `~/.claude/rules/`. Ако свободната RAM не стига, импортът пак минава, само по ключови думи, или изчаква следващото начало на сесия.
   ```bash
   mozuk install
   ```
4. Провери настройката. Всеки неуспешен ред идва с точната команда, която го оправя. Редовете WARN са съвети. Редовете SKIP
   са функции, които още не си настроил, например backup.
   ```bash
   mozuk doctor
   ```
5. По желание, търсене по смисъл. Първото индексиране иска 3,8 GB свободна RAM ([защо](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md)).
   Работи и без Ollama (търсене по ключови думи). Инсталирай Ollama за семантично търсене, после пусни `mozuk history index`, за да добавиш търсенето по смисъл.
   ```bash
   ollama pull bge-m3
   mozuk history index
   ```

После отвори нова сесия в Claude Code и попитай "какво правихме миналата седмица?".

**Памет и диск (долни граници с резерв).**
`mozuk install` иска 1 GB свободна RAM. Ако има по-малко, изчаква и довършва при някое следващо начало на сесия. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Embedding-ът, който дава търсенето по смисъл, иска 3,8 GB свободна RAM. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
С по-малко, или ако Ollama не е пуснат, Mozuk индексира само по ключови думи и го казва (`mozuk doctor` показва ред `embeddings`).
Следващото `mozuk history index` с достатъчно RAM добавя embedding-ите.
Границите са над измереното: около 1,3 GB общо (Mozuk плюс модела в Ollama) за embedding на малък архив от 80 сесии. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Импорт само по ключови думи зае около 0,1 GB. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Диск: в този малък тест папката с данни беше около 14 пъти по-голяма от транскриптите, най-вече заради embedding векторите. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md))
Индекс само по ключови думи беше около 2 пъти. ([измерено](https://github.com/Aransok/mozuk/blob/main/docs/_research/numbers.md)) При голяма история дръж няколко GB свободни.

## Още

**Архив на ръка.** `mozuk archive` копира новите байтове от транскриптите в архива. Hook-ът в началото на сесията
вече го пуска във фонов режим. `--since YYYY-MM-DD` ограничава пускането до файлове, променени на тази дата или след нея.

**Пази старите сесии.** Claude Code трие транскриптите след `cleanupPeriodDays` ([30 по подразбиране](https://docs.claude.com/en/docs/claude-code/settings)). `mozuk doctor`
предупреждава, когато стойността е ниска. Сложи `"cleanupPeriodDays": 3650` в `~/.claude/settings.json`.
**Предупреждение:** собствените файлове на Claude Code със сесии не се изчистват от пароли и ключове, така че токен,
поставен по грешка, може да стои там като чист текст толкова дълго, колкото позволява тази настройка. Сесиите, които
Mozuk е архивирал, се пазят независимо от стойността, така че по-къса стойност (30 до 90 дни) е приемлива, докато
архивирането работи. `mozuk setup` пита за брой дни (`y` оставя 3650, `n` пропуска), а `mozuk doctor --fix-cleanup`
показва същото предупреждение.

**Backup.** За резервни копия трябва [restic](https://restic.net/) (по желание):

- **Windows** `winget install restic.restic`
- **macOS** `brew install restic`
- **Linux** `sudo apt install restic` (Debian, Ubuntu)

Първото `mozuk backup` създава паролата за restic в хранилището ти за пароли.
Всяко пускане прави snapshot на базите данни и архива в криптирано restic хранилище, по подразбиране
локална папка.

```bash
mozuk backup
```

**Възстановяване.** Възстанови последния snapshot в празна папка. Mozuk проверява целостта на
всяка база данни, сравнява броя файлове в архива и показва таблица с "минава" или "не минава".

```bash
mozuk restore --to <empty-folder>
```

## Forge (в процес на работа)

Forge иска допълнението `forge` и локален Ollama с `bge-m3`:

```bash
uv tool install "mozuk[forge]"
ollama pull bge-m3
mozuk forge status
```

`mozuk forge status` показва използването на skill-овете, резултатите и флаговете. MCP инструментът `mozuk_rules` върви като
stdio сървър с `python -m mozuk.mcp_server`. Другите команди на Forge (`label`, `tune`,
`judge-check`, `report`, `mine`) са описани на страницата [Architecture (EN)](https://aransok.github.io/mozuk/architecture/).

## Настройки

Настройките са в `~/.mozuk/config.toml` (или в пътя от `MOZUK_CONFIG`). Папката с данни по подразбиране
е `~/.mozuk/data/` и може да се премести с `MOZUK_DATA`.
