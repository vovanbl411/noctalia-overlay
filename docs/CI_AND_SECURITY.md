# CI, безопасность и восстановление

[English version](CI_AND_SECURITY.en.md) · [Автоматизация](AUTOMATION.md)

## Проверки и доказательства

CI запускает offline unit-тесты при PR в `main` и push в `main`. Обязательный
check сохраняет имя `Python unit tests`. Watcher и Prepare unit-тесты не
повторяют. Prepare должен успешно проверить идентичность и архив исходников,
ротацию, генерацию Manifest через pkgdev, pkgcheck и совпадение проверенного
кандидата. Publish подтверждает успешный Prepare и идентичность артефакта.
Эти проверки не подтверждают resolver, сборку, установку и работу сеанса —
они остаются отдельными проверками владельца. Dry-run проверяет идентичность
релиза и описывает план, но не подтверждает подготовленный кандидат.

## Полномочия и условия публикации

Discover и Prepare имеют права только на чтение репозитория. Во временной
Git-копии кандидата нет remote и сохранённых учётных данных. Инструменты пакета
работают непосредственно на runner без GitHub-токена в окружении и без изоляции контейнера.
Целостность distfile повторно проверяется после их запуска. Publish имеет
`actions: read`, `contents: write` и `pull-requests: write`. Actions закреплены
полным SHA, checkout не сохраняет credentials. Встроенный токен используется через `gh`
и временное окружение аутентификации Git, а не записывается в Git config.

Публикация допускает точный репозиторий, `refs/heads/main`, один из двух
релизных workflow ref на `main`, запуск по расписанию/вручную и успешный
Prepare. Вызывающий workflow выдаёт локальному reusable workflow необходимые
права, Prepare их уменьшает. Dry-run не публикует. Настроенные и фактические
fetch/push URL должны соответствовать единственному целевому HTTPS-репозиторию;
с `.git` и без него допустимы. Посторонние адреса и rewrite на другой
репозиторий отклоняются.

### Допуск артефакта

Publish проверяет ID загрузки, digest, run и исходную попытку Prepare через
Actions API GitHub. Download action проверяет digest артефакта. Publish проверяет
точный набор обычных файлов, применяет patch к проверенной базе через
`git apply --index` и проверяет разрешённые пути, операции и режимы файлов.
Полученное дерево Git должно совпадать с SHA дерева из Prepare.

### Разрешённые записи

Разрешено создание только детерминированной ветки кандидата и Draft PR в
`main`. Перед удалённой записью проверяют текущий SHA `main`, историю PR и
ветку кандидата. Create-only lease исключает перезапись параллельно созданной
ветки. Перед открытием PR повторно сверяют удалённую базу и head кандидата.
Существующая ветка может быть переиспользована без изменений только при
совпадении дерева и единственного родителя с проверенным кандидатом.
Совпадающий открытый Draft PR не дублируется. Автоматические merge,
перезапись и удаление запрещены.

## Диагностика и восстановление

- Сбой Discover: изучите ошибку и повторите Watcher.
- Сбой Prepare: устраните проблему исходников или Gentoo и повторите Prepare
  либо Update. Нет действительного артефакта — нет Publish.
- Сбой Publish после успешного Prepare: используйте **Re-run failed jobs**
  или повторите Publish в том же запуске. GitHub сохраняет outputs успешных
  jobs; Publish проверяет исходную попытку, а не новый номер. Артефакт
  должен быть доступен, `main` и upstream-тег не должны измениться.
- Ветка создана, PR не создан: повтор сверяет удалённое дерево и родителя
  коммита и может создать отсутствующий PR без нового push. Лог фиксирует
  подтверждённое создание/переиспользование ветки и readback ветки/PR при сбое.
- База или upstream-тег изменились: запустите новый Update от актуальной базы.
- Конфликтующий открытый PR, несовпадающая ветка, просроченный артефакт или
  неопределённый readback: остановитесь, проверьте состояние и разберите его
  вручную. Не удаляйте и не перезаписывайте неизвестную ветку. При отказе от
  кандидата удаляйте только подтверждённую собственную orphan-ветку, учитывая
  историю её PR.

Фактические права GitHub runner, передача артефакта и повтор failed job
должны быть проверены на развёрнутой реализации. Локальные тесты с подменой
GitHub/Gentoo их не подтверждают. Сохранение outputs описано в документации
GitHub [Re-running workflows and jobs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs).

## Приёмка владельцем

1. Сверьте точный head PR, целевую ветку `main`, родителя и diff ebuild,
   Manifest и README. Проверьте release notes upstream, происхождение,
   статус подписи, упаковку и зависимости.
2. Из PR откройте исходную попытку Prepare. Сверьте успех подготовки,
   точную базу и доказательства. Подтвердите `Python unit tests` на точном
   head PR. Для PR, созданного с `GITHUB_TOKEN`, может требоваться одобрение
   запуска CI владельцем; если CI отсутствует, обязательный check не обходят.
3. На Gentoo проверьте копию кандидата и точный head PR. Используйте
   `doas emerge -pv gui-apps/noctalia` для предварительной проверки resolver.
   Запишите версию, оверлей, head, профиль, архитектуру, USE и способ установки.
4. Установите точного кандидата. Сборку из исходников фиксируйте отдельно
   от установки бинарного пакета. Проверьте в обычном Niri-сеансе панель,
   уведомления, сеть, звук и блокировку. Слейте вручную после применимых проверок.

## Ожидаемые настройки GitHub

Эти параметры описывают целевую конфигурацию. Владелец подтверждает фактические настройки и унаследованные
ограничения.

**Rulesets** в `Settings → Rules → Rulesets`.

```text
Ruleset: Protect main
Enforcement: Active
Target: Default branch
Bypass list: empty

Restrict deletions: ON
Restrict updates: OFF
Block force pushes: ON

Require pull request before merging: ON
Required approvals: 0
Require conversation resolution: ON

Require status checks: ON
Required check: Python unit tests
Require branches to be up to date: ON

Require signed commits: OFF for now
Require linear history: OFF
Merge queue: OFF
```

Ноль обязательных одобрений выбран для персонального репозитория. Защиту
обеспечивают PR, требуемый CI и ручное решение владельца. `Restrict updates`
с пустым списком обхода может заблокировать обычное слияние PR.

**Actions** в `Settings → Actions → General`.

```text
Actions permissions:
Allow vovanbl411, and select non-vovanbl411, actions and reusable workflows

Allowed external actions:
actions/checkout@*
actions/upload-artifact@*
actions/download-artifact@*

Require actions to be pinned to a full-length commit SHA: ON
Default workflow permissions: Read repository contents and packages permissions
Allow GitHub Actions to create and approve pull requests: ON
Require approval for all external contributors: ON
Artifact and log retention: about 30 days
```

Allowlist и закрепление по SHA действуют отдельно. В workflow Actions
закреплены на полные SHA. [Dependabot](../.github/dependabot.yml) обновляет только
GitHub Actions, его PR проходят ревью, CI и ручное слияние. Публикация
использует встроенный `GITHUB_TOKEN`. PAT и приватные SSH-ключи в
репозитории отсутствуют.

При проверке effective settings учитывайте rulesets организации и
репозитория, legacy branch protection, дополнительные checks, права
обхода и слияния, allowlist, закрепление по SHA, права токена, сроки
хранения, создание Draft PR и отдельно одобрение запуска его CI.
На разрешённом проверочном кандидате подтвердите появление нужного check
на его head и блокировку merge при отсутствии или сбое check. Состояние
Secret Scanning и Push Protection также проверяется в GitHub. Их
рекомендуется включить.

## Исторические наблюдения

- **Запуск `45663950280`.** В [запуске по расписанию](https://github.com/vovanbl411/noctalia-overlay/actions/runs/45663950280)
  на `cee4a4fb99cf08a39df1d8aa6613d8a8cf397b2c` Prepare завершился
  успешно. По данным jobs API, Publish и шаги `Create sanitized overlay workspace`,
  `Prepare the release rotation`, `Generate Manifest and run pkgcheck`,
  `Create release handoff`, `Upload release handoff` и
  `Mark release handoff ready` получили `SKIPPED`. Доказательство относится
  к указанному запуску и пропускам. Этот запуск не подтверждает полный
  hosted-прогон кандидата на проверяемой реализации.
- **Защита `main` на 2026-11-25 UTC.** Публичные [Protect main](https://github.com/vovanbl411/noctalia-overlay/rules/23505842)
  и [правила ветки](https://api.github.com/repos/vovanbl411/noctalia-overlay/rules/branches/main)
  показывали активный ruleset с PR, разрешением обсуждений, актуальной базой
  и `Python unit tests` (интеграция `15368`), запретом удаления и force
  push и нулём обязательных одобрений. Bypass и legacy protection
  оставались неподтверждёнными.
- **Уведомления на одной станции.** Noctalia 5.2.1 обслуживала
  `org.freedesktop.Notifications`, включая уведомления Thunderbird. На
  2026-10-07 [ebuild Gentoo virtual/notification-daemon-0](https://github.com/gentoo/gentoo/blob/master/virtual/notification-daemon/notification-daemon-0.ebuild)
  ещё не перечислял Noctalia. В той конфигурации `x11-libs/libnotify` через
  `PDEPEND="virtual/notification-daemon"` мог выбрать X11-демон с
  `gtk+[X]`, `cairo[X]` и `libXcursor`. На станции `x11-libs/libnotify`
  хранился в world явно: Gentoo ebuild Thunderbird предлагал его через
  `optfeature "desktop notifications"`, без обязательного `RDEPEND`.
  Собственного ebuild Thunderbird для этой зависимости не было.
  [Исходная запись](https://github.com/vovanbl411/noctalia-overlay/blob/14b374edae214d15876f27c60b246d48f193a57c/README.md#L94-L130)
