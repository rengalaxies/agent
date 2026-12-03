# agent-service: коробка для Linux-ВМ

Один релиз, один установщик (`box`), один файл конфигурации. Код установщика:
`tools/agent_service/box/`. Отчёт пачки 5А с проверками:
`docs/implementation/autonomous-mvp/batch-5a.md`.

## Инструкция владельца

Что нужно один раз:

1. ВМ с Ubuntu 24.04: git и python3.12 уже есть в образе, Docker не нужен. Размер ВМ
   пока ориентир (2 vCPU, 2 ГБ RAM, 10 ГБ диска), замеров на ВМ ещё нет.
2. GitHub App с правами Contents: read, Pull requests: read, Issues: write (комментарии),
   установленная на нужные репозитории; её `app_id`, `installation_id` и ключ `.pem`.
   Либо токен с теми же правами.
3. Для Jira: учётная запись бота, её API token и accountId.
4. Соответствие сервис → команда (`ownership.json`), если нужно называть команды.

Установка, три команды:

```bash
sha256sum -c agent-service-0.1.0-g<sha>-linux-x86_64-cp312.tar.gz.sha256
```

```bash
tar -xzf agent-service-0.1.0-g<sha>-linux-x86_64-cp312.tar.gz
```

```bash
sudo ./agent-service-0.1.0-g<sha>-linux-x86_64-cp312/box install --config box.yaml
```

Перед установкой заполните `box.yaml` по образцу `box.example.yaml` и создайте
`/etc/agent-service/secrets.env` (владелец root, права 600):

```
GITHUB_APP_PRIVATE_KEY_PATH=/etc/agent-service/github-app.pem
GITHUB_WEBHOOK_SECRET=...
JIRA_EMAIL=bot@acme.example
JIRA_API_TOKEN=...
JIRA_WEBHOOK_SECRET=...
```

Если чего-то не хватает, `box install` останавливается до любых изменений сервиса и
его состояния и называет, что именно добавить (проверенный релиз при этом уже
разложен в `/opt/agent-service/releases`). Команда `box plan` показывает план без изменений.

Как понять, что готово: установка заканчивается строкой
`Живость: LIVE; процесс: READY; сценарий: READY` и кодом выхода 0.
Код 2 значит, что сервис запущен, но полезный сценарий не готов; под строкой
перечислены причины и что сделать. Потом то же покажет `sudo agent-service-box status`.

Webhook: GitHub App и Jira шлют события на `https://<адрес>/webhooks/github` и
`/webhooks/jira`. Сервис слушает `127.0.0.1:8090`, наружу его публикует TLS-прокси
компании. Без webhook сервис тоже работает: каждые `freshness.reconcile_seconds`
(15 минут) он сам сверяется с Jira и GitHub, только медленнее.

## Runbook

| Задача | Команда |
|---|---|
| состояние, загруженная версия ядра | `sudo agent-service-box status` (`--json` для машин) |
| диагностика с проверкой учётных данных | `sudo agent-service-box doctor` |
| резервная копия сейчас | `sudo agent-service-box backup` |
| список копий | `sudo agent-service-box backups` |
| восстановить копию | `sudo agent-service-box restore <имя>` |
| обновление | распаковать новый релиз, `sudo ./<новый релиз>/box update` |
| откат на предыдущий релиз | `sudo agent-service-box rollback` |
| синхронизировать Git-зеркала сейчас | `sudo agent-service-box sync-mirrors` |
| журнал сервиса | `journalctl -u agent-service -n 100` |

`agent-service-box` ставится в `/usr/local/sbin` и всегда вызывает установщик
активного релиза.

### Где что лежит

| Путь | Что | Владелец |
|---|---|---|
| `/opt/agent-service/releases/<релиз>/` | проверенный релиз и его venv, только чтение | root |
| `/etc/agent-service/box.yaml` | конфигурация владельца | root, 644 |
| `/etc/agent-service/secrets.env` | секреты, читает только systemd | root, 600 |
| `/etc/agent-service/generated/` | `service.json`, `policy.json` (генерирует box) | root:agent-service, 640 |
| `/var/lib/agent-service/` | очередь, граф, Git-зеркала, `run/loaded.json` | agent-service, 700 |
| `/var/lib/agent-service-box/` | журнал установщика, отчёты установок | root, 700 |
| `/var/backups/agent-service/` | резервные копии | root, 700 |

Сервис работает от системного пользователя `agent-service` с `ProtectSystem=strict`,
пишет только в `/var/lib/agent-service`, не имеет доступа к Docker и к
инфраструктурным credentials.

### Фазы установки

`validate → release → configure → mirrors → probes → [backup] → graph → start → smoke → report`.
Каждая фаза идемпотентна. Повторный `install` ничего не меняет и не перезапускает
работающий сервис. Если установку прервать, повторный запуск её доделывает.
Фаза `backup` есть только при замене релиза: сервис останавливается, состояние
копируется.

### Три уровня готовности

- живость: `/healthz` отвечает. Это всё, что она значит;
- процесс: PID из systemd совпадает с `loaded.json`, процесс загрузил ядро и релиз из
  manifest, `/status` принимает токен;
- сценарий: граф не пуст, источники свежие, проверки GitHub/Jira проходят, нет
  уведомлений сервиса (401/403, недоступный источник, выключенная модель), offline smoke
  установленного релиза прошёл.

### Обновление и откат

`box update` из нового релиза останавливает сервис, делает копию `pre-update`,
строит граф новым кодом, запускает новый релиз. Если новый процесс не становится
готовым, box сам откатывается на прежний релиз.

`box rollback` сравнивает версии схем на диске с тем, что открывает целевой релиз
(manifest, `contracts.state`):

- совместимы: переключается только релиз, состояние не трогается, события и комментарии
  после обновления сохраняются;
- несовместимы (новый релиз мигрировал очередь): box делает страховочную копию
  текущего состояния, восстанавливает копию `pre-update` этого релиза и запускает его.
  События после копии сервис забирает сверкой с Jira/GitHub при старте, а
  комментарии находит по маркеру и обновляет, а не создаёт заново.

Если новый релиз меняет основу анализа (профиль экстрактора, конституцию или состав
источников), первая сверка после старта пересчитывает каждый открытый PR и задачу один раз
и обновляет их существующие комментарии. Новых комментариев не появляется, прежние
поколения остаются в истории. Пересчёт ждёт успешного обновления графа. Пока сервис
остановлен или сверка не прошла, старый комментарий остаётся видимым, и верхней
границы у этого окна нет. Отпечаток основы хранится в checkpoint `analysis_basis`.
После отката на релиз с другой основой пересчёт пройдёт ещё раз.

Хранилище графа мигрирует только добавлением таблиц: старый релиз открывает
файл более новой схемы до той версии, что указана в manifest. Очередь сервиса
открывается только той же версией схемы, поэтому откат через схему всегда идёт
через восстановление копии.

### Что не входит в копию

Git-зеркала (box клонирует их заново), `secrets.env` (храните в хранилище секретов
компании), сам релиз (неизменяемый, ставится заново из архива).

### Separate Bitbucket → Kaiten candidate profile

[`kaiten-service.example.yaml`](kaiten-service.example.yaml) is a standalone service configuration, not an extension to `box.yaml`. It starts in `dry_run`; that selection does not publish comments. Supply your own named credentials, exact Bitbucket workspace and repository UUIDs, explicit PR-to-card bindings, and a board-scoped Kaiten bot and card binding. Provision a Git graph policy for the same installation and environment; the set of graph repository IDs must exactly match the configured Bitbucket repositories, with each root pointing at its local Git mirror. The model is off unless explicitly configured and qualified.

Use a separate config, listener, state path and graph directory for Jira and Kaiten. Do not add Jira or GitHub configuration to the Kaiten delivery instance. Box's managed configuration remains the GitHub/Jira profile. The release gate uses its installed Python and verified launcher with the separate tracker profiles; a stand-level pass is not authorization to switch `publication` to `live` or to change the installed production pin.

#### Installed operator preflight and foreground launch (Linux)

The standalone operator helper lives in the same verified release and its installed venv. It
does not create a service account or systemd unit, install a release, clone mirrors, contact
trackers during preflight, or change Box's release pin. Stage the verified archive without
running the GitHub/Jira Box installer, or use an existing verified installation. Run the
helper under a dedicated non-root service account; configure your own supervisor, backups,
stop/restart policy and HTTPS/networking if needed. Its HTTP listener is loopback-only.

1. Make a dedicated private directory such as `/var/lib/agent-service/kaiten` (owned by the
   service user, mode 0700). For that directory the config must use exactly
   `queue/service.sqlite`, `graph`, and `dry-run` for the database, graph and simulated output,
   respectively. Keep local Git mirrors outside this directory. Point each policy repository
   at its mirror, set `snapshot: git`, and put a full commit SHA reachable from the repository's
   allowed refs in `revision`. The policy must match the service's installation, environment
   and exact configured repository IDs. Use the release's bundled constitution with no model,
   external runtime sources or ownership feed in this profile. The helper validates locally;
   it cannot tell whether Bitbucket includes all current branches or whether a tracker token
   actually has the right permissions.
2. Supply secrets by the configured `IMPACTMAP_` environment variable names through your supervisor's
   secret store. Keep `publication: dry_run` first. Dry-run reads the configured providers but
   writes simulated results locally, not comments. Get the expected commit and manifest SHA-256
   from independently verified archive evidence, not from the installed directory being checked.
   As the service user, create a separate empty private staging prefix (0700) and run:

   ```sh
   python3 -I -B "$EXTRACTED/box" stage-kaiten --prefix "$STAGING_PREFIX" \
     --expected-commit "$RELEASE_COMMIT" --expected-manifest-sha256 "$MANIFEST_SHA256"
   ```

   Use the release path printed by `STAGED_ONLY` for `$RELEASE`. Staging verifies the full
   archive manifest and installs its hash-locked wheels offline without starting anything.

   ```sh
   "$RELEASE/venv/bin/python" -I -B "$RELEASE/app/tools/agent_service/box/kaiten_profile.py" check \
     --config /etc/agent-service/kaiten.yaml --profile-root /var/lib/agent-service/kaiten \
     --expected-commit "$RELEASE_COMMIT" --expected-manifest-sha256 "$MANIFEST_SHA256" --port 8092
   ```

3. After `LOCAL_PREFLIGHT_PASS`, run the same command with `start` replacing `check`.
   The supervisor should own the foreground process. The helper holds a single-process lock,
   writes the validated policy/config privately, launches the installed release, and writes
   its identity to `run/loaded.json`. Compare the PID, commit, and manifest hash and check
   `http://127.0.0.1:8092/readyz`; readiness is worker startup/progress, not proof of upstream
   accessibility, current result freshness or real comment delivery. Inspect the queue/sink and
   check the bound card separately before planning any live use.
4. Live publication needs both `publication: live` and `--allow-live`, separately authorized
   tracker scope, and a different empty state directory with its own configured paths. The
   helper refuses to promote dry-run state or silently adopt unmarked state. Existing
   manually managed state requires a separately reviewed migration. `--fixture` is for
   test-only HTTP loopback with **both** providers pointed at synthetic local stands; do not
   use it with real trackers. Shutdown, backups, and rollback remain operator-managed.

#### Rollback while a comment creation is unresolved

The current Box manager checks for durable unresolved Jira/Bitbucket tracker create
attempts before switching releases. It repeats the check after the writer is stopped
and before changing the active release or restoring a backup. A clean backup from
before an ambiguous external write does **not** make it safe to discard current
evidence. Box also checks the target backup for unresolved live writes if the target
binary's guard cannot be verified. Confirmed dry-run-only state does not block this
check. A release-only switch preserves that evidence only when both the target's
live mode and its strict publisher/backend code match the verified manager.

`unresolved_live_create` means the saved evidence must be kept. Inspect and reconcile
the original comment through the current guarded writer before retrying; do not
delete queue rows or assume a timeout or empty listing proves the create failed.
If the uncertainty appears only while the writer is stopping, Box leaves the
worker stopped and does not switch releases. Restart the previously verified
writer using the normal supervised recovery procedure after confirming its identity.
Do not run the older archive's installer or manually bypass the current Box manager.

This guard covers Box-managed rollback/restore (including automatic rollback when
it reaches the same path), not standalone Kaiten process swaps or standalone state
restores. For standalone use, keep the current guarded binary until any outstanding
live create is reconciled, preserve the matching queue/manifest backup, and do not
promote dry-run state into live. Bootstrapping an older binary by hand bypasses this
guard; no production downgrade or real tracker reconciliation is implied.
