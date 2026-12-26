# Трекер: команды

Репо `Stepik96/ai-documentation-quality-control`, проект №N аккаунта `Stepik96`. Проверьте добавление и статус на доске. Замените N номером проекта. Перед запуском iteration.sh задайте PROJECT. Скрипт может продлить календарь итераций. Задача без итерации — в бэклоге.

## Чтение

```bash
gh api repos/Stepik96/ai-documentation-quality-control/collaborators --jq '.[].login'                                             # логины; имя → логин уточняй у пользователя
gh issue list --repo Stepik96/ai-documentation-quality-control --state open --search '[Эпик] in:title' --json number,title,body # открытые эпики
gh issue list --repo Stepik96/ai-documentation-quality-control --state open --json number,title,assignees                 # открытые задачи
```

## Создание

Тело пиши во временный файл. Номер новой issue — хвост URL, который печатает `gh issue create`.

```bash
gh issue create --repo Stepik96/ai-documentation-quality-control --title "…" --body-file BODY.md --assignee LOGIN --parent EPIC --milestone "Защита"
gh issue create --repo Stepik96/ai-documentation-quality-control --title "…" --body-file BODY.md --assignee LOGIN
```

Blocked by — задача `N` ждёт задачу `B`:

```bash
nid() { gh api repos/Stepik96/ai-documentation-quality-control/issues/$1 --jq .node_id; }
gh api graphql -f a="$(nid N)" -f b="$(nid B)" -f query='
  mutation($a: ID!, $b: ID!) { addBlockedBy(input: {issueId: $a, blockingIssueId: $b}) { clientMutationId } }'
```

Без исполнителя, родителя или milestone — опусти соответствующий флаг.

## Оценка

```bash
item=$(gh api graphql -f p=PROJECT_ID -f c="$(gh api repos/Stepik96/ai-documentation-quality-control/issues/N --jq .node_id)" -f query='
  mutation($p: ID!, $c: ID!) { addProjectV2ItemById(input: {projectId: $p, contentId: $c}) { item { id } } }' --jq .data.addProjectV2ItemById.item.id)
gh project item-edit --id "$item" --project-id PROJECT_ID --field-id ESTIMATE_FIELD_ID --number 2
```

`addProjectV2ItemById` возвращает уже существующую карточку issue, дубля не создаёт.

## Итерация

```bash
skills/to-tasks/iteration.sh YYYY-MM-DD [ISSUE...]
```

Печатает `id  название  начало  конец` итерации, в которую попадает дата, и ставит её перечисленным issues. Если такой итерации нет, дописывает недостающие. Итерации меняй только этим скриптом: API заменяет список целиком, и итерация, не попавшая в него, удаляется вместе со значениями у задач.

## Проверка

```bash
gh api graphql -F n=N -f query='
  query($n: Int!) { repository(owner: "Stepik96", name: "REPO") { issue(number: $n) {
    issueType { name } parent { number } assignees(first: 5) { nodes { login } } milestone { title }
    blockedBy(first: 10) { nodes { number } }
    projectItems(first: 5) { nodes {
      iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title } }
      estimate: fieldValueByName(name: "Estimate") { ... on ProjectV2ItemFieldNumberValue { number } } } }
  } } }' --jq .data.repository.issue
```
