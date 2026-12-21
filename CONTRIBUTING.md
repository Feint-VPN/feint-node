# Feint Node review standard

Use this guide for Python changes and code review. The [current source](services/node/src/)
separates API, domain and adapters. The plan is to migrate
to feature packages and trial a Unit of Work. Keep changes scoped and preserve
HTTP, SDK, configuration and deployment compatibility during migration.

## Little Fix (LF)

Make the smallest change that fully solves the problem and follows this guide.
First look for code you can delete. Then reuse existing behavior or configuration.
Add only what is still missing. Preserve unrelated behavior and verify the fix.
Keep the code readable even when a shorter version is possible.

## Feature ownership

Keep behavior, models, HTTP endpoints and errors for one feature together.
Start with the files the feature needs. A small feature can stay small.

```text
services/node/
├── src/
│   ├── users/
│   │   ├── __init__.py
│   │   ├── models.py
│   │   ├── router.py
│   │   ├── schemas.py
│   │   ├── dependencies.py
│   │   ├── exceptions.py
│   │   └── constants.py
│   ├── outbounds/
│   ├── subscriptions/
│   ├── traffic/
│   ├── reverse/
│   ├── telemetry/
│   ├── configuration/
│   ├── runtime/
│   ├── shared/
│   ├── application.py
│   ├── config.py
│   └── main.py
└── tests/
    ├── users/
    ├── outbounds/
    ├── subscriptions/
    ├── traffic/
    ├── reverse/
    ├── telemetry/
    ├── transaction/
    └── integration/
```

Keep HTTP handlers thin. Add a service only when coordination needs an owner.
Keep common runtime control and configuration persistence in their respective
packages. Move code to `shared` only when features actually share it.
Expose public names through `__init__.py` and explicit `__all__`. Use relative
imports inside a package. Imports must be free of startup work.

## Object API

- Put behavior and invariants on the owning object. Prefer `node.users.get(user_id)`.
  Fall back to a direct method such as `config.get_user(user_id)` when a collection
  would only forward calls. Put bulk operations on collections.
- Use properties for cheap state and methods for actions, I/O and costly work.
  Assign simple values directly. Use methods for coordinated changes.
- Use `get` for optional lookup and `require` for lookup that raises a specific
  exception. Group related exceptions under meaningful shared base classes.
- Return the created object from `create`. Ordinary mutations return `None`.
  Return a boolean when callers need to know whether anything changed.
- Prefer clear names such as `user_id` and `outbound_tag`. Shorten names where
  context is sufficient. Pass the primary argument positionally and options
  and flags by keyword. Use a single leading underscore for internals.

## Lifecycle and configuration changes

One `Node` owns resources and background tasks for the application. Construct it
without I/O and use `async with Node(settings) as node` in FastAPI lifespan.
Child objects refer to their parent node. Keep that reference out of serialized
data. Reads can run outside a transaction.

Trial one concrete Unit of Work for configuration changes. The example below
shows the intended API.

```python
async with node.transaction() as tx:
    user = await tx.users.create(data)
    outbound = await tx.outbounds.require(outbound_id)
    await user.assign(outbound)
```

1. Acquire the shared mutation lock and load one working configuration.
2. Reuse the same collection and object implementations against that configuration.
   All operations in the block see staged changes. They never save independently.
3. On normal exit, skip unchanged state. Otherwise back up once, save atomically
   once and apply the change once using the existing hot-reload or reload path.
4. On failure or cancellation, discard uncommitted changes. If persistence or
   runtime application started, restore the previous state as needed. Surface
   rollback failures and always release the lock.

Keep a single commit and rollback path. Avoid nested transactions, ambient
`ContextVar` state, duplicate repositories and extra manager classes. Evaluate
the trial by checking which existing mutation paths it removes.

## Pydantic

- Prefer Pydantic for internal and external data. Use `BaseSettings` for settings
  and `Protocol` for structural typing. Reuse models when their contracts match.
- Share base models by purpose. Forbid unknown fields on internal models and API
  inputs. Preserve unknown fields on external configurations that round-trip.
  Ignore unused fields on external responses read only in part.
- Use normal Pydantic coercion and enable `validate_assignment=True` by default.
  Use `frozen=True` for immutable values. Enforce collection invariants in
  mutation methods, including changes made in place.
- Declare every field with `Field`. Use explicit `default` or `default_factory`
  and describe public API fields in English. Prefer built-in types and field
  constraints. Extract `Annotated` types for meaningful reuse. Write custom
  validators only when declarative constraints cannot express the rule.

```python
class CreateUserRequest(RequestModel):
    """Describe a new node user."""

    name: str = Field(description="Unique username", min_length=1, max_length=64)
    active: bool = Field(default=True, description="Whether access is enabled")
```

## Python conventions

- Follow the repository's [Ruff and basedpyright settings](pyproject.toml).
  Prefer abstract collection types that express the operations required.
- Put constants in dedicated files, separate from consumers. Use `UPPER_SNAKE_CASE`.
  Prefer `StrEnum` for shared choices and inline `Literal` for local type constraints.
- Prefer `match` for dispatch and guard clauses for early exits. Check absence
  with `is None` and emptiness with truth tests. Use `:=` freely in simple
  conditions and split out complex assignments.
- Prefer a readable one-line comprehension, then a multiline comprehension,
  then a loop for complex logic or side effects.
- Write concise English docstrings by default. Document arguments, exceptions
  and side effects for large or complex functions. Only tiny, obvious functions
  may omit a docstring. Explain the reasons behind unusual decisions in English.
- Prefer structured English logs with `extra`. Use deferred string formatting
  rarely. Keep secrets, credentials and private subscription URLs out of logs.

## Tests and review evidence

Keep [acceptance scenarios](test/acceptance/README.md) in `test/acceptance/`
and shared fixtures in `test/fixtures/`. Mirror feature packages in service tests.
Update Pipeline paths alongside moves so existing scenarios still run.

Test observable behavior through public APIs. Prefer real temporary files and
isolated resources. Substitute only the boundaries needed to reproduce failures.

For the transaction trial, verify one apply for multiple changes, zero writes
for a no-op, rollback on failure or cancellation, preservation of unknown fields
and serialization of concurrent writers. Check persisted state after reopening.

Report the checkout tested and separate lint, typing, contracts, integration,
acceptance and production evidence. For refactors, report net line changes for
source, tests and the whole diff, along with the complexity removed.
