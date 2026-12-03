# Blocked

Questions and steps that only the author can settle. The agent adds an entry and moves on to other work; the author answers in place or does the step, and the agent removes the entry in the next session after acting on it.

Entry format:

```
## <short title> (issue #N or pull request #N)
- Needed from the author: <one decision, or one command to run>
- Why the agent cannot do it: <key, cost, irreversible, public statement, ...>
- What waits on it: <which task or check>
```

## Apply Terraform after the provider change (pull request #16)
- Needed from the author: `terraform apply` in `infra/terraform`, as `infra/README.md` describes, at a time when no deployment is running.
- Why the agent cannot do it: it changes cloud resources and needs the author's credentials.
- What waits on it: removing the unused parameter of the former provider from the task definition. The daily run does not wait on it.

## Make process-check a required check (pull request #19)
- Needed from the author: add `process-check` to the required status checks of `main` in the repository settings, after #19 is merged.
- Why the agent cannot do it: it changes a protection rule of the repository.
- What waits on it: until then a failing `process-check` is shown on the pull request but does not block the merge.
