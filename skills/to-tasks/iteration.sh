#!/usr/bin/env bash
set -euo pipefail

OWNER=Stepik96
REPO=ai-documentation-quality-control
PROJECT=${PROJECT:?Set PROJECT to the verified project number}

[[ $# -ge 1 ]] || { echo "usage: iteration.sh YYYY-MM-DD [ISSUE...]" >&2; exit 2; }
date=$1
shift

project_id=$(gh project view "$PROJECT" --owner "$OWNER" --format json --jq .id)
field_id=$(gh project field-list "$PROJECT" --owner "$OWNER" --format json --jq '.fields[] | select(.name == "Iteration") | .id')

read_iterations() {
  gh api graphql -f id="$field_id" -f query='
    query($id: ID!) { node(id: $id) { ... on ProjectV2IterationField { configuration {
      duration
      iterations { id title startDate duration }
      completedIterations { id title startDate duration }
    } } } }' --jq '.data.node.configuration | {duration, all: (.completedIterations + .iterations | sort_by(.startDate))}'
}

covering() {
  jq -c --arg d "$date" '
    def day: . + "T00:00:00Z" | fromdate;
    ($d | day) as $t
    | first(.all[] | select((.startDate | day) <= $t and $t < (.startDate | day) + .duration * 86400)) // empty'
}

extended_config() {
  jq -c --arg d "$date" '
    def day: . + "T00:00:00Z" | fromdate;
    def finish: (.startDate | day) + .duration * 86400;
    ($d | day) as $t
    | .duration as $duration
    | .all
    | until((.[-1] | finish) > $t;
        . + [{startDate: (.[-1] | finish | strftime("%Y-%m-%d")), duration: $duration, title: "Итерация \(length + 1)"}])
    | {startDate: .[0].startDate, duration: $duration, iterations: .}'
}

write_config() {
  jq -c --arg f "$field_id" '{
    query: "mutation($f: ID!, $c: ProjectV2IterationFieldConfigurationInput!) { updateProjectV2Field(input: {fieldId: $f, iterationConfiguration: $c}) { clientMutationId } }",
    variables: {f: $f, c: .}
  }' | gh api graphql --input - >/dev/null
}

config=$(read_iterations)
iteration=$(covering <<<"$config")
if [[ -z $iteration ]]; then
  extended_config <<<"$config" | write_config
  iteration=$(read_iterations | covering)
fi
[[ -n $iteration ]] || { echo "дата $date раньше первой итерации" >&2; exit 1; }
iteration_id=$(jq -r .id <<<"$iteration")

for issue in "$@"; do
  node_id=$(gh api "repos/$OWNER/$REPO/issues/$issue" --jq .node_id)
  item_id=$(gh api graphql -f p="$project_id" -f c="$node_id" -f query='
    mutation($p: ID!, $c: ID!) { addProjectV2ItemById(input: {projectId: $p, contentId: $c}) { item { id } } }' \
    --jq .data.addProjectV2ItemById.item.id)
  gh api graphql -f p="$project_id" -f i="$item_id" -f f="$field_id" -f it="$iteration_id" -f query='
    mutation($p: ID!, $i: ID!, $f: ID!, $it: String!) {
      updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f, value: {iterationId: $it}}) { clientMutationId }
    }' >/dev/null
done

jq -r 'def day: . + "T00:00:00Z" | fromdate;
  [.id, .title, .startDate, ((.startDate | day) + (.duration - 1) * 86400 | strftime("%Y-%m-%d"))] | @tsv' <<<"$iteration"
